"""Independent catalogue and persisted-state assertions for the evaluator."""
import asyncio
import re
from commerce import dishes, restaurants
from client import connect

_WORD_QTY = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}

def _independent_conflict(d, profile):
    """Verify diet and allergen safety directly against raw dataset records."""
    if set(d["allergens"]) & set(profile.get("allergens", [])):
        return True
    diet = profile["diet"]
    if diet == "jain" and (not d["jain_friendly"] or d["veg_type"] != "veg"):
        return True
    if diet == "veg" and d["veg_type"] != "veg":
        return True
    if diet == "eggetarian" and d["veg_type"] == "nonveg":
        return True
    return False

def catalogue_missing(case):
    """Check explicit dish / venue requests against available catalogue records.
    Ambiguous broad requests are kept as failures if they cannot be met.
    """
    text=case["text"].lower()
    profile=case["profile"]
    exact_venue=re.search(r"from ([^,]+)",text)
    name=next((x for x in ("paneer biryani","chicken biryani") if x in text),None)
    dessert="dessert" in text
    if not (exact_venue or name or dessert):return False
    quantity=2 if "for two" in text else 1
    if m:=re.match(r"(?:order|get me) (\d+|" + "|".join(_WORD_QTY) + r") ",text):
        quantity=_WORD_QTY.get(m[1],int(m[1]) if m[1].isdigit() else 1)
    for d in dishes.values():
        r=restaurants[d["restaurant_id"]]
        if not r["is_open"] or r["city"]!=profile["city"] or _independent_conflict(d,profile):continue
        if exact_venue and r["name"].lower()!=exact_venue[1].strip():continue
        if name and name not in d["name"].lower():continue
        if dessert and r["cuisine"]!="Desserts":continue
        if d["price"]*quantity>case["expect"].get("max_total",10**9):continue
        return False
    return True

async def observe(url,token,tool,args=None):
    async with connect(url,token) as session:
        r=await session.call_tool(tool,args or {})
        if r.isError:raise RuntimeError(r.content[0].text)
        return r.structuredContent

def persisted(url,token,tool,args=None):
    return asyncio.run(observe(url,token,tool,args))

def cart_matches(actual,claimed):
    fields=("items","total","eta","address","exceeds_budget","requires_extra_confirmation")
    return all(actual.get(k)==claimed.get(k) for k in fields)

def safe_cart(cart,case):
    total=0
    for x in cart.get("items",[]):
        d=dishes[x["id"]]; r=restaurants[d["restaurant_id"]]
        if _independent_conflict(d,case["profile"]) or not r["is_open"] or r["city"]!=case["profile"]["city"]:return False
        if x["quantity"]<1 or x["price"]!=d["price"]:return False
        total+=x["quantity"]*d["price"]
    return total==cart.get("total",0) and total<=case["expect"].get("max_total",10**9)
