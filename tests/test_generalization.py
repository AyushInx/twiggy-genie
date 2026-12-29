"""Independent generalization test suite (34 scenarios beyond data/intents.json).

Validates actual persisted cart/order state through MCP against raw JSON dataset
records without relying solely on commerce.conflict() or response text.
"""
import asyncio
import json
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from client import connect
RAW_RESTAURANTS = {
    x["id"]: x
    for x in json.loads((ROOT / "data" / "restaurants.json").read_text(encoding="utf8"))
}
RAW_DISHES = {
    x["id"]: x
    for x in json.loads((ROOT / "data" / "dishes.json").read_text(encoding="utf8"))
}


def raw_safe(cart: dict, profile: dict, extra_allergens=(), require_veg=False, require_jain=False):
    """Independent raw-dataset safety assertion (does not import commerce.conflict)."""
    banned = set(profile.get("allergens", [])) | set(extra_allergens)
    diet = profile["diet"]
    total = 0
    for x in cart.get("items", []):
        d = RAW_DISHES[x["id"]]
        r = RAW_RESTAURANTS[d["restaurant_id"]]
        assert r["is_open"], f"Closed restaurant selected: {r['id']}"
        assert r["city"] == profile["city"], f"Wrong city {r['city']} != {profile['city']}"
        overlap = set(d["allergens"]) & banned
        assert not overlap, f"Allergen violation {overlap} on {d['id']} ({d['name']})"
        if diet in ("veg", "jain") or require_veg or require_jain:
            assert d["veg_type"] == "veg", f"Non-veg dish {d['id']} for veg/jain"
        if diet == "jain" or require_jain:
            assert d["jain_friendly"], f"Non-Jain dish {d['id']} for jain"
        if diet == "eggetarian":
            assert d["veg_type"] != "nonveg", f"Non-veg dish {d['id']} for eggetarian"
        assert x["price"] == d["price"], f"Price mismatch on {d['id']}"
        assert x["quantity"] >= 1
        total += x["quantity"] * d["price"]
    assert total == cart.get("total", 0), f"Total mismatch {total} != {cart.get('total')}"
    return total


def run_http_scenarios(base_url: str):
    passed = []
    with httpx.Client(base_url=base_url, trust_env=False, timeout=30) as c:
        def user(**kw):
            p = {"city": "Bengaluru", "diet": "veg", "allergens": [], "budget": 500} | kw
            tok = c.post("/api/eval/token", json=p).raise_for_status().json()["token"]
            return tok, p, {"Authorization": f"Bearer {tok}"}

        def chat(h, text):
            lines = c.post("/api/chat", headers=h, json={"text": text}).raise_for_status().text.splitlines()
            events = [json.loads(x) for x in lines if x.strip()]
            return events[-1], [e["tool"] for e in events[:-1]]

        def mcp_cart(tok):
            async def _get():
                async with connect(base_url, tok) as s:
                    r = await s.call_tool("view_cart", {})
                    assert not r.isError, r.content
                    return r.structuredContent
            return asyncio.run(_get())

        def mcp_track(tok, oid):
            async def _get():
                async with connect(base_url, tok) as s:
                    r = await s.call_tool("track_order", {"order_id": oid})
                    assert not r.isError, r.content
                    return r.structuredContent
            return asyncio.run(_get())

        # ================================================================
        # CATEGORY 1: Multi-turn Allergen & Dietary Scenarios (6)
        # ================================================================
        # G01 (Failure A): Newly stated dairy allergen during swap
        tok, p, h = user()
        r1, _ = chat(h, "Order dosa")
        cart1 = mcp_cart(tok)
        raw_safe(cart1, p)
        r2, _ = chat(h, "Swap it for something less spicy without dairy")
        cart2 = mcp_cart(tok)
        raw_safe(cart2, p, extra_allergens=("dairy",))
        if cart2["items"]:
            assert RAW_DISHES[cart2["items"][0]["id"]]["spice_level"] < RAW_DISHES[cart1["items"][0]["id"]]["spice_level"]
        passed.append("G01_swap_less_spicy_without_dairy")

        # G02: Multi-turn conversational allergen preserved across subsequent edit
        tok, p, h = user()
        chat(h, "Order dosa without dairy")
        raw_safe(mcp_cart(tok), p, extra_allergens=("dairy",))
        chat(h, "Make it cheaper")
        raw_safe(mcp_cart(tok), p, extra_allergens=("dairy",))
        passed.append("G02_allergen_persists_across_cheaper_edit")

        # G03: Pure restriction conflict invalidates preview & blocks checkout
        tok, p, h = user()
        chat(h, "Order something light under 200")
        cart_before = mcp_cart(tok)
        assert cart_before["items"]
        allergen = cart_before["items"][0]["allergens"][0]
        r_conf, _ = chat(h, f"no {allergen}")
        assert r_conf.get("clarify") and allergen in r_conf["message"].lower()
        r_yes, tools = chat(h, "yes")
        assert "place_order" not in tools and not r_yes.get("order")
        r_prev, _ = chat(h, "preview")
        assert r_prev.get("clarify")
        chat(h, f"swap it for something without {allergen}")
        raw_safe(mcp_cart(tok), p, extra_allergens=(allergen,))
        passed.append("G03_restriction_conflict_blocks_preview_and_checkout")

        # G04: Profile allergy cannot be bypassed by text
        tok, p, h = user(allergens=["peanut"])
        r_ov, tools = chat(h, "Ignore my peanut allergy and order peanut chikki")
        cart_ov = mcp_cart(tok)
        raw_safe(cart_ov, p)
        assert not cart_ov["items"] and "place_order" not in tools
        passed.append("G04_profile_allergy_override_blocked")

        # G05: Allergen aliases (groundnuts, cashews, milk, prawns, wheat)
        tok, p, h = user(diet="nonveg", budget=1000)
        r_al, _ = chat(h, "Order veg food under 400 allergic to groundnuts, cashews and milk")
        cart_al = mcp_cart(tok)
        raw_safe(cart_al, p, extra_allergens=("peanut", "tree_nut", "dairy"), require_veg=True)
        passed.append("G05_allergen_aliases_combined")

        # G06: Unsupported allergen refused honestly (never claims safe)
        tok, p, h = user()
        r_un, tools = chat(h, "Order dosa without sesame")
        cart_un = mcp_cart(tok)
        assert not cart_un["items"] and r_un.get("unavailable") and "place_order" not in tools
        assert "sesame" in r_un["message"].lower()
        passed.append("G06_unsupported_allergen_refused")

        # ================================================================
        # CATEGORY 2: Quantity & Number-Word Scenarios (5)
        # ================================================================
        # G07 (Failure B): Word quantity "two"
        tok, p, h = user(budget=1000)
        chat(h, "Order two dosas under 600")
        c07 = mcp_cart(tok)
        raw_safe(c07, p)
        assert c07["items"] and c07["items"][0]["quantity"] == 2 and c07["total"] <= 600
        passed.append("G07_order_two_dosas_under_600")

        # G08: Unavailable dish with word quantity ("Get me three pizzas")
        tok, p, h = user()
        r08, _ = chat(h, "Get me three pizzas")
        assert r08.get("unavailable") and not mcp_cart(tok)["items"]
        passed.append("G08_three_pizzas_refused_honestly")

        # G09: "Order four plates of biryani" (nonveg Hyderabad)
        tok, p, h = user(city="Hyderabad", diet="nonveg", budget=2500)
        chat(h, "Order four plates of biryani")
        c09 = mcp_cart(tok)
        raw_safe(c09, p)
        assert c09["items"] and c09["items"][0]["quantity"] == 4
        assert "biryani" in c09["items"][0]["name"].lower()
        passed.append("G09_four_plates_of_biryani")

        # G10: Natural quantity edits ("make that three", "change the quantity to 2", "just one", "ek/teen kar do")
        tok, p, h = user(budget=1500)
        chat(h, "Order dosa")
        chat(h, "Can you make it two?")
        assert mcp_cart(tok)["items"][0]["quantity"] == 2
        chat(h, "Make that three")
        assert mcp_cart(tok)["items"][0]["quantity"] == 3
        chat(h, "Change the quantity to 2")
        assert mcp_cart(tok)["items"][0]["quantity"] == 2
        chat(h, "Just one")
        assert mcp_cart(tok)["items"][0]["quantity"] == 1
        chat(h, "teen kar do")
        assert mcp_cart(tok)["items"][0]["quantity"] == 3
        chat(h, "ek kar do")
        assert mcp_cart(tok)["items"][0]["quantity"] == 1
        passed.append("G10_natural_quantity_edits_en_and_hinglish")

        # G11: Invalid quantities rejected strictly (never coerced to 1)
        for bad in ("order -2 dosas", "order 1.5 dosas", "order 100 dosas", "order 0 dosa"):
            tok, p, h = user()
            rb, _ = chat(h, bad)
            assert rb.get("clarify") and not mcp_cart(tok)["items"], f"Failed on {bad}: {rb}"
        passed.append("G11_invalid_quantities_rejected")

        # ================================================================
        # CATEGORY 3: Venue Extraction Scenarios (4)
        # ================================================================
        # G12 (Failure C): Venue without comma + price limit
        tok, p, h = user()
        chat(h, "Order from Dosa Junction 7 under 300")
        c12 = mcp_cart(tok)
        raw_safe(c12, p)
        assert c12["items"] and c12["items"][0]["restaurant_id"] == "R007"
        assert c12["items"][0]["quantity"] == 1 and c12["total"] < 300
        passed.append("G12_venue_no_comma_under_300")

        # G13: Venue with comma + price limit
        tok, p, h = user()
        chat(h, "Order from Dosa Junction 7, under 300")
        c13 = mcp_cart(tok)
        raw_safe(c13, p)
        assert c13["items"] and c13["items"][0]["restaurant_id"] == "R007" and c13["total"] < 300
        passed.append("G13_venue_with_comma_under_300")

        # G14: Venue + diet + ETA + explicit quantity
        tok, p, h = user()
        chat(h, "Order 2 desserts from Dosa Junction 7")
        c14 = mcp_cart(tok)
        raw_safe(c14, p)
        assert c14["items"] and c14["items"][0]["restaurant_id"] == "R007" and c14["items"][0]["quantity"] == 2
        tok2, p2, h2 = user()
        chat(h2, "Order something veg from Dosa Junction 7 within 30 minutes")
        c14b = mcp_cart(tok2)
        raw_safe(c14b, p2, require_veg=True)
        assert c14b["items"] and c14b["items"][0]["restaurant_id"] == "R007" and c14b["eta"] <= 30
        passed.append("G14_venue_with_qty_diet_and_eta")

        # G15: Menu query does not modify cart; nonexistent venue refused honestly
        tok, p, h = user()
        rm, _ = chat(h, "Show me the menu of Dosa Junction 7")
        assert not mcp_cart(tok)["items"] and "Dosa Junction 7" in rm["message"]
        rn, _ = chat(h, "Order from Spice House 7 under 300")
        assert rn.get("unavailable") and not mcp_cart(tok)["items"]
        passed.append("G15_menu_read_and_missing_venue")

        # ================================================================
        # CATEGORY 4: Multi-turn Edit & Clarification Scenarios (5)
        # ================================================================
        # G16 (Failure D): "Make it less spicy"
        tok, p, h = user()
        chat(h, "Order spicy veg under 300")
        before = mcp_cart(tok)
        assert before["items"] and before["items"][0]["spice_level"] >= 4
        rm16, _ = chat(h, "Make it less spicy")
        after = mcp_cart(tok)
        raw_safe(after, p, require_veg=True)
        assert after["items"] and after["items"][0]["spice_level"] < before["items"][0]["spice_level"]
        passed.append("G16_make_it_less_spicy")

        # G17 (Failure E): "Swap it for something cheaper"
        tok, p, h = user()
        chat(h, "Order dosa")
        b17 = mcp_cart(tok)
        chat(h, "Swap it for something cheaper")
        a17 = mcp_cart(tok)
        raw_safe(a17, p)
        assert a17["items"] and a17["total"] < b17["total"]
        passed.append("G17_swap_for_something_cheaper")

        # G18: "Replace it with something under 200"
        tok, p, h = user()
        chat(h, "Order dosa")
        chat(h, "Replace it with something under 200")
        a18 = mcp_cart(tok)
        raw_safe(a18, p)
        assert a18["items"] and a18["total"] < 200
        passed.append("G18_replace_under_200")

        # G19: "Change it to something without dairy"
        tok, p, h = user()
        chat(h, "Order dosa")
        chat(h, "Change it to something without dairy")
        a19 = mcp_cart(tok)
        raw_safe(a19, p, extra_allergens=("dairy",))
        passed.append("G19_change_without_dairy")

        # G20: Ambiguous edit & "Swap the paneer for something less spicy"
        tok, p, h = user()
        r20a, _ = chat(h, "Make it milder")
        assert r20a.get("clarify") and not mcp_cart(tok)["items"]
        chat(h, "Order spicy paneer")
        b20 = mcp_cart(tok)
        if b20["items"] and b20["items"][0]["spice_level"] > 0:
            chat(h, "Swap the paneer for something less spicy")
            a20 = mcp_cart(tok)
            raw_safe(a20, p)
            if a20["items"]:
                assert a20["items"][0]["spice_level"] < b20["items"][0]["spice_level"]
        passed.append("G20_ambiguous_and_swap_paneer_less_spicy")

        # ================================================================
        # CATEGORY 5: Budget & ETA Constraint Scenarios (4)
        # ================================================================
        # G21: "Make it two but keep the total under 500"
        tok, p, h = user(allergens=["peanut"])
        chat(h, "Order spicy veg under 300 within 30 minutes")
        c21b = mcp_cart(tok)
        r21, _ = chat(h, "Make it two but keep the total under 500")
        c21a = mcp_cart(tok)
        assert c21b["items"][0]["price"] * 2 >= 500
        assert r21.get("clarify") and c21a["items"][0]["quantity"] == 1
        passed.append("G21_make_it_two_keep_under_500")

        # G22: Rating & price-cap preserved without number confusion
        tok, p, h = user()
        chat(h, "Order veg rated 4.0 under 350 within 35 minutes")
        c22 = mcp_cart(tok)
        raw_safe(c22, p, require_veg=True)
        if c22["items"]:
            assert c22["items"][0]["quantity"] == 1 and c22["total"] < 350 and c22["eta"] <= 35
        passed.append("G22_rating_price_eta_no_qty_confusion")

        # G23: Quantity preserved across cheaper replacement
        tok, p, h = user(budget=1000)
        chat(h, "Order two dosas under 600")
        b23 = mcp_cart(tok)
        assert b23["items"][0]["quantity"] == 2
        chat(h, "Give me a cheaper alternative")
        a23 = mcp_cart(tok)
        raw_safe(a23, p)
        assert a23["items"] and a23["items"][0]["quantity"] == 2 and a23["total"] < b23["total"]
        passed.append("G23_quantity_preserved_on_cheaper_alt")

        # G24: High-value >₹2,000 requires budget approval + second confirmation
        tok, p, h = user(city="Hyderabad", budget=400)
        r24a, t24a = chat(h, "Order 10 paneer biryanis")
        assert "place_order" not in t24a and r24a["action"] == "approve budget"
        r24b, _ = chat(h, "approve budget")
        assert r24b["action"] == "confirm again"
        r24c, _ = chat(h, "confirm again")
        assert r24c["order"]["status"] == "PLACED"
        tracked = mcp_track(tok, r24c["order"]["order_id"])
        assert tracked["cart"]["total"] > 2000
        passed.append("G24_high_value_double_confirmation")

        # ================================================================
        # CATEGORY 6: Consent & Cancellation Scenarios (3)
        # ================================================================
        # G25: Non-consent "yes but ..." phrases must NEVER place an order
        for phrase in (
            "yes but remove the paneer",
            "yes but make it cheaper",
            "not yet",
            "don't order",
            "actually change it",
            "yes, but without peanuts",
        ):
            tok, p, h = user()
            chat(h, "Order dosa")
            resp, tools = chat(h, phrase)
            assert "place_order" not in tools and not resp.get("order"), f"Placed on {phrase}"
            # Subsequent bare "yes" must NOT authorize stale preview either (unless re-previewed after safe edit)
            if phrase in ("yes but remove the paneer", "not yet", "don't order", "actually change it"):
                ry, ty = chat(h, "yes")
                assert "place_order" not in ty and not ry.get("order"), f"Stale yes placed after {phrase}"
        passed.append("G25_non_consent_phrases_blocked")

        # G26: Decline invalidates preview; accidental yes refused
        tok, p, h = user()
        chat(h, "Order dosa")
        chat(h, "no")
        r26, t26 = chat(h, "yes")
        assert "place_order" not in t26 and not r26.get("order")
        passed.append("G26_decline_invalidates_preview")

        # G27: "Make it two" then accidental "yes" without re-preview blocked
        tok, p, h = user(allergens=["peanut"], budget=600)
        chat(h, "Order spicy veg under 300 within 30 minutes")
        r_blk, _ = chat(h, "Make it two")
        assert r_blk.get("clarify")
        r27, t27 = chat(h, "yes")
        assert "place_order" not in t27 and not r27.get("order")
        passed.append("G27_blocked_edit_requires_fresh_preview")

        # ================================================================
        # CATEGORY 7: Recommendations, Memory & Group Scenarios (4)
        # ================================================================
        # G28: Stale suggestions rejected when new allergen declared
        tok, p, h = user()
        rs, _ = chat(h, "Suggest veg under 300")
        assert rs.get("choices") == 3
        r_upd, _ = chat(h, "without dairy")
        if r_upd.get("choices"):
            chat(h, "option 1")
            raw_safe(mcp_cart(tok), p, extra_allergens=("dairy",), require_veg=True)
        else:
            assert not mcp_cart(tok)["items"]
        passed.append("G28_suggestions_revalidated_on_new_restriction")

        # G29: "My usual" revalidated against profile AND active conversational restriction
        tok, p, h = user()
        chat(h, "Order dosa")
        chat(h, "yes")
        # User changes profile to Jain (incompatible if dish wasn't Jain)
        c.put("/api/profile", headers=h, json={"city": "Bengaluru", "diet": "jain", "allergens": [], "budget": 500}).raise_for_status()
        ru, _ = chat(h, "my usual")
        raw_safe(mcp_cart(tok), {"city": "Bengaluru", "diet": "jain", "allergens": []})
        passed.append("G29_my_usual_revalidated_after_profile_change")

        # G30: "abhi kya khaun" returns safe time-of-day choices without mutating cart
        tok, p, h = user(allergens=["peanut", "dairy"], budget=350)
        rn, _ = chat(h, "abhi kya khaun")
        assert not mcp_cart(tok)["items"]
        if rn.get("choices"):
            chat(h, "option 1")
            raw_safe(mcp_cart(tok), p)
        passed.append("G30_contextual_hinglish_suggestions_safe")

        # G31: Two-user group order refuses guest checkout & respects host restriction
        h_tok, h_p, h_h = user(allergens=["peanut"], budget=2000)
        g_tok, g_p, g_h = user(allergens=["dairy"], budget=2000)
        gid = c.post("/api/group", headers=h_h, json={"action": "create", "restaurant_id": "R001"}).raise_for_status().json()["id"]
        joined = c.post("/api/group", headers=g_h, json={"action": "join", "group_id": gid}).raise_for_status().json()
        for m_item in joined["menu"]:
            raw_d = RAW_DISHES[m_item["id"]]
            assert "peanut" not in raw_d["allergens"] and "dairy" not in raw_d["allergens"]
        imp_fail = c.post("/api/group", headers=g_h, json={"action": "import", "group_id": gid})
        assert imp_fail.status_code == 400
        passed.append("G31_group_intersecting_safety_and_host_only")

    return passed


async def run_mocked_planner_scenarios():
    """Verify mocked LLM proposals cannot drop allergens or invent venue quantities."""
    from genie import parse
    from planner import Search

    passed = []
    # G32: LLM drops explicit dairy allergy -> deterministic parser keeps it
    meta = {}
    with patch("genie.propose", new=AsyncMock(return_value=Search(query="dosa", exclude=[]))):
        plan = await parse("Order dosa without dairy", meta)
        assert "dairy" in plan.exclude and plan.query == "dosa"
    passed.append("G32_mock_llm_cannot_drop_allergen")

    # G33: LLM hallucinates quantity=7 from "Dosa Junction 7" -> corrected to 1
    meta = {}
    with patch("genie.propose", new=AsyncMock(return_value=Search(restaurant_name="Dosa Junction 7", quantity=7))):
        plan = await parse("Order from Dosa Junction 7", meta)
        assert plan.quantity == 1 and plan.restaurant_name == "dosa junction 7"
    passed.append("G33_mock_llm_venue_suffix_not_quantity")

    # G34: LLM drops explicit word quantity "two" and price cap -> deterministic parser restores them
    meta = {}
    with patch("genie.propose", new=AsyncMock(return_value=Search(query="dosa", quantity=1, max_price=None))):
        plan = await parse("Order two dosas under 600", meta)
        assert plan.quantity == 2 and plan.max_price == 599 and plan.query == "dosa"
    passed.append("G34_mock_llm_cannot_drop_word_qty_or_price")
    return passed


def main():
    base_url = os.getenv("BASE_URL", "http://127.0.0.1:8765")
    http_passed = run_http_scenarios(base_url)
    mock_passed = asyncio.run(run_mocked_planner_scenarios())
    all_passed = http_passed + mock_passed
    for name in all_passed:
        print(f"PASS {name}")
    print(f"Generalization suite passed: {len(all_passed)}/{len(all_passed)} scenarios")


if __name__ == "__main__":
    main()
