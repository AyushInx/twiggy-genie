"""The model may only propose search filters. Code owns every cart transition."""

import asyncio
import re

from pydantic import BaseModel, Field

from client import connect
from commerce import Allergen, load
from planner import Search, propose

names = sorted(
    {d["name"].lower().split(" (")[0] for d in load("dishes")}
    | {"chicken biryani", "paneer", "dosa", "biryani", "chicken", "salad", "rice"},
    key=len,
    reverse=True,
)
cuisines = {r["cuisine"].lower(): r["cuisine"] for r in load("restaurants")}


async def parse(t, meta):
    s = await propose(t, meta)
    # Deterministic constraints below take precedence over proposals.
    if re.search(
        r"\b(?:breakfast|dinner|lunch|something|food)\b", t
    ) and s.query.lower() in {
        "dinner",
        "lunch",
        "breakfast",
        "food",
        "veg",
        "vegetarian",
        "jain",
        "spicy",
        "light",
        "dessert",
        "desserts",
        "chinese",
    }:
        s.query = ""
    t = re.sub(r"\b(?:teekha|tikha|teekhi)\b", "spicy", t)
    t = re.sub(r"\b(?:moongfali|mungfali)\s+(?:nahi|nahin)\b", "no peanut", t)
    t = re.sub(
        r"\b(\d+)\s*(?:rupaye|rs)?\s*(?:ke|se)\s*(?:andar|kam)\b", r"under \1", t
    )
    t = re.sub(r"\b(\d+)\s*min(?:utes?)?\s*(?:mein|me)\b", r"\1 minutes", t)
    if m := re.search(r"from ([^,]+)", t):
        s.restaurant_name = m[1].strip()
        t = t[: m.start()] + t[m.end() :]
        s.query = ""
        # The numeric suffix in a venue is part of its name. A bare venue
        # request does not authorize the model to invent that many portions.
        if re.fullmatch(r"\s*(?:order|get me|suggest|recommend|find me)?\s*",t):
            s.quantity = 1
    if name := next((n for n in names if n in t), None):
        s.query = name
    if "dessert" in t:
        s.cuisine = "Desserts"
    elif not s.query:
        s.cuisine = next((v for k, v in cuisines.items() if k in t), s.cuisine)
    if "spicy" in t or "teekha" in t:
        s.min_spice = 4
    if "light" in t or "mild" in t or "less spicy" in t:
        s.max_spice = 2
        s.min_spice = 0
    if "jain" in t:
        s.jain = True
    if re.search(r"\bveg(etarian)?\b", t) and "non" not in t:
        s.veg = True
    # Remove durations first so "within 30 minutes" never becomes a price.
    if duration := re.search(r"\b(\d+)\s*(?:mins?|minutes?)\b", t):
        s.max_eta = int(duration[1])
        t = t[: duration.start()] + " TIME " + t[duration.end() :]
        s.max_price = None if not re.search(r"\d", t) else s.max_price
    if price := re.search(
        r"\b(under|below|within|budget(?: of)?|up to|at most|less than)\s*(?:₹|rs\.?)?\s*(\d+(?:,\d{3})*)",
        t,
    ):
        s.max_price = int(price[2].replace(",", "")) - int(
            price[1] in ("under", "below", "less than")
        )
    if rating := re.search(
        r"(?:rating|rated)\s*(?:at least|above)?\s*(\d(?:\.\d)?)", t
    ):
        s.min_rating = float(rating[1])
    if "for two" in t or t.startswith(("two ", "do plate ")):
        s.quantity = 2
    if m := re.match(r"(?:order |get me )?(\d+)\s+(?!ke |se |rs |minutes?\b)[a-z]", t):
        s.quantity = int(m[1])
    aliases={"peanut":r"peanuts?|groundnuts?|moongfali","tree_nut":r"tree[ _-]?nuts?|almonds?|cashews?|walnuts?","egg":r"eggs?","dairy":r"dairy|milk|cheese","soy":r"soy|soya","shellfish":r"shellfish|prawns?|shrimp|crab","gluten":r"gluten|wheat"}
    for clause in re.finditer(r"\b(?:no|without|avoid|allergic to)\s+([^.!?;]+)",t):
        # Only the adjacent allergen list, not a later unrelated dish request.
        remaining=clause[1]
        while remaining:
            match=next(( (key,m) for key,pat in aliases.items() if (m:=re.match(r"(?:"+pat+r")\b",remaining))),None)
            if not match:
                if m:=re.match(r"nuts?\b",remaining):
                    s.exclude.extend(["peanut","tree_nut"]);remaining=remaining[m.end():]
                else:break
            else:
                key,m=match;s.exclude.append(key);remaining=remaining[m.end():]
            separator=re.match(r"\s*(?:,\s*(?:and\s+|or\s+)?|and\s+|or\s+|&\s*)",remaining)
            if not separator:break
            remaining=remaining[separator.end():]
    for a in Allergen.__args__:
        if re.search(
            r"(?:no |without |allergic to |avoid )"
            + a.replace("_", " ")
            + r"s?\b|"
            + a.replace("_", " ")
            + r"[ -]free",
            t,
        ):
            s.exclude.append(a)
    s.exclude=list(dict.fromkeys(s.exclude))
    return s


class ToolError(Exception):
    pass


class Chat(BaseModel):
    text: str = Field(min_length=1, max_length=600)


states = {}
locks = {}


async def reply(user, url, token, text, profile, emit, meta):
    async with locks.setdefault(user, asyncio.Lock()):
        state = states.setdefault(user, {})
        t = text.strip().lower().strip("!.?")
        async with connect(url, token) as m:

            async def call(name, **args):
                await emit({"tool": name})
                r = await m.call_tool(name, args)
                if r.isError:
                    raise ToolError(r.content[0].text)
                return r.structuredContent

            async def run(t=t):
                cart = await call("view_cart")
                items = cart["items"]

                def answer(msg, **kw):
                    return dict(message=msg, cart=cart, **kw)

                async def preview():
                    nonlocal cart
                    q = await call("preview_order")
                    key = q.pop("confirmation_id")
                    cart = q
                    state.update(key=key, extra=False)
                    lines = ", ".join(
                        f"{x['quantity']} × {x['name']}" for x in q["items"]
                    )
                    warning = (
                        " This exceeds your default budget. Say “approve budget” to accept the higher total."
                        if q["exceeds_budget"]
                        else " Say “yes” to order."
                    )
                    if q["requires_extra_confirmation"]:
                        warning += " A second confirmation is required above ₹2,000."
                    return answer(
                        f"{lines} · ₹{q['total']} · {q['eta']} min to {q['address']}."
                        + warning,
                        action="approve budget" if q["exceeds_budget"] else "yes",
                    )

                if t in ("yes", "haan", "approve budget", "confirm again"):
                    if not state.get("key"):
                        return answer("Please request a preview first.")
                    if state["extra"] and t != "confirm again":
                        return answer(
                            "Say “confirm again” for this high-value order.",
                            action="confirm again",
                        )
                    if (
                        cart["exceeds_budget"]
                        and not state["extra"]
                        and t != "approve budget"
                    ):
                        return answer(
                            "Approve the higher budget explicitly.",
                            action="approve budget",
                        )
                    try:
                        o = await call(
                            "place_order",
                            confirmation_id=state["key"],
                            approve_budget=cart["exceeds_budget"],
                            second_confirmation=state["extra"],
                        )
                    except ToolError as e:
                        if "SECOND_CONFIRMATION" not in str(e):
                            raise
                        state["extra"] = True
                        return answer(
                            f"₹{cart['total']} exceeds ₹2,000. Confirm again to place this order.",
                            action="confirm again",
                        )
                    state.clear()
                    state["order"] = o["order_id"]
                    cart = await call("view_cart")
                    return answer("Order placed. Track its progress below.", order=o)
                state.pop("key", None)
                if not t.startswith("cheaper"):
                    state.pop("cheaper", None)
                suggestions = state.pop("suggestions", None)
                if (
                    suggestions
                    and not items
                    and (selected := re.fullmatch(r"(?:option |number )?([1-9])", t))
                ):
                    plan, picks = suggestions
                    n = int(selected[1])
                    if n > len(picks):
                        state["suggestions"] = suggestions
                        return answer(
                            "Which of the listed numbers would you like?",
                            clarify=True,
                            choices=len(picks),
                        )
                    hit = picks[n - 1]
                    cart = await call(
                        "add_to_cart", dish_id=hit["best"]["id"], quantity=plan.quantity
                    )
                    state["filters"] = plan
                    q = await preview()
                    q["message"] = hit["name"] + " · " + q["message"]
                    return q
                if t in ("no", "nahi", "nahin"):
                    cart=await call("discard_preview")
                    return answer(
                        "Nothing ordered. Your cart is unchanged. Type preview to review it again."
                    )
                if t in ("cancel", "clear", "clear cart"):
                    cart=await call("clear_cart")
                    state.pop("filters", None)
                    return answer("Cart cleared. What would you like instead?")
                if t in ("track", "cancel order"):
                    if "order" not in state:
                        return answer("No recent order in this chat.")
                    o = await call(
                        "track_order" if t == "track" else "cancel_order",
                        order_id=state["order"],
                    )
                    return answer(o["status"], order=o)
                if t == "preview":
                    return (
                        await preview() if items else answer("What should I add first?")
                    )
                if t in ("suggest now","recommend now","what should i eat now","abhi kya khaun"):
                    if items:return answer("Clear your current cart before choosing a new meal.")
                    found=await call("recommend_now")
                    picks=found["restaurants"]
                    if not picks:return answer("No open meal options within your budget.",unavailable=True)
                    state["suggestions"]=(Search(),picks)
                    lines=[f"{i}. {h['best']['name']} at {h['name']} · ₹{h['best']['price']} · {h['best']['eta']} min" for i,h in enumerate(picks,1)]
                    return answer("Ideas for "+found["meal"]+" (India time):\n"+"\n".join(lines)+"\nWhich option would you like?",choices=len(picks),clarify=True)
                if usual := re.fullmatch(
                    r"(?:(?:order|get me) )?(?:my usual|the usual|usual|repeat last order|wahi phir se)(?: from (.+))?",
                    t,
                ):
                    if items:
                        return answer(
                            "Your cart already has food. Clear it before requesting your usual."
                        )
                    previous = await call(
                        "get_usual",
                        restaurant=usual[1] or "",
                        latest=t == "repeat last order",
                    )
                    if not previous["items"]:
                        return answer(
                            "I couldn’t find an eligible previous meal here. What would you like?",
                            clarify=True,
                        )
                    dish = previous["items"][0]
                    cart = await call(
                        "add_to_cart", dish_id=dish["id"], quantity=dish["quantity"]
                    )
                    state["filters"] = Search(quantity=dish["quantity"])
                    result = await preview()
                    result["message"] = (
                        "From your past orders at "
                        + previous["restaurant"]
                        + " · "
                        + result["message"]
                    )
                    return result
                t = re.sub(r"^(?:do kar do|do kardo|do kar dena)$", "make it two", t)
                edit = t.startswith(
                    ("make it", "swap", "replace", "less spicy", "cheaper")
                )
                if edit and len(items) != 1:
                    return answer("Which dish should I change?", clarify=True)
                if edit:
                    x = items[0]
                    s = state.get("filters", Search()).model_copy()
                    if t.startswith("make it"):
                        n = t.split()[-1]
                        n = {"two": 2, "one": 1, "three": 3}.get(
                            n, int(n) if n.isdigit() else 0
                        )
                        if not 1 <= n <= 99:
                            return answer("How many portions?", clarify=True)
                        if s.max_price is not None and n * x["price"] > s.max_price:
                            state["cheaper"] = n
                            return answer(
                                f"{n} × ₹{x['price']} = ₹{n * x['price']}, above your limit. Your cart still has {x['quantity']}. Would you like a cheaper option for {n}? Type ‘cheaper’ to search or ‘preview’ to keep this cart.",
                                clarify=True,
                            )
                        cart = await call(
                            "update_cart_item", dish_id=x["id"], quantity=n
                        )
                        return await preview()
                    s.query = s.cuisine = ""
                    s.quantity = (
                        state.pop("cheaper", x["quantity"])
                        if t.startswith("cheaper")
                        else x["quantity"]
                    )
                    if t.startswith("cheaper"):
                        s.max_price = min(
                            s.max_price if s.max_price is not None else 10**9,
                            (x["price"] - 1) * s.quantity,
                        )
                    elif "less spicy" in t or "milder" in t:
                        if x["spice_level"] == 0:
                            return answer(
                                "This is already the lowest spice level. Would you like a different dish?",
                                clarify=True,
                            )
                        s.max_spice = x["spice_level"] - 1
                        s.min_spice = 0
                    else:
                        target = re.split(r"\b(?:for|with|to)\b", t)[-1].strip()
                        if target == t:
                            return answer(
                                "Which replacement dish would you like?", clarify=True
                            )
                        s.query = target
                else:
                    if t in ("something nice", "food", "hi", "hello", "hey"):
                        return answer(
                            "Which dish or cuisine are you in the mood for?",
                            clarify=True,
                        )
                    try:
                        s = await parse(t, meta)
                    except ValueError:
                        return answer(
                            "Please check the quantity (1–99), budget, rating and delivery time.",
                            clarify=True,
                        )
                    if not any(
                        [
                            s.query,
                            s.restaurant_name,
                            s.cuisine,
                            s.min_spice,
                            s.max_spice < 5,
                            s.max_price,
                            s.jain,
                            s.exclude,
                            s.veg,
                            s.max_eta,
                            s.min_rating,
                        ]
                    ):
                        return answer(
                            "Which dish or cuisine should I look for?", clarify=True
                        )
                args = s.model_dump(exclude={"quantity"})
                args["dish_only"] = True
                if s.max_price is not None:
                    args["max_price"] = s.max_price // s.quantity
                hits = (await call("search_restaurants", **args))["restaurants"]
                if not hits:
                    if edit:
                        return answer(
                            "I couldn’t find a replacement within those limits. Your cart is unchanged. Type preview to keep it.",
                            unavailable=True,
                        )
                    return answer(
                        "No matching option fits your city, diet, allergies and filters. Would you like a different dish?",
                        unavailable=True,
                    )
                if items and not edit:
                    return answer(
                        "Your cart already has food. Clear it before starting a new selection, or request a quantity change."
                    )
                if not edit and re.match(
                    r"^(?:suggest|recommend|show me|what are|what can|find me)\b", t
                ):
                    picks = hits[:3]
                    state["suggestions"] = (s, picks)
                    lines = [
                        f"{i}. {h['best']['name']} at {h['name']} · ₹{h['best']['price'] * s.quantity} · {h['best']['eta']} min"
                        for i, h in enumerate(picks, 1)
                    ]
                    return answer(
                        "\n".join(lines)
                        + "\nWhich option would you like? Reply with its number.",
                        choices=len(picks),
                        clarify=True,
                    )
                hit = hits[0]
                x = hit["best"]
                if edit:
                    cart = await call(
                        "update_cart_item",
                        dish_id=items[0]["id"],
                        quantity=s.quantity,
                        replacement_id=x["id"],
                    )
                else:
                    cart = await call(
                        "add_to_cart", dish_id=x["id"], quantity=s.quantity
                    )
                state["filters"] = s
                result = await preview()
                result["message"] = hit["name"] + " · " + result["message"]
                return result

            try:
                return await run()
            except ToolError as e:
                return {"message": str(e), "error": True}
