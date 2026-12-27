"""The model may only propose search filters. Code owns every cart transition."""

import asyncio
import re
import time

from pydantic import BaseModel, Field

from client import connect
from commerce import (
    Allergen,
    load,
    load_chat_restrictions,
    save_chat_restrictions,
    transaction,
)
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
    t = text.replace("\u2019", "'")
    t = re.sub(r"\b(?:teekha|tikha|teekhi)\b", "spicy", t)
    t = re.sub(
        r"\b(?:mujhe|mere ko|mujhko|humein|humko)\s+([^.!?;,]+?)\s+se\s+allerg(?:y|ies|ic)\s+(?:hai|hain)\b",
        r"allergic to \1",
        t,
    )
    t = re.sub(
        r"\b([^.!?;,]+?)\s+se\s+allerg(?:y|ies|ic)\s+(?:hai|hain)\b",
        r"allergic to \1",
        t,
    )
    t = re.sub(
        r"\b(?:mujhe|mere ko|mujhko)\s+([^.!?;,]+?)\s+(?:nahi|nahin)\s+(?:chahiye|khata|khati|kha sakta|kha sakti)\b",
        r"no \1",
        t,
    )
    t = re.sub(
        r"\b([^.!?;,]+?)\s+mat\s+(?:daalna|dalna|dena|add karna)\b",
        r"no \1",
        t,
    )
    t = re.sub(r"\b(?:moongfali|mungfali)\s+(?:nahi|nahin)\b", "no peanut", t)
    t = re.sub(
        r"\b(\d+)\s*(?:rupaye|rs\.?)?\s*(?:ke|se)\s*(?:andar|kam)\b", r"under \1", t
    )
    t = re.sub(r"\b(\d+)\s*min(?:utes?)?\s*(?:mein|me)\b", r"\1 minutes", t)
    return t


_RESTRICTION_ITEM_STOP = {
    "a", "an", "the", "my", "your", "any", "it", "this", "that", "these", "those",
    "food", "dish", "meal", "order", "spicy", "mild", "hot", "cold", "late", "fast",
    "cheap", "cheaper", "something", "anything", "everything", "too", "very", "much",
    "so", "well", "good", "bad", "here", "there", "now", "today", "please", "thanks",
    "with", "for", "from", "at", "in", "on", "under", "below", "within", "veg",
    "vegetarian", "jain", "nonveg", "paneer", "dosa", "biryani", "rice", "curry",
}

_ALLERGEN_PAT_ITEMS = [
    (key, re.compile(r"^(?:" + pat + r")\b")) for key, pat in ALLERGEN_ALIASES.items()
]
_UNSUP_SORTED = sorted(UNSUPPORTED_ALLERGENS, key=len, reverse=True)
_UNSUP_RE = re.compile(r"^(" + "|".join(re.escape(x) for x in _UNSUP_SORTED) + r")\b")
_NEGATED_ALLERGY_RE = re.compile(
    r"\b(?:i(?:'m| am)\s+(?:not|no longer|never)|(?:do not|don't|dont)\s+have\s+(?:a|an|any)?)\s*"
    r"(?:allergic to|[^.!?;,]{0,25}allerg(?:y|ies))\b"
)
_DECL_PREFIX_RE = re.compile(
    r"\b(?:"
    r"i(?:'m| am)\s+(?:also\s+|severely\s+|very\s+|mildly\s+)?(?:allergic|intolerant)\s+to|"
    r"i\s+have\s+(?:a\s+|an\s+|severe\s+|mild\s+)?allerg(?:y|ies)\s+to|"
    r"i\s+(?:cannot|can't|cant|don't|dont|do not|must not|should not|won't|wont)\s+(?:eat|have|take|consume)|"
    r"allergic\s+to|intolerant\s+to|allergy\s+to|allergies\s+to|"
    r"no|without|avoid|free\s+of|exclude"
    r")\s+([^.!?;]+)"
)
_PURE_ORDER_OR_EDIT_RE = re.compile(
    r"\b(?:order|get me|give me|bring me|send me|show|suggest|recommend|find|menu|"
    r"swap|replace|change|switch|make it|make that|cheaper|spicy|spicier|milder|mild|"
    r"light|under|below|within|budget|mins?|minutes?|rating|rated|from|at|track|cancel|"
    r"preview|yes|haan|approve|confirm|usual|repeat|dosa|biryani|idli|vada|chikki|"
    r"custard|pulao|curry|naan|roti|paratha|pizza|burger|salad|dessert|sweets?|dinner|"
    r"lunch|breakfast|snack)\b"
)


def _consume_allergen_list(remaining: str, allow_unknown: bool = False) -> tuple[list[Allergen], list[str], str]:
    excluded: list[Allergen] = []
    unsupported: list[str] = []
    rem = remaining.strip()
    while rem:
        if m := re.match(r"^(?:any\s+|all\s+)?nuts?\b", rem):
            excluded.extend(["peanut", "tree_nut"])
            rem = rem[m.end() :]
        else:
            matched = next(
                ((key, pat.match(rem)) for key, pat in _ALLERGEN_PAT_ITEMS if pat.match(rem)),
                None,
            )
            if matched:
                key, m = matched
                excluded.append(key)
                rem = rem[m.end() :]
            elif u := _UNSUP_RE.match(rem):
                unsupported.append(u[1])
                rem = rem[u.end() :]
            elif allow_unknown and (
                unk := re.match(r"^([a-z][a-z-]{2,20})\b", rem)
            ) and unk[1] not in _RESTRICTION_ITEM_STOP:
                unsupported.append(unk[1])
                rem = rem[unk.end() :]
            else:
                break
        sep = re.match(r"^\s*(?:,\s*(?:and\s+|or\s+)?|and\s+|or\s+|&\s*)", rem)
        if not sep:
            break
        rem = rem[sep.end() :]
    return excluded, unsupported, rem.strip()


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
    """Return (supported_exclusions, unsupported_allergen_terms) from natural EN/Hinglish text."""
    norm = _normalize_hinglish(t.lower())
    # Strip negated allergy disclaimers so "I'm not allergic to peanuts" isn't added.
    cleaned = _NEGATED_ALLERGY_RE.sub(" ", norm)
    excluded: list[Allergen] = []
    unsupported: list[str] = []

    for clause in _DECL_PREFIX_RE.finditer(cleaned):
        prefix = cleaned[clause.start() : clause.start(1)].lower()
        is_explicit_allergy = bool(re.search(r"allerg|intoleran", prefix))
        ex, un, _ = _consume_allergen_list(clause[1], allow_unknown=is_explicit_allergy)
        excluded.extend(ex)
        unsupported.extend(un)

    for key, pat in ALLERGEN_ALIASES.items():
        if re.search(r"\b(?:" + pat + r")[ -]free\b", cleaned) or re.search(
            r"\b(?:" + pat + r")\s+(?:allerg(?:y|ies|ic)|intoleran(?:ce|t))\b", cleaned
        ):
            excluded.append(key)
    for term in _UNSUP_SORTED:
        if re.search(
            r"\b" + re.escape(term) + r"(?:[ -]free|\s+(?:allerg(?:y|ies|ic)|intoleran(?:ce|t)))\b",
            cleaned,
        ):
            unsupported.append(term)
    # Catch "I have a <unknown> allergy" / "<unknown> allergy" declarations cleanly.
    if m_unk := re.finditer(
        r"\b(?:i have\s+(?:a\s+|an\s+|severe\s+|mild\s+)?|have\s+(?:a\s+|an\s+)?|my\s+)([a-z][a-z-]{2,20})\s+allerg(?:y|ies)\b",
        cleaned,
    ):
        for m in m_unk:
            cand = m[1]
            if cand in _RESTRICTION_ITEM_STOP:
                continue
            if not any(pat.match(cand) for _, pat in _ALLERGEN_PAT_ITEMS):
                unsupported.append(cand)

    return list(dict.fromkeys(excluded)), list(dict.fromkeys(unsupported))


def _is_pure_restriction_statement(t: str, excluded: list[Allergen], unsupported: list[str]) -> bool:
    """True when the turn declares dietary/allergy restrictions without ordering or editing."""
    if not (excluded or unsupported):
        return False
    norm = _normalize_hinglish(t.lower()).strip(" ,.;:!?")
    if _NEGATED_ALLERGY_RE.search(norm):
        return False
    # If the message names any catalogue cuisine or dish, treat it as a request with restrictions.
    if any(k in norm for k in cuisines) or any(
        re.search(r"\b" + re.escape(n) + r"\b", norm) for n in names
    ):
        return False
    # If the user also issued an ordering/search/edit/consent command, do not swallow it.
    if re.search(
        r"\b(?:order|get me|give me|bring me|send me|show|suggest|recommend|find|menu|"
        r"want|need|craving|food|meal|dish|swap|replace|change|switch|make it|make that|"
        r"cheaper|spicy|spicier|milder|mild|under|below|within|budget|mins?|minutes?|"
        r"rating|rated|from|track|cancel|preview|yes|haan|approve|confirm|usual|repeat|"
        r"dinner|lunch|breakfast|snack|veg|vegetarian|jain)\b",
        norm,
    ):
        return False
    return bool(
        re.search(
            r"\b(?:allergic|allergy|allergies|intolerant|intolerance|cannot eat|can't eat|"
            r"cant eat|don't eat|dont eat|do not eat|must not eat|should not eat|"
            r"won't eat|wont eat|avoid|exclude|without|no|free of)\b",
            norm,
        )
        or re.search(r"[ -]free\b", norm)
    )


def _detect_restriction_reset(t: str) -> tuple[bool, list[str]]:
    """Detect explicit temporary conversational restriction resets (never alters saved profile)."""
    norm = t.strip().lower().strip("!.?")
    if re.fullmatch(
        r"(?:clear|reset|remove)\s+(?:all\s+)?(?:temporary\s+|chat\s+|unsupported\s+)?(?:allerg(?:y|ies)|restrictions?)",
        norm,
    ):
        return True, []
    if m := re.fullmatch(
        r"(?:forget|clear|remove)\s+(?:the\s+|my\s+)?([a-z][a-z _-]{2,24}?)(?:\s+(?:allerg(?:y|y restriction)|restriction))?",
        norm,
    ):
        target = m[1].strip()
        if re.search(r"\b(?:forget|restriction)\b", norm) and target not in _RESTRICTION_ITEM_STOP:
            # Never allow removing a dish/cart via this path; only allergen names/keys.
            ex, un, _ = _consume_allergen_list(target, allow_unknown=True)
            terms = list(dict.fromkeys(list(ex) + list(un)))
            if terms:
                return True, terms
    return False, []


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


def _merge_constraints(base: dict, new_plan: Search, unsupported=()) -> dict:
    """Copy-first merge of mandatory session restrictions with newly parsed filters."""
    merged = {
        "exclude": list(dict.fromkeys(list(base.get("exclude", ())) + list(new_plan.exclude))),
        "unsupported": list(dict.fromkeys(list(base.get("unsupported", ())) + list(unsupported))),
        "veg": bool(base.get("veg") or new_plan.veg),
        "jain": bool(base.get("jain") or new_plan.jain),
        "max_price": new_plan.max_price if new_plan.max_price is not None else base.get("max_price"),
        "max_eta": new_plan.max_eta if new_plan.max_eta is not None else base.get("max_eta"),
        "min_rating": max(float(base.get("min_rating", 0)), float(new_plan.min_rating)),
    }
    return merged


def _load_durable_constraints(user: int, state: dict) -> dict:
    """Union durable SQLite chat_restrictions with in-memory constraints (fail-closed across restarts)."""
    with transaction() as db:
        durable = load_chat_restrictions(db, user)
    cur = state.setdefault(
        "constraints", {"exclude": [], "unsupported": [], "veg": False, "jain": False}
    )
    merged = {
        "exclude": list(dict.fromkeys(list(durable["exclude"]) + list(cur.get("exclude", ())))),
        "unsupported": list(dict.fromkeys(list(durable["unsupported"]) + list(cur.get("unsupported", ())))),
        "veg": bool(durable["veg"] or cur.get("veg", False)),
        "jain": bool(durable["jain"] or cur.get("jain", False)),
        "max_price": cur.get("max_price"),
        "max_eta": cur.get("max_eta"),
        "min_rating": float(cur.get("min_rating", 0)),
    }
    state["constraints"] = merged
    return merged


def _persist_constraints(user: int, constraints: dict) -> None:
    with transaction() as db:
        save_chat_restrictions(db, user, constraints)


def _format_unsupported_block(terms: list[str]) -> str:
    return (
        "The catalogue only tracks peanut, tree_nut, egg, dairy, soy, shellfish, and gluten tags. "
        "I cannot verify "
        + ", ".join(terms)
        + " safely, so I did not add or approve any dish and checkout is blocked until you address it "
        "(say ‘forget "
        + terms[0]
        + "’ or ‘clear restrictions’ to remove only this temporary chat restriction)."
    )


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
    safe_swap = bool(re.search(r"\b(?:safe|something safe|safe option|safe alternative)\b", masked))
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
    if is_swap_verb and not (less_spicy or more_spicy or cheaper or safe_swap or excluded or max_price is not None or max_eta is not None):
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
        "safe_swap": safe_swap,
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
                constraints = _load_durable_constraints(user, state)
                profile_allergens = set(profile.allergens)

                def answer(msg, **kw):
                    return dict(message=msg, cart=cart, **kw)

                async def invalidate_preview():
                    nonlocal cart
                    state.pop("key", None)
                    state["extra"] = False
                    cart = await call("discard_preview")

                async def preview():
                    nonlocal cart
                    if constraints.get("unsupported"):
                        await invalidate_preview()
                        return answer(
                            _format_unsupported_block(constraints["unsupported"]),
                            unavailable=True,
                        )
                    conflicts = _cart_conflicts(cart["items"], constraints)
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

                # 0. Explicit reset of temporary conversational restrictions ONLY (never modifies saved profile).
                is_reset_r, reset_terms = _detect_restriction_reset(t)
                if is_reset_r:
                    protected = [x for x in reset_terms if x in profile_allergens]
                    if reset_terms:
                        constraints["exclude"] = [
                            x for x in constraints["exclude"] if x not in reset_terms
                        ]
                        constraints["unsupported"] = [
                            x for x in constraints["unsupported"] if x not in reset_terms
                        ]
                    else:
                        constraints["exclude"] = []
                        constraints["unsupported"] = []
                        constraints["veg"] = False
                        constraints["jain"] = False
                    _persist_constraints(user, constraints)
                    state["constraints"] = constraints
                    await invalidate_preview()
                    if protected:
                        return answer(
                            "Saved profile restrictions ("
                            + ", ".join(protected)
                            + ") cannot be removed in chat. Temporary chat restrictions have been updated; update your Profile settings to change saved allergies.",
                            clarify=True,
                        )
                    return answer(
                        "Temporary chat restrictions updated. Saved profile allergies remain active. Type preview to review your cart or search for something new."
                    )

                # 0b. Centralized pre-dispatch restriction extraction (runs before every intent branch).
                norm_turn = _normalize_hinglish(t)
                is_nc, nc_rest = _is_non_consent_modifier(t)
                scan_text = nc_rest if is_nc and nc_rest else t
                # Only guard against "ignore my <profile allergen> allergy" overriding profile.
                turn_excl, turn_unsup = extract_allergens(scan_text)
                if turn_excl or turn_unsup:
                    prev_excl = set(constraints["exclude"])
                    prev_unsup = set(constraints["unsupported"])
                    constraints["exclude"] = list(
                        dict.fromkeys(constraints["exclude"] + turn_excl)
                    )
                    constraints["unsupported"] = list(
                        dict.fromkeys(constraints["unsupported"] + turn_unsup)
                    )
                    _persist_constraints(user, constraints)
                    state["constraints"] = constraints
                    newly_added_excl = [x for x in turn_excl if x not in prev_excl]
                    newly_added_unsup = [x for x in turn_unsup if x not in prev_unsup]
                    if turn_unsup:
                        await invalidate_preview()
                        state.pop("suggestions", None)
                        return answer(
                            _format_unsupported_block(constraints["unsupported"]),
                            unavailable=True,
                        )
                    # If the user just sent a pure restriction statement (e.g. "I am allergic to peanuts",
                    # "I cannot eat peanuts", "Mujhe moongfali se allergy hai"), handle immediately!
                    if _is_pure_restriction_statement(scan_text, turn_excl, turn_unsup):
                        if is_nc:
                            await invalidate_preview()
                        conflicts = _cart_conflicts(items, constraints)
                        if items and conflicts:
                            await invalidate_preview()
                            state.pop("suggestions", None)
                            return answer(
                                "Preview cancelled because your cart conflicts with your restriction ("
                                + "; ".join(conflicts)
                                + "). Say ‘swap for something safe’ or ‘clear cart’.",
                                clarify=True,
                            )
                        suggestions = state.get("suggestions")
                        if suggestions:
                            plan, picks = suggestions
                            safe_picks = [
                                p for p in picks if not _pick_conflicts(p, constraints)
                            ]
                            if not safe_picks:
                                state.pop("suggestions", None)
                                return answer(
                                    "None of those previous suggestions fit your new restriction ("
                                    + ", ".join(constraints["exclude"])
                                    + "). Please search again.",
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
                        if newly_added_excl or newly_added_unsup or items:
                            if items:
                                await invalidate_preview()
                                return answer(
                                    "Noted — I’ll avoid "
                                    + ", ".join(constraints["exclude"])
                                    + ". Your current cart has no conflicts. Type preview to review it before ordering."
                                )
                            return answer(
                                "Noted — I’ll avoid "
                                + ", ".join(constraints["exclude"])
                                + " for this chat. What would you like to order?"
                            )
                    # Non-pure restriction containing a conflict on an existing cart when not an edit/swap:
                    # invalidate stale preview immediately so subsequent "yes" cannot bypass it.
                    elif items and _cart_conflicts(items, constraints):
                        await invalidate_preview()
                        state.pop("suggestions", None)

                # 1. Exact checkout consent (only exact affirmative strings may place an order).
                if t in ("yes", "haan", "approve budget", "confirm again"):
                    if constraints.get("unsupported"):
                        await invalidate_preview()
                        return answer(
                            _format_unsupported_block(constraints["unsupported"]),
                            unavailable=True,
                        )
                    conflicts = _cart_conflicts(cart["items"], constraints)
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
                    saved_constraints = constraints
                    state.clear()
                    state["order"] = o["order_id"]
                    state["constraints"] = saved_constraints
                    cart = await call("view_cart")
                    return answer("Order placed. Track its progress below.", order=o)

                # 2. Non-consent modifiers ("yes, but without peanuts", "not yet", "don't order").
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
                    # Preserve active allergy/dietary restrictions across cart clears!
                    if constraints["exclude"] or constraints["unsupported"]:
                        msg = (
                            "Cart cleared. Your active restrictions ("
                            + ", ".join(constraints["exclude"] + constraints["unsupported"])
                            + ") remain in effect. What would you like instead?"
                        )
                        return answer(msg)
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
                    if constraints.get("unsupported"):
                        state.pop("suggestions", None)
                        await invalidate_preview()
                        return answer(
                            _format_unsupported_block(constraints["unsupported"]),
                            unavailable=True,
                        )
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
                # Drop stale suggestions if user moves on to another action.
                state.pop("suggestions", None)

                # 5. Time-of-day recommendations.
                if t in (
                    "suggest now",
                    "recommend now",
                    "what should i eat now",
                    "abhi kya khaun",
                ):
                    if constraints.get("unsupported"):
                        await invalidate_preview()
                        return answer(
                            _format_unsupported_block(constraints["unsupported"]),
                            unavailable=True,
                        )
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
                    if constraints.get("unsupported"):
                        await invalidate_preview()
                        return answer(
                            _format_unsupported_block(constraints["unsupported"]),
                            unavailable=True,
                        )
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
                    if constraints.get("unsupported"):
                        await invalidate_preview()
                        return answer(
                            _format_unsupported_block(constraints["unsupported"]),
                            unavailable=True,
                        )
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
                    _persist_constraints(user, new_constraints)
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
                        or edit_info["safe_swap"]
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
                        constraints["unsupported"] = list(
                            dict.fromkeys(
                                constraints["unsupported"] + meta["unsupported_allergens"]
                            )
                        )
                        _persist_constraints(user, constraints)
                        await invalidate_preview()
                        return answer(
                            _format_unsupported_block(constraints["unsupported"]),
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
                    _persist_constraints(user, new_constraints)

                # Block checkout/search mutations if unsupported allergen remains unresolved.
                if constraints.get("unsupported"):
                    await invalidate_preview()
                    return answer(
                        _format_unsupported_block(constraints["unsupported"]),
                        unavailable=True,
                    )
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
                _persist_constraints(user, new_constraints)
                result = await preview()
                result["message"] = hit["name"] + " · " + result["message"]
                return result

            try:
                return await run()
            except ToolError as e:
                return {"message": str(e), "error": True}
