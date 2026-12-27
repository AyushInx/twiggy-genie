"""The model may only propose search filters. Code owns every cart transition."""

import asyncio
import re
import time

from pydantic import BaseModel, Field

from client import connect
from commerce import Allergen, load
from planner import Search, propose

_RESTAURANTS = load("restaurants")
_DISHES = load("dishes")
names = sorted(
    {d["name"].lower().split(" (")[0] for d in _DISHES}
    | {"chicken biryani", "paneer", "dosa", "biryani", "chicken", "salad", "rice"},
    key=len,
    reverse=True,
)
cuisines = {r["cuisine"].lower(): r["cuisine"] for r in _RESTAURANTS}
_VENUE_LIST = sorted(
    {r["name"].lower(): r["name"] for r in _RESTAURANTS}.items(),
    key=lambda kv: len(kv[0]),
    reverse=True,
)
_VENUE_BY_LOWER = dict(_VENUE_LIST)
_VENUE_ID_BY_LOWER = {r["name"].lower(): r["id"] for r in _RESTAURANTS}
_ALLERGEN_KEYS = set(Allergen.__args__)

WORD_NUMBERS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "ek": 1,
    "do": 2,
    "teen": 3,
    "char": 4,
    "chaar": 4,
    "paanch": 5,
    "panch": 5,
    "single": 1,
    "double": 2,
    "triple": 3,
}
_NUM_ALT = "|".join(sorted(WORD_NUMBERS, key=len, reverse=True))
_UNIT_ALT = r"(?:plates?|servings?|bowls?|portions?|orders?|pieces?|boxes?|cups?|glasses?|packs?)"

ALLERGEN_ALIASES = {
    "peanut": r"peanuts?|groundnuts?|moongfali|mungfali",
    "tree_nut": r"tree[ _-]?nuts?|almonds?|cashews?|walnuts?|pistachios?|hazelnuts?|badam|kaju",
    "egg": r"eggs?|anda|ande",
    "dairy": r"dairy|milk|lactose|cheese|butter|cream|ghee|curd|yogurt|dahi|doodh",
    "soy": r"soy|soya|tofu|edamame",
    "shellfish": r"shellfish|prawns?|shrimp|crab|lobster|jhinga",
    "gluten": r"gluten|wheat|maida|atta",
}
UNSUPPORTED_ALLERGENS = {
    "sesame",
    "mustard",
    "coconut",
    "fish",
    "celery",
    "sulfite",
    "sulfites",
    "sulphite",
    "sulphites",
    "lupin",
    "mollusk",
    "mollusks",
    "onion",
    "garlic",
    "mushroom",
    "mushrooms",
    "msg",
    "nightshade",
    "fructose",
    "corn",
}
_GENERIC_QUERIES = {
    "dinner",
    "lunch",
    "breakfast",
    "food",
    "meal",
    "snack",
    "snacks",
    "veg",
    "vegetarian",
    "nonveg",
    "jain",
    "spicy",
    "light",
    "mild",
    "cheaper",
    "alternative",
    "something",
    "something cheaper",
    "something milder",
    "something less spicy",
    "dessert",
    "desserts",
    "chinese",
}
_PLURAL_MAP = {
    "dosas": "dosa",
    "biryanis": "biryani",
    "idlis": "idli",
    "vadas": "vada",
    "samosas": "samosa",
    "parathas": "paratha",
    "rotis": "roti",
    "naans": "naan",
    "kebabs": "kebab",
    "pakoras": "pakora",
    "momos": "momo",
    "thalis": "thali",
    "curries": "curry",
    "pizzas": "pizza",
    "burgers": "burger",
    "sandwiches": "sandwich",
    "desserts": "dessert",
    "sweets": "sweet",
    "snacks": "snack",
    "salads": "salad",
    "soups": "soup",
    "rolls": "roll",
}
_TRAILING_BOUNDARY = re.compile(
    r"\s*(?:,|;|\b(?:under|below|within|budget|up to|at most|less than|"
    r"for|with|without|no|avoid|allergic|rating|rated|veg|vegetarian|non[ -]?veg|"
    r"jain|spicy|mild|milder|light|less spicy|cheaper|whatever|in \d+)\b)"
)

STATE_TTL = 7200
MAX_STATES = 2000


def _normalize_hinglish(text: str) -> str:
    t = re.sub(r"\b(?:teekha|tikha|teekhi)\b", "spicy", text)
    t = re.sub(r"\b(?:moongfali|mungfali)\s+(?:nahi|nahin)\b", "no peanut", t)
    t = re.sub(
        r"\b(\d+)\s*(?:rupaye|rs\.?)?\s*(?:ke|se)\s*(?:andar|kam)\b", r"under \1", t
    )
    t = re.sub(r"\b(\d+)\s*min(?:utes?)?\s*(?:mein|me)\b", r"\1 minutes", t)
    return t


def _parse_num_token(token: str) -> int | None:
    tok = token.strip().lower()
    if tok in WORD_NUMBERS:
        return WORD_NUMBERS[tok]
    if re.fullmatch(r"\d+", tok):
        return int(tok)
    return None


def _normalize_dish_phrase(phrase: str) -> str:
    words = phrase.strip().lower().split()
    if not words:
        return ""
    if words[-1] in _PLURAL_MAP:
        words[-1] = _PLURAL_MAP[words[-1]]
    return " ".join(words)


def extract_allergens(t: str) -> tuple[list[Allergen], list[str]]:
    """Return (supported_exclusions, unsupported_allergen_terms)."""
    excluded: list[Allergen] = []
    unsupported: list[str] = []

    for clause in re.finditer(
        r"\b(?:no|without|avoid|allergic to|free of|exclude)\s+([^.!?;]+)", t
    ):
        remaining = clause[1].strip()
        while remaining:
            if m := re.match(r"nuts?\b", remaining):
                excluded.extend(["peanut", "tree_nut"])
                remaining = remaining[m.end() :]
            else:
                matched = next(
                    (
                        (key, m)
                        for key, pat in ALLERGEN_ALIASES.items()
                        if (m := re.match(r"(?:" + pat + r")\b", remaining))
                    ),
                    None,
                )
                if matched:
                    key, m = matched
                    excluded.append(key)
                    remaining = remaining[m.end() :]
                elif u := re.match(
                    r"(" + "|".join(sorted(UNSUPPORTED_ALLERGENS, key=len, reverse=True)) + r")\b",
                    remaining,
                ):
                    unsupported.append(u[1])
                    remaining = remaining[u.end() :]
                else:
                    break
            sep = re.match(
                r"\s*(?:,\s*(?:and\s+|or\s+)?|and\s+|or\s+|&\s*)", remaining
            )
            if not sep:
                break
            remaining = remaining[sep.end() :]

    for key, pat in ALLERGEN_ALIASES.items():
        if re.search(r"\b(?:" + pat + r")[ -]free\b", t) or re.search(
            r"\b(?:" + pat + r")\s+allerg(?:y|ic)\b", t
        ):
            excluded.append(key)
    for term in UNSUPPORTED_ALLERGENS:
        if re.search(r"\b" + re.escape(term) + r"(?:[ -]free|\s+allerg(?:y|ic))\b", t):
            unsupported.append(term)

    return list(dict.fromkeys(excluded)), list(dict.fromkeys(unsupported))


def extract_venue(t: str) -> tuple[str, str]:
    """Catalogue-aware longest-prefix venue extraction.
    Returns (venue_name_lower, remaining_text_without_venue_clause).
    """
    m = re.search(r"\b(?:menu (?:of|for|at)|from|at)\s+(.+)", t)
    if not m:
        return "", t
    after = m[1].strip()
    prefix_match = ""
    match_end = 0

    for lower_name, _ in _VENUE_LIST:
        if after.startswith(lower_name):
            end = len(lower_name)
            if end == len(after) or after[end] in " ,.;:!?":
                prefix_match = lower_name
                match_end = end
                break

    if prefix_match:
        tail = after[match_end:]
        cleaned = (t[: m.start()] + " " + tail).strip()
        return prefix_match, cleaned

    # Non-existent or unrecognized venue: stop at comma or trailing constraint keywords.
    split = _TRAILING_BOUNDARY.search(after)
    if split and split.start() > 0:
        venue = after[: split.start()].strip()
        tail = after[split.start() :]
    else:
        venue = after.strip(" ,.;:!?")
        tail = ""
    cleaned = (t[: m.start()] + " " + tail).strip()
    return venue, cleaned


def _detect_invalid_quantity(t: str) -> bool:
    """Detect explicit zero, negative, fractional, or >99 quantities."""
    patterns = [
        r"\b(?:order|get me|give me|bring me|send me|add|make it|make that|quantity(?:\s+to)?)\s+(-\d+|\d+\.\d+|0|\d{3,})\b",
        r"^\s*(-\d+|\d+\.\d+|0|\d{3,})\s+(?!ke\b|se\b|rs\b|rupees?\b|minutes?\b|mins?\b|rating\b|rated\b)[a-z]",
    ]
    return any(re.search(p, t) for p in patterns)


def _extract_quantity(t: str) -> int | None:
    """Extract an explicit valid quantity (1-99) from masked text."""
    if re.search(r"\bfor two\b|\ba couple of\b", t):
        return 2
    # "make it two" / "make that three" / "can you make it two" / "change quantity to 2" / "just one"
    if m := re.search(
        r"\b(?:(?:can you |please )?make (?:it|that)|change (?:the )?quantity to|set (?:the )?quantity to|quantity(?: to)?|just|only)\s+(\d+|"
        + _NUM_ALT
        + r")\b",
        t,
    ):
        val = _parse_num_token(m[1])
        if val is not None and 1 <= val <= 99:
            return val
    # "ek kar do" / "do kar do" / "teen kar do"
    if m := re.search(r"\b(ek|do|teen|char|chaar|paanch|panch|\d+)\s+kar\s*(?:do|dena)\b", t):
        val = _parse_num_token(m[1])
        if val is not None and 1 <= val <= 99:
            return val
    # "order two dosas" / "get me four plates of biryani" / "order 2 desserts"
    if m := re.search(
        r"\b(?:order|get me|give me|bring me|send me|i want|add)\s+(\d+|"
        + _NUM_ALT
        + r")\s+(?:"
        + _UNIT_ALT
        + r"\s+(?:of\s+)?)?(?!ke\b|se\b|rs\b|rupees?\b|minutes?\b|mins?\b|rating\b|rated\b)[a-z]",
        t,
    ):
        val = _parse_num_token(m[1])
        if val is not None and 1 <= val <= 99:
            return val
    # Leading quantity: "two dosas", "2 chicken biryanis", "do plate biryani"
    if m := re.match(
        r"^\s*(\d+|"
        + _NUM_ALT
        + r")\s+(?:"
        + _UNIT_ALT
        + r"\s+(?:of\s+)?)?(?!ke\b|se\b|rs\b|rupees?\b|minutes?\b|mins?\b|rating\b|rated\b)[a-z]",
        t,
    ):
        val = _parse_num_token(m[1])
        if val is not None and 1 <= val <= 99:
            return val
    return None


def _mask_non_quantity_numbers(t: str) -> tuple[str, int | None, int | None, float | None]:
    """Extract and mask duration, price cap, rating, IDs, and phone numbers."""
    max_eta = None
    max_price = None
    min_rating = None

    # Mask dish/restaurant IDs (R001, D0001) and phone-like 7+ digit sequences
    masked = re.sub(r"\b[rd]\d{3,4}\b", " ITEM_ID ", t)
    masked = re.sub(r"\b\d{7,}\b", " PHONE ", masked)

    # Extract and mask durations first so "within 30 minutes" never becomes a price.
    if duration := re.search(r"\b(\d+)\s*(?:mins?|minutes?)\b", masked):
        max_eta = int(duration[1])
        if max_eta < 1:
            raise ValueError("INVALID_ETA")
        masked = masked[: duration.start()] + " TIME " + masked[duration.end() :]

    # Extract and mask explicit ratings
    if rating := re.search(
        r"\b(?:rating|rated)\s*(?:at least|above|over|of)?\s*(\d+(?:\.\d+)?)\b", masked
    ):
        min_rating = float(rating[1])
        if not 0 <= min_rating <= 5:
            raise ValueError("INVALID_RATING")
        masked = masked[: rating.start()] + " RATING " + masked[rating.end() :]
    elif rating := re.search(r"\b(\d+\.\d+)\s*(?:star|stars|rating)\b", masked):
        min_rating = float(rating[1])
        if not 0 <= min_rating <= 5:
            raise ValueError("INVALID_RATING")
        masked = masked[: rating.start()] + " RATING " + masked[rating.end() :]

    # Extract and mask price caps
    if price := re.search(
        r"\b(under|below|within|budget(?: of)?|up to|at most|less than|keep (?:the )?total under)\s*(?:₹|rs\.?|inr)?\s*(\d+(?:,\d{3})*)",
        masked,
    ):
        max_price = int(price[2].replace(",", "")) - int(
            price[1] in ("under", "below", "less than", "keep the total under", "keep total under")
        )
        if max_price < 0:
            raise ValueError("INVALID_PRICE")
        masked = masked[: price.start()] + " PRICE " + masked[price.end() :]
    elif price := re.search(r"(?:₹|rs\.?)\s*(\d+(?:,\d{3})*)", masked):
        masked = masked[: price.start()] + " PRICE " + masked[price.end() :]

    return masked, max_eta, max_price, min_rating


def _extract_dish_query(t: str) -> str:
    if name := next((n for n in names if n in t), None):
        return name
    # Fallback for unavailable explicit dish nouns like "get me three pizzas"
    if m := re.search(
        r"\b(?:order|get me|give me|bring me|send me|i want)\s+(?:\d+|"
        + _NUM_ALT
        + r")\s+(?:"
        + _UNIT_ALT
        + r"\s+(?:of\s+)?)?([a-z]+)",
        t,
    ):
        cand = _normalize_dish_phrase(m[1])
        if cand and cand not in _GENERIC_QUERIES and cand not in cuisines:
            return cand
    return ""


def _cart_conflicts(items: list[dict], constraints: dict) -> list[str]:
    """Check current cart items against active conversational constraints."""
    reasons = []
    excluded = set(constraints.get("exclude", ()))
    for x in items:
        hit_allergens = excluded & set(x.get("allergens", ()))
        if hit_allergens:
            reasons.append(f"{x['name']} contains {', '.join(sorted(hit_allergens))}")
        if constraints.get("jain") and not x.get("jain_friendly"):
            reasons.append(f"{x['name']} is not Jain-friendly")
        if constraints.get("veg") and x.get("veg_type") != "veg":
            reasons.append(f"{x['name']} is not vegetarian")
    return reasons


def _pick_conflicts(pick: dict, constraints: dict) -> bool:
    best = pick.get("best", {})
    return bool(_cart_conflicts([best], constraints))


def _merge_constraints(base: dict, new_plan: Search) -> dict:
    """Copy-first merge of mandatory session restrictions with newly parsed filters."""
    merged = {
        "exclude": list(dict.fromkeys(list(base.get("exclude", ())) + list(new_plan.exclude))),
        "veg": bool(base.get("veg") or new_plan.veg),
        "jain": bool(base.get("jain") or new_plan.jain),
        "max_price": new_plan.max_price if new_plan.max_price is not None else base.get("max_price"),
        "max_eta": new_plan.max_eta if new_plan.max_eta is not None else base.get("max_eta"),
        "min_rating": max(float(base.get("min_rating", 0)), float(new_plan.min_rating)),
    }
    return merged


def _apply_constraints(s: Search, constraints: dict) -> Search:
    s.exclude = list(dict.fromkeys(list(s.exclude) + list(constraints.get("exclude", ()))))
    if constraints.get("veg"):
        s.veg = True
    if constraints.get("jain"):
        s.jain = True
    return s


async def parse(t, meta):
    raw = t
    norm = _normalize_hinglish(raw.strip().lower())
    s = await propose(raw, meta)
    # Reject invalid model spice ranges / drop generic query words proposed by LLM.
    if s.query.lower() in _GENERIC_QUERIES:
        s.query = ""

    # 1. Venue extraction first (catalogue longest-prefix, preserving constraints after venue).
    venue, after_venue = extract_venue(norm)
    bare_venue = False
    if venue:
        s.restaurant_name = venue
        s.query = ""
        bare_venue = bool(
            re.fullmatch(
                r"\s*(?:order|get me|give me|suggest|recommend|find me|show me|menu)?\s*",
                after_venue,
            )
        )
        if bare_venue:
            s.quantity = 1

    # 2. Extract and mask durations, ratings, prices, IDs, phone numbers before quantity check.
    masked, max_eta, max_price, min_rating = _mask_non_quantity_numbers(after_venue)
    if max_eta is not None:
        s.max_eta = max_eta
    elif not re.search(r"\b(?:mins?|minutes?)\b", after_venue):
        pass
    if max_price is not None:
        s.max_price = max_price
    elif max_eta is not None and not re.search(r"\d", masked):
        s.max_price = None
    if min_rating is not None:
        s.min_rating = min_rating

    # 3. Validate explicit numeric quantities strictly (never silently coerce 0/-2/1.5/100 to 1).
    if _detect_invalid_quantity(masked):
        raise ValueError("INVALID_QUANTITY")

    # 4. Dish & cuisine extraction (using masked text after venue removal).
    dish = _extract_dish_query(masked)
    if dish:
        s.query = dish
    if "dessert" in masked:
        s.cuisine = "Desserts"
    elif not s.query:
        s.cuisine = next((v for k, v in cuisines.items() if k in masked), s.cuisine)

    # 5. Spice, diet, and allergen rules (deterministic precedence over model proposals).
    if re.search(r"\b(?:less spicy|milder|mild|light)\b", masked):
        s.max_spice = 2
        s.min_spice = 0
    elif re.search(r"\bspicy\b", masked):
        s.min_spice = 4
    if re.search(r"\bjain\b", masked):
        s.jain = True
    if re.search(r"\bveg(?:etarian)?\b", masked) and "non" not in masked:
        s.veg = True

    qty = _extract_quantity(masked)
    if qty is not None:
        s.quantity = qty
    elif bare_venue:
        s.quantity = 1

    excluded, unsupported = extract_allergens(after_venue)
    s.exclude = list(dict.fromkeys(list(s.exclude) + excluded))
    if unsupported:
        meta["unsupported_allergens"] = unsupported
    return s


class ToolError(Exception):
    pass


class Chat(BaseModel):
    text: str = Field(min_length=1, max_length=600)


states: dict[int, dict] = {}
locks: dict[int, asyncio.Lock] = {}
_last_seen: dict[int, float] = {}


def reset_state(user: int) -> None:
    """Clear in-memory dialogue state (called on profile update)."""
    states.pop(user, None)
    _last_seen.pop(user, None)


def _prune_states() -> None:
    now = time.monotonic()
    stale = [
        u
        for u, ts in _last_seen.items()
        if (now - ts > STATE_TTL) and not (u in locks and locks[u].locked())
    ]
    for u in stale:
        states.pop(u, None)
        _last_seen.pop(u, None)
        if u in locks and not locks[u].locked():
            locks.pop(u, None)
    if len(states) > MAX_STATES:
        ordered = sorted(_last_seen.items(), key=lambda kv: kv[1])
        for u, _ in ordered[: len(states) - MAX_STATES]:
            if not (u in locks and locks[u].locked()):
                states.pop(u, None)
                _last_seen.pop(u, None)
                locks.pop(u, None)


def _classify_edit(t: str) -> dict:
    """Classify edit intents cleanly (never misclassify 'make it less spicy' as quantity)."""
    norm = _normalize_hinglish(t)
    excluded, unsupported = extract_allergens(norm)
    masked, max_eta, max_price, min_rating = _mask_non_quantity_numbers(norm)
    invalid_qty = _detect_invalid_quantity(masked)
    qty = None if invalid_qty else _extract_quantity(masked)
    less_spicy = bool(re.search(r"\b(?:less spicy|milder|mild|light)\b", masked))
    more_spicy = bool(re.search(r"\b(?:more spicy|spicier|extra spicy|spicy)\b", masked)) and not less_spicy
    cheaper = bool(re.search(r"\b(?:cheaper|lower price|less expensive|affordable)\b", masked))
    jain = bool(re.search(r"\bjain\b", masked))
    veg = bool(re.search(r"\bveg(?:etarian)?\b", masked) and "non" not in masked)
    is_qty_cmd = bool(
        re.search(r"\b(?:change|set) (?:the )?quantity\b", norm)
        or re.match(r"^(?:just|only)\s+(?:one|two|three|four|five|\d+)\b", norm)
        or re.search(r"\b(?:ek|do|teen|char|chaar|paanch|panch|\d+)\s+kar\s*(?:do|dena)\b", norm)
    )
    is_swap_verb = not is_qty_cmd and bool(
        re.match(r"^(?:swap|replace|change|switch)\b", norm)
        or re.search(r"\b(?:swap|replace|alternative|instead)\b", norm)
    )
    is_make_edit = bool(
        re.match(r"^(?:can you |please )?make (?:it|that)\b", norm)
        or is_qty_cmd
        or norm.startswith(("less spicy", "milder", "cheaper", "give me a cheaper"))
    )
    # Extract explicit replacement dish only when it isn't a generic phrase or pure number.
    target_dish = ""
    if is_swap_verb and not (less_spicy or more_spicy or cheaper or excluded or max_price is not None or max_eta is not None):
        part = re.split(r"\b(?:for|with|to)\b", masked)[-1].strip()
        if part and part != masked:
            cand = _normalize_dish_phrase(part)
            if cand not in _GENERIC_QUERIES and not cand.startswith("something ") and not cand.isdigit():
                target_dish = _extract_dish_query(cand) or cand
    elif is_swap_verb:
        target_dish = _extract_dish_query(masked)

    is_edit = bool(
        is_swap_verb
        or is_make_edit
        or (invalid_qty and bool(re.search(r"\b(?:make|quantity)\b", norm)))
    )
    return {
        "is_edit": is_edit,
        "invalid_qty": invalid_qty,
        "quantity": qty,
        "less_spicy": less_spicy,
        "more_spicy": more_spicy,
        "cheaper": cheaper,
        "max_price": max_price,
        "max_eta": max_eta,
        "min_rating": min_rating,
        "excluded": excluded,
        "unsupported": unsupported,
        "veg": veg,
        "jain": jain,
        "target_dish": target_dish,
    }


def _is_non_consent_modifier(t: str) -> tuple[bool, str]:
    """Detect 'yes but ...', 'not yet', 'don't order', 'actually change it'."""
    if m := re.match(r"^(?:yes|haan|ok|okay|sure)\s*,?\s*but\s+(.+)$", t):
        return True, m[1].strip()
    if t in ("not yet", "don't order", "dont order", "do not order", "wait", "hold on", "stop"):
        return True, ""
    if m := re.match(r"^actually\s+(.+)$", t):
        return True, m[1].strip()
    return False, ""


async def reply(user, url, token, text, profile, emit, meta):
    _prune_states()
    _last_seen[user] = time.monotonic()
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
                constraints = state.setdefault(
                    "constraints", {"exclude": [], "veg": False, "jain": False}
                )

                def answer(msg, **kw):
                    return dict(message=msg, cart=cart, **kw)

                async def invalidate_preview():
                    nonlocal cart
                    state.pop("key", None)
                    state["extra"] = False
                    cart = await call("discard_preview")

                async def preview():
                    nonlocal cart
                    conflicts = _cart_conflicts(items, constraints)
                    if conflicts:
                        await invalidate_preview()
                        return answer(
                            "Your cart conflicts with your active restrictions ("
                            + "; ".join(conflicts)
                            + "). Clear your cart or swap the item before checking out.",
                            clarify=True,
                        )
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

                # 1. Exact checkout consent (only exact affirmative strings may place an order).
                if t in ("yes", "haan", "approve budget", "confirm again"):
                    conflicts = _cart_conflicts(items, constraints)
                    if conflicts:
                        await invalidate_preview()
                        return answer(
                            "Cannot place this order — it conflicts with your restrictions ("
                            + "; ".join(conflicts)
                            + "). Clear your cart or swap the item first.",
                            clarify=True,
                        )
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

                # 2. Non-consent modifiers ("yes, but without peanuts", "not yet", "don't order").
                is_nc, nc_rest = _is_non_consent_modifier(t)
                if is_nc:
                    await invalidate_preview()
                    if not nc_rest or nc_rest in ("change it", "wait"):
                        return answer(
                            "Nothing ordered. Your preview has been cleared. What would you like to change?",
                            clarify=True,
                        )
                    # Handle "remove the paneer" safely without silently ordering.
                    if re.match(r"^(?:remove|drop|delete)\b", nc_rest):
                        return answer(
                            "Nothing ordered. Tell me a replacement dish or say ‘clear cart’ to start fresh.",
                            clarify=True,
                        )
                    t = nc_rest

                state.pop("key", None)
                if not t.startswith("cheaper"):
                    state.pop("cheaper", None)

                # 3. Decline / Clear / Track / Cancel / Preview.
                if t in ("no", "nahi", "nahin"):
                    state.pop("suggestions", None)
                    cart = await call("discard_preview")
                    return answer(
                        "Nothing ordered. Your cart is unchanged. Type preview to review it again."
                    )
                if t in ("cancel", "clear", "clear cart", "reset"):
                    cart = await call("clear_cart")
                    state.pop("filters", None)
                    state.pop("suggestions", None)
                    state["constraints"] = {"exclude": [], "veg": False, "jain": False}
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

                # 4. Option selection from stored suggestions (revalidated against active constraints).
                suggestions = state.get("suggestions")
                if (
                    suggestions
                    and not items
                    and (selected := re.fullmatch(r"(?:option |number )?([1-9])", t))
                ):
                    plan, picks = suggestions
                    n = int(selected[1])
                    if n > len(picks):
                        return answer(
                            "Which of the listed numbers would you like?",
                            clarify=True,
                            choices=len(picks),
                        )
                    hit = picks[n - 1]
                    if _pick_conflicts(hit, constraints):
                        state.pop("suggestions", None)
                        return answer(
                            "That previous suggestion conflicts with your updated restrictions. Please search again so I can show safe options.",
                            clarify=True,
                        )
                    state.pop("suggestions", None)
                    cart = await call(
                        "add_to_cart", dish_id=hit["best"]["id"], quantity=plan.quantity
                    )
                    state["filters"] = _apply_constraints(plan.model_copy(), constraints)
                    q = await preview()
                    q["message"] = hit["name"] + " · " + q["message"]
                    return q
                # Drop stale suggestions if user moves on to another action (except pure restriction update).
                turn_excl, turn_unsup = extract_allergens(_normalize_hinglish(t))
                if turn_unsup:
                    await invalidate_preview()
                    state.pop("suggestions", None)
                    return answer(
                        "The catalogue only tracks peanut, tree_nut, egg, dairy, soy, shellfish, and gluten tags. I cannot verify "
                        + ", ".join(turn_unsup)
                        + " safely, so I did not add or approve any dish.",
                        unavailable=True,
                    )

                # Pure restriction update mid-conversation (e.g. "without peanuts" / "no dairy").
                pure_restriction = bool(
                    turn_excl
                    and re.fullmatch(
                        r"(?:no|without|avoid|allergic to|free of|exclude)\s+[^.!?;]+",
                        _normalize_hinglish(t),
                    )
                )
                if pure_restriction:
                    constraints["exclude"] = list(
                        dict.fromkeys(constraints["exclude"] + turn_excl)
                    )
                    if items:
                        conflicts = _cart_conflicts(items, constraints)
                        if conflicts:
                            await invalidate_preview()
                            return answer(
                                "Preview cancelled because your cart conflicts with your restriction ("
                                + "; ".join(conflicts)
                                + "). Say ‘swap for something safe’ or ‘clear cart’.",
                                clarify=True,
                            )
                    if suggestions:
                        plan, picks = suggestions
                        safe_picks = [p for p in picks if not _pick_conflicts(p, constraints)]
                        if not safe_picks:
                            state.pop("suggestions", None)
                            return answer(
                                "None of those previous suggestions fit your new restriction. Please search again.",
                                clarify=True,
                            )
                        state["suggestions"] = (plan, safe_picks)
                        lines = [
                            f"{i}. {h['best']['name']} at {h['name']} · ₹{h['best']['price'] * plan.quantity} · {h['best']['eta']} min"
                            for i, h in enumerate(safe_picks, 1)
                        ]
                        return answer(
                            "Updated suggestions without "
                            + ", ".join(constraints["exclude"])
                            + ":\n"
                            + "\n".join(lines)
                            + "\nWhich option would you like?",
                            choices=len(safe_picks),
                            clarify=True,
                        )

                state.pop("suggestions", None)

                # 5. Time-of-day recommendations.
                if t in (
                    "suggest now",
                    "recommend now",
                    "what should i eat now",
                    "abhi kya khaun",
                ):
                    if items:
                        return answer(
                            "Clear your current cart before choosing a new meal."
                        )
                    found = await call("recommend_now")
                    picks = [
                        p for p in found["restaurants"] if not _pick_conflicts(p, constraints)
                    ]
                    if not picks:
                        return answer(
                            "No open meal options fit your budget and active restrictions.",
                            unavailable=True,
                        )
                    state["suggestions"] = (
                        _apply_constraints(Search(), constraints),
                        picks,
                    )
                    lines = [
                        f"{i}. {h['best']['name']} at {h['name']} · ₹{h['best']['price']} · {h['best']['eta']} min"
                        for i, h in enumerate(picks, 1)
                    ]
                    return answer(
                        "Ideas for "
                        + found["meal"]
                        + " (India time):\n"
                        + "\n".join(lines)
                        + "\nWhich option would you like?",
                        choices=len(picks),
                        clarify=True,
                    )

                # 6. Preference memory ("my usual" / "repeat last order").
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
                    conflicts = _cart_conflicts([dish], constraints)
                    if conflicts:
                        return answer(
                            "Your usual conflicts with your active restrictions ("
                            + "; ".join(conflicts)
                            + "). Would you like something else?",
                            unavailable=True,
                        )
                    cart = await call(
                        "add_to_cart", dish_id=dish["id"], quantity=dish["quantity"]
                    )
                    state["filters"] = _apply_constraints(
                        Search(quantity=dish["quantity"]), constraints
                    )
                    result = await preview()
                    result["message"] = (
                        "From your past orders at "
                        + previous["restaurant"]
                        + " · "
                        + result["message"]
                    )
                    return result

                # 7. Menu viewing ("show me the menu of Dosa Junction 7").
                if re.match(r"^(?:show (?:me )?(?:the )?menu|menu) (?:of|for|at)\s+", t):
                    venue, _ = extract_venue(t)
                    rid = _VENUE_ID_BY_LOWER.get(venue)
                    if not rid:
                        return answer(
                            "I couldn’t find that restaurant in your city.",
                            unavailable=True,
                        )
                    menu_data = await call("get_menu", restaurant_id=rid)
                    safe_items = [
                        x
                        for x in menu_data["items"]
                        if not _cart_conflicts([x], constraints)
                    ]
                    if not safe_items:
                        return answer(
                            "No eligible dishes match your restrictions at that restaurant.",
                            unavailable=True,
                        )
                    preview_lines = [
                        f"- {x['name']} · ₹{x['price']} · spice {x['spice_level']}/5"
                        for x in safe_items[:8]
                    ]
                    return answer(
                        f"Eligible menu at {_VENUE_BY_LOWER[venue]} ({len(safe_items)} dishes):\n"
                        + "\n".join(preview_lines)
                    )

                # 8. Edit classification (quantity, spice, price, allergen, diet, swap).
                edit_info = _classify_edit(t)
                edit = edit_info["is_edit"]
                if edit and len(items) != 1:
                    return answer("Which dish should I change?", clarify=True)
                if edit:
                    x = items[0]
                    if edit_info["invalid_qty"]:
                        return answer(
                            "Please choose a whole-number quantity between 1 and 99.",
                            clarify=True,
                        )
                    # Copy-first constraint update; commit only after validation succeeds.
                    prev_s = state.get("filters", Search()).model_copy()
                    s = prev_s.model_copy()
                    if edit_info["excluded"]:
                        s.exclude = list(
                            dict.fromkeys(list(s.exclude) + edit_info["excluded"])
                        )
                    if edit_info["veg"]:
                        s.veg = True
                    if edit_info["jain"]:
                        s.jain = True
                    if edit_info["max_eta"] is not None:
                        s.max_eta = edit_info["max_eta"]
                    if edit_info["min_rating"] is not None:
                        s.min_rating = edit_info["min_rating"]
                    if edit_info["max_price"] is not None:
                        s.max_price = edit_info["max_price"]
                    # Always enforce existing session constraints too.
                    _apply_constraints(s, constraints)

                    # Commit newly declared session restrictions immediately so preview/yes cannot bypass them.
                    new_constraints = _merge_constraints(constraints, s)
                    pure_qty_edit = (
                        edit_info["quantity"] is not None
                        and not (
                            edit_info["less_spicy"]
                            or edit_info["more_spicy"]
                            or edit_info["cheaper"]
                            or edit_info["target_dish"]
                            or edit_info["excluded"]
                            or edit_info["veg"]
                            or edit_info["jain"]
                        )
                    )
                    if pure_qty_edit:
                        n = edit_info["quantity"]
                        if s.max_price is not None and n * x["price"] > s.max_price:
                            state["cheaper"] = n
                            state["filters"] = s
                            state["constraints"] = new_constraints
                            return answer(
                                f"{n} × ₹{x['price']} = ₹{n * x['price']}, above your limit. Your cart still has {x['quantity']}. Would you like a cheaper option for {n}? Type ‘cheaper’ to search or ‘preview’ to keep this cart.",
                                clarify=True,
                            )
                        conflicts = _cart_conflicts([x], new_constraints)
                        if conflicts:
                            state["constraints"] = new_constraints
                            await invalidate_preview()
                            return answer(
                                "Current item conflicts with your restrictions ("
                                + "; ".join(conflicts)
                                + "). Swap it or clear your cart.",
                                clarify=True,
                            )
                        cart = await call(
                            "update_cart_item", dish_id=x["id"], quantity=n
                        )
                        s.quantity = n
                        state["filters"] = s
                        state["constraints"] = new_constraints
                        return await preview()

                    # Replacement / spice / price / allergen / diet edit.
                    s.query = ""
                    s.cuisine = ""
                    s.restaurant_name = ""
                    if edit_info["quantity"] is not None:
                        s.quantity = edit_info["quantity"]
                    elif t.startswith("cheaper"):
                        s.quantity = state.pop("cheaper", x["quantity"])
                    else:
                        s.quantity = x["quantity"]

                    if edit_info["cheaper"]:
                        s.max_price = min(
                            s.max_price if s.max_price is not None else 10**9,
                            (x["price"] - 1) * s.quantity,
                        )
                        if s.max_price < 0:
                            state["constraints"] = new_constraints
                            return answer(
                                "No cheaper alternative is available below ₹0.",
                                unavailable=True,
                            )
                    if edit_info["less_spicy"]:
                        if x["spice_level"] == 0:
                            state["constraints"] = new_constraints
                            return answer(
                                "This is already the lowest spice level. Would you like a different dish?",
                                clarify=True,
                            )
                        s.max_spice = min(s.max_spice, x["spice_level"] - 1)
                        s.min_spice = 0
                    elif edit_info["more_spicy"]:
                        if x["spice_level"] >= 5:
                            state["constraints"] = new_constraints
                            return answer(
                                "This is already the highest spice level.",
                                clarify=True,
                            )
                        s.min_spice = max(s.min_spice, x["spice_level"] + 1)
                        s.max_spice = 5

                    if edit_info["target_dish"]:
                        s.query = edit_info["target_dish"]
                    elif not (
                        edit_info["cheaper"]
                        or edit_info["less_spicy"]
                        or edit_info["more_spicy"]
                        or edit_info["excluded"]
                        or edit_info["veg"]
                        or edit_info["jain"]
                        or edit_info["max_price"] is not None
                        or edit_info["max_eta"] is not None
                    ):
                        return answer(
                            "Which replacement dish would you like?", clarify=True
                        )
                    state["constraints"] = new_constraints
                else:
                    # 9. New search / ambiguous request.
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
                    if meta.get("unsupported_allergens"):
                        await invalidate_preview()
                        return answer(
                            "The catalogue only tracks peanut, tree_nut, egg, dairy, soy, shellfish, and gluten tags. I cannot verify "
                            + ", ".join(meta["unsupported_allergens"])
                            + " safely, so I did not add any dish.",
                            unavailable=True,
                        )
                    if not any(
                        [
                            s.query,
                            s.restaurant_name,
                            s.cuisine,
                            s.min_spice,
                            s.max_spice < 5,
                            s.max_price is not None,
                            s.jain,
                            s.exclude,
                            s.veg,
                            s.max_eta is not None,
                            s.min_rating,
                        ]
                    ):
                        return answer(
                            "Which dish or cuisine should I look for?", clarify=True
                        )
                    # Carry forward active session restrictions (never silently weaken them).
                    _apply_constraints(s, constraints)
                    new_constraints = _merge_constraints(constraints, s)

                # 10. Search eligible dishes via MCP.
                args = s.model_dump(exclude={"quantity"})
                args["dish_only"] = True
                if s.max_price is not None:
                    args["max_price"] = s.max_price // s.quantity
                hits = (await call("search_restaurants", **args))["restaurants"]
                # Defense-in-depth: also double-check returned picks against conversational constraints.
                hits = [h for h in hits if not _pick_conflicts(h, new_constraints)]
                if not hits:
                    if edit:
                        conflicts = _cart_conflicts(items, new_constraints)
                        if conflicts:
                            await invalidate_preview()
                            return answer(
                                "I couldn’t find a safe replacement. Your preview is cancelled because your cart conflicts with your restriction ("
                                + "; ".join(conflicts)
                                + "). Say ‘clear cart’ to start fresh.",
                                unavailable=True,
                            )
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
                    state["constraints"] = new_constraints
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
                state["constraints"] = new_constraints
                result = await preview()
                result["message"] = hit["name"] + " · " + result["message"]
                return result

            try:
                return await run()
            except ToolError as e:
                return {"message": str(e), "error": True}
