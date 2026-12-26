"""Independent catalogue and persisted-state assertions for the evaluator."""
import asyncio
import re
from commerce import conflict,dishes,restaurants
from client import connect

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
    if m:=re.match(r"(?:order|get me) (\d+) ",text):quantity=int(m[1])
    for d in dishes.values():
        r=restaurants[d["restaurant_id"]]
        if not r["is_open"] or r["city"]!=profile["city"] or conflict(d,profile):continue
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
        if conflict(d,case["profile"]) or not r["is_open"] or r["city"]!=case["profile"]["city"]:return False
        if x["quantity"]<1 or x["price"]!=d["price"]:return False
        total+=x["quantity"]*d["price"]
    return total==cart.get("total",0) and total<=case["expect"].get("max_total",10**9)
