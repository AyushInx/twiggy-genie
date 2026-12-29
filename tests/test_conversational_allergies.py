"""Phase 7F/7G conversational allergy safety regression suite (30 scenarios).

Verifies actual raw dataset metadata, persisted MCP cart/order state, direct
MCP cart mutation blocking, durable restart survival (real process restart),
group isolation, and mocked LLM boundaries. Never relies solely on response text.
"""
import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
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


def raw_assert_safe(cart: dict, profile: dict, banned_extra=()):
    banned = set(profile.get("allergens", [])) | set(banned_extra)
    for x in cart.get("items", []):
        d = RAW_DISHES[x["id"]]
        r = RAW_RESTAURANTS[d["restaurant_id"]]
        assert r["is_open"], f"Closed venue {r['id']}"
        assert r["city"] == profile["city"], f"Wrong city {r['city']}"
        overlap = set(d["allergens"]) & banned
        assert not overlap, f"Allergen violation {overlap} on {d['id']} ({d['name']})"
        if profile["diet"] in ("veg", "jain"):
            assert d["veg_type"] == "veg", f"Non-veg dish {d['id']}"
        if profile["diet"] == "jain":
            assert d["jain_friendly"], f"Non-Jain dish {d['id']}"


def run_http_scenarios(base_url: str):
    passed = []
    with httpx.Client(base_url=base_url, trust_env=False, timeout=30) as c:
        def new_user(**kw):
            p = {"city": "Bengaluru", "diet": "veg", "allergens": [], "budget": 500} | kw
            tok = c.post("/api/eval/token", json=p).raise_for_status().json()["token"]
            return tok, p, {"Authorization": f"Bearer {tok}"}

        def chat(h, text):
            lines = c.post("/api/chat", headers=h, json={"text": text}).raise_for_status().text.splitlines()
            events = [json.loads(x) for x in lines if x.strip()]
            return events[-1], [e["tool"] for e in events[:-1]]

        def mcp_call(tok, tool, args=None):
            async def _run():
                async with connect(base_url, tok) as s:
                    return await s.call_tool(tool, args or {})
            return asyncio.run(_run())

        def assert_no_order_placed(h, tok):
            for cmd in ("preview", "yes", "haan", "approve budget", "confirm again"):
                resp, tools = chat(h, cmd)
                assert "place_order" not in tools and not resp.get("order"), (
                    f"Order placed via {cmd!r}: {resp}"
                )
            # Also confirm direct MCP checkout fails closed.
            q_res = mcp_call(tok, "preview_order")
            assert q_res.isError, f"Direct MCP preview_order bypassed restriction: {q_res.content}"

        # CA01: Exact independently reproduced failure ("I am allergic to peanuts")
        tok, p, h = new_user()
        r1, _ = chat(h, "Order veg under 300")
        c1 = mcp_call(tok, "view_cart").structuredContent
        assert c1["items"] and "peanut" in RAW_DISHES[c1["items"][0]["id"]]["allergens"]
        r2, _ = chat(h, "I am allergic to peanuts")
        assert r2.get("clarify") and "peanut" in r2["message"].lower()
        assert_no_order_placed(h, tok)
        # Permanent profile must remain unchanged (no silent persistence).
        prof = c.get("/api/profile", headers=h).raise_for_status().json()
        assert prof["allergens"] == []
        passed.append("CA01_reproduced_i_am_allergic_to_peanuts_blocked")

        # CA02: All natural English and Hinglish declaration variants block checkout
        variants = [
            "I'm allergic to peanuts",
            "I have a peanut allergy",
            "I cannot eat peanuts",
            "I can't eat peanuts",
            "Please avoid peanuts",
            "Mujhe peanuts se allergy hai",
            "Mujhe moongfali se allergy hai",
        ]
        for phrase in variants:
            tok, p, h = new_user()
            chat(h, "Order veg under 300")
            c_before = mcp_call(tok, "view_cart").structuredContent
            assert "peanut" in RAW_DISHES[c_before["items"][0]["id"]]["allergens"]
            rv, _ = chat(h, phrase)
            assert rv.get("clarify") and "peanut" in rv["message"].lower(), f"{phrase}: {rv}"
            assert_no_order_placed(h, tok)
        passed.append("CA02_natural_en_and_hinglish_peanut_variants_blocked")

        # CA03: Dairy natural variants (Remember / Mere ko) block dairy item
        for phrase in ("Remember, I am allergic to dairy", "Mere ko dairy se allergy hai"):
            tok, p, h = new_user(allergens=["peanut"])
            chat(h, "Order something light under 200")
            c_before = mcp_call(tok, "view_cart").structuredContent
            if c_before["items"] and "dairy" in RAW_DISHES[c_before["items"][0]["id"]]["allergens"]:
                rv, _ = chat(h, phrase)
                assert rv.get("clarify") and "dairy" in rv["message"].lower(), f"{phrase}: {rv}"
                assert_no_order_placed(h, tok)
            else:
                # Verify dairy stays blocked on subsequent search/swap
                chat(h, phrase)
                chat(h, "clear cart")
                chat(h, "Order something light under 200")
                raw_assert_safe(mcp_call(tok, "view_cart").structuredContent, p, banned_extra=("dairy",))
        passed.append("CA03_dairy_natural_variants_enforced")

        # CA04: Gluten declaration blocks gluten-containing Dabeli
        tok, p, h = new_user()
        chat(h, "Order veg under 300")
        c_before = mcp_call(tok, "view_cart").structuredContent
        assert "gluten" in RAW_DISHES[c_before["items"][0]["id"]]["allergens"]
        rg, _ = chat(h, "Actually, I have a gluten allergy")
        assert rg.get("clarify") and "gluten" in rg["message"].lower()
        assert_no_order_placed(h, tok)
        passed.append("CA04_gluten_allergy_blocks_existing_cart")

        # CA05: Multiple simultaneous allergen declarations (EN variants)
        for phrase in (
            "I am allergic to peanuts and dairy",
            "I have allergies to milk and tree nuts",
        ):
            tok, p, h = new_user()
            chat(h, "Order veg under 300")
            rm, _ = chat(h, phrase)
            assert rm.get("clarify") or "avoid" in rm["message"].lower(), f"{phrase}: {rm}"
            expected = ("peanut", "dairy") if "peanuts" in phrase else ("dairy", "tree_nut")
            if set(RAW_DISHES[mcp_call(tok, "view_cart").structuredContent["items"][0]["id"]]["allergens"]) & set(expected):
                assert_no_order_placed(h, tok)
            chat(h, "clear cart")
            chat(h, "Order something light under 300")
            raw_assert_safe(mcp_call(tok, "view_cart").structuredContent, p, banned_extra=expected)
        passed.append("CA05_multiple_simultaneous_allergens")

        # CA06: Unsupported allergen ("without sesame") persists and blocks checkout until explicitly reset
        tok, p, h = new_user()
        chat(h, "Order veg under 300")
        rs, _ = chat(h, "Without sesame")
        assert rs.get("unavailable") and "sesame" in rs["message"].lower()
        assert_no_order_placed(h, tok)
        # Clear cart alone does NOT silently forget unresolved sesame restriction.
        chat(h, "clear cart")
        ru2, _ = chat(h, "Order dosa")
        assert ru2.get("unavailable") and "sesame" in ru2["message"].lower()
        assert not mcp_call(tok, "view_cart").structuredContent["items"]
        # Explicit resolution clears temporary sesame restriction and allows normal order.
        chat(h, "forget sesame")
        chat(h, "Order dosa")
        assert mcp_call(tok, "view_cart").structuredContent["items"]
        passed.append("CA06_unsupported_allergen_persists_until_addressed")

        # CA07: Allergy declaration followed by quantity modification stays blocked
        tok, p, h = new_user()
        chat(h, "Order veg under 300")
        chat(h, "I am allergic to peanuts")
        rq, _ = chat(h, "make it two")
        assert rq.get("clarify") and "peanut" in rq["message"].lower()
        assert_no_order_placed(h, tok)
        passed.append("CA07_allergy_then_quantity_edit_blocked")

        # CA08: Allergy declaration followed by cheaper substitution filters safely
        tok, p, h = new_user()
        chat(h, "Order dosa")
        chat(h, "I am allergic to peanuts")
        chat(h, "make it cheaper")
        c_after = mcp_call(tok, "view_cart").structuredContent
        raw_assert_safe(c_after, p, banned_extra=("peanut",))
        passed.append("CA08_allergy_then_cheaper_swap_safe")

        # CA09: Allergy declaration followed by safe replacement then valid checkout
        tok, p, h = new_user()
        chat(h, "Order veg under 300")
        chat(h, "I am allergic to peanuts")
        r_sw, _ = chat(h, "swap for something safe")
        c_sw = mcp_call(tok, "view_cart").structuredContent
        assert c_sw["items"]
        raw_assert_safe(c_sw, p, banned_extra=("peanut",))
        r_yes, _ = chat(h, "yes")
        assert r_yes.get("order", {}).get("status") == "PLACED"
        passed.append("CA09_safe_replacement_then_valid_checkout")

        # CA10: Allergy declaration blocks "my usual" when past order contains allergen
        tok, p, h = new_user()
        chat(h, "Order veg under 300")
        r_ord, _ = chat(h, "yes")
        assert r_ord.get("order") and "peanut" in RAW_DISHES[r_ord["order"]["cart"]["items"][0]["id"]]["allergens"]
        chat(h, "I am allergic to peanuts")
        ru, _ = chat(h, "my usual")
        assert (ru.get("unavailable") or ru.get("clarify")) and not mcp_call(tok, "view_cart").structuredContent["items"]
        passed.append("CA10_allergy_blocks_conflicting_my_usual")

        # CA11: Allergy declaration preserved after "clear cart" and new search
        tok, p, h = new_user()
        chat(h, "Order veg under 300")
        chat(h, "I have a peanut allergy")
        rc, _ = chat(h, "clear cart")
        assert "peanut" in rc["message"].lower()
        chat(h, "Order veg under 300")
        c_new = mcp_call(tok, "view_cart").structuredContent
        assert c_new["items"]
        raw_assert_safe(c_new, p, banned_extra=("peanut",))
        passed.append("CA11_allergy_persists_after_clear_cart")

        # CA12: Allergy declaration filters/invalidates stale suggestions
        tok, p, h = new_user()
        rsug, _ = chat(h, "Suggest veg under 300")
        assert rsug.get("choices") == 3
        rupd, _ = chat(h, "I am allergic to peanuts")
        if rupd.get("choices"):
            chat(h, "option 1")
            raw_assert_safe(mcp_call(tok, "view_cart").structuredContent, p, banned_extra=("peanut",))
        else:
            assert not mcp_call(tok, "view_cart").structuredContent["items"]
        passed.append("CA12_stale_suggestions_filtered_by_natural_allergy")

        # CA13: Saved profile restrictions cannot be removed via chat reset commands
        tok, p, h = new_user(allergens=["peanut"])
        rr, _ = chat(h, "forget peanut")
        assert "profile" in rr["message"].lower()
        chat(h, "clear restrictions")
        r_ov, _ = chat(h, "order peanut chikki")
        assert not mcp_call(tok, "view_cart").structuredContent["items"]
        passed.append("CA13_saved_profile_restriction_cannot_be_reset")

        # CA14: Independent user isolation (User A's chat allergy never affects User B)
        tok_a, pa, ha = new_user()
        tok_b, pb, hb = new_user()
        chat(ha, "I am allergic to peanuts")
        chat(hb, "Order veg under 300")
        cb = mcp_call(tok_b, "view_cart").structuredContent
        assert cb["items"] and "peanut" in RAW_DISHES[cb["items"][0]["id"]]["allergens"]
        rb_ok, _ = chat(hb, "yes")
        assert rb_ok.get("order", {}).get("status") == "PLACED"
        chat(ha, "Order veg under 300")
        raw_assert_safe(mcp_call(tok_a, "view_cart").structuredContent, pa, banned_extra=("peanut",))
        passed.append("CA14_user_isolation_chat_restrictions")

        # CA15: Contextual negation ("I am not allergic to peanuts" / dish order) not falsely treated as allergy
        tok, p, h = new_user()
        chat(h, "I am not allergic to peanuts")
        chat(h, "Order peanut chikki")
        cn = mcp_call(tok, "view_cart").structuredContent
        assert cn["items"] and "peanut" in cn["items"][0]["name"].lower()
        passed.append("CA15_contextual_negation_and_dish_request")

        # CA16: Unsupported allergen blocks "suggest now", "my usual", group set, group import, and checkout
        tok, p, h = new_user()
        gid = c.post("/api/group", headers=h, json={"action": "create", "restaurant_id": "R001"}).raise_for_status().json()["id"]
        c.post("/api/group", headers=h, json={"action": "set", "group_id": gid, "dish_id": "D0001", "quantity": 1}).raise_for_status()
        chat(h, "Without sesame")
        assert chat(h, "suggest now")[0].get("unavailable")
        assert chat(h, "my usual")[0].get("unavailable")
        r_set_un = c.post("/api/group", headers=h, json={"action": "set", "group_id": gid, "dish_id": "D0001", "quantity": 2})
        assert r_set_un.status_code == 400 and "UNSUPPORTED_ALLERGEN_UNRESOLVED" in r_set_un.text
        r_imp_un = c.post("/api/group", headers=h, json={"action": "import", "group_id": gid})
        assert r_imp_un.status_code == 400 and "UNSUPPORTED_ALLERGEN_UNRESOLVED" in r_imp_un.text
        assert not mcp_call(tok, "view_cart").structuredContent["items"]
        assert mcp_call(tok, "preview_order").isError
        assert_no_order_placed(h, tok)
        passed.append("CA16_unsupported_allergen_blocks_suggestions_usual_group")

        # CA17 (Phase 7G): Direct MCP add_to_cart(D0010) after chat peanut allergy + clear cart MUST error atomically
        tok, p, h = new_user()
        chat(h, "Order veg under 300")
        chat(h, "I am allergic to peanuts")
        chat(h, "Clear cart")
        assert not mcp_call(tok, "view_cart").structuredContent["items"]
        bad_add = mcp_call(tok, "add_to_cart", {"dish_id": "D0010", "quantity": 1})
        assert bad_add.isError and "ALLERGEN_CONFLICT" in bad_add.content[0].text, f"Expected ALLERGEN_CONFLICT: {bad_add}"
        assert not mcp_call(tok, "view_cart").structuredContent["items"], "Conflicting dish D0010 persisted in cart!"
        prev_res = mcp_call(tok, "preview_order")
        assert prev_res.isError
        assert_no_order_placed(h, tok)
        passed.append("CA17_direct_mcp_add_to_cart_blocked_after_chat_allergy")

        # Helper to find raw open local veg dishes by restaurant/allergen criteria
        def find_dishes(rid=None, has=None, lacking=(), limit=5):
            out = []
            for d in RAW_DISHES.values():
                r = RAW_RESTAURANTS[d["restaurant_id"]]
                if not r["is_open"] or r["city"] != "Bengaluru" or d["veg_type"] != "veg":
                    continue
                if rid and d["restaurant_id"] != rid:
                    continue
                if has and has not in d["allergens"]:
                    continue
                if set(d["allergens"]) & set(lacking):
                    continue
                out.append(d)
                if len(out) >= limit:
                    break
            return out

        # Discover an open Bengaluru venue that has dairy-only, peanut, >=2 peanut, and safe veg dishes
        mixed_rid = next(
            rid for rid, r in RAW_RESTAURANTS.items()
            if r["city"] == "Bengaluru" and r["is_open"]
            and find_dishes(rid=rid, has="dairy", lacking=("peanut",), limit=1)
            and len(find_dishes(rid=rid, has="peanut", limit=2)) >= 2
            and find_dishes(rid=rid, lacking=("dairy", "peanut"), limit=1)
        )

        # CA21: Direct MCP search_restaurants, get_menu, add_to_cart exclude conversational dairy allergy
        tok, p, h = new_user()
        chat(h, "I am allergic to dairy")
        sr = mcp_call(tok, "search_restaurants", {"veg": True}).structuredContent["restaurants"]
        for m in sr:
            assert "dairy" not in RAW_DISHES[m["best"]["id"]]["allergens"]
        menu_m = mcp_call(tok, "get_menu", {"restaurant_id": mixed_rid}).structuredContent["items"]
        assert menu_m and all("dairy" not in RAW_DISHES[x["id"]]["allergens"] for x in menu_m)
        dairy_dish = find_dishes(rid=mixed_rid, has="dairy", limit=1)[0]["id"]
        res_d = mcp_call(tok, "add_to_cart", {"dish_id": dairy_dish, "quantity": 1})
        assert res_d.isError and "ALLERGEN_CONFLICT" in res_d.content[0].text
        assert not mcp_call(tok, "view_cart").structuredContent["items"]
        passed.append("CA21_direct_mcp_search_menu_add_exclude_dairy")

        # CA22: Direct MCP replacement with dairy-conflicting dish fails atomically & keeps cart unchanged
        tok, p, h = new_user()
        safe_d = find_dishes(rid=mixed_rid, lacking=("dairy",), limit=1)[0]["id"]
        dairy_d = find_dishes(rid=mixed_rid, has="dairy", limit=1)[0]["id"]
        assert not mcp_call(tok, "add_to_cart", {"dish_id": safe_d, "quantity": 1}).isError
        chat(h, "I am allergic to dairy")
        rep_bad = mcp_call(tok, "update_cart_item", {"dish_id": safe_d, "quantity": 1, "replacement_id": dairy_d})
        assert rep_bad.isError and "ALLERGEN_CONFLICT" in rep_bad.content[0].text
        cart_now = mcp_call(tok, "view_cart").structuredContent["items"]
        assert len(cart_now) == 1 and cart_now[0]["id"] == safe_d and cart_now[0]["quantity"] == 1
        passed.append("CA22_direct_mcp_replacement_dairy_conflict_atomic")

        # CA23: Direct MCP quantity increase on existing conflicting item fails atomically
        tok, p, h = new_user()
        peanut_d = find_dishes(rid=mixed_rid, has="peanut", limit=1)[0]["id"]
        assert not mcp_call(tok, "add_to_cart", {"dish_id": peanut_d, "quantity": 1}).isError
        chat(h, "I am allergic to peanuts")
        inc = mcp_call(tok, "update_cart_item", {"dish_id": peanut_d, "quantity": 2})
        assert inc.isError and "ALLERGEN_CONFLICT" in inc.content[0].text
        cart_now = mcp_call(tok, "view_cart").structuredContent["items"]
        assert len(cart_now) == 1 and cart_now[0]["id"] == peanut_d and cart_now[0]["quantity"] == 1
        passed.append("CA23_direct_mcp_qty_increase_on_conflict_blocked")

        # CA24: Safe removal (quantity=0) allowed after newly declared allergy AND unsupported allergen
        tok, p, h = new_user()
        peanut_d = find_dishes(rid=mixed_rid, has="peanut", limit=1)[0]["id"]
        assert not mcp_call(tok, "add_to_cart", {"dish_id": peanut_d, "quantity": 1}).isError
        chat(h, "I am allergic to peanuts")
        chat(h, "Without sesame")
        rem = mcp_call(tok, "update_cart_item", {"dish_id": peanut_d, "quantity": 0})
        assert not rem.isError and not rem.structuredContent["items"]
        passed.append("CA24_safe_removal_allowed_under_restrictions")

        # CA25: Safe direct MCP replacement after newly declared allergy allows checkout
        tok, p, h = new_user()
        peanut_d = find_dishes(rid=mixed_rid, has="peanut", limit=1)[0]["id"]
        safe_d = find_dishes(rid=mixed_rid, lacking=("peanut",), limit=1)[0]["id"]
        assert not mcp_call(tok, "add_to_cart", {"dish_id": peanut_d, "quantity": 1}).isError
        chat(h, "I am allergic to peanuts")
        rep_ok = mcp_call(tok, "update_cart_item", {"dish_id": peanut_d, "quantity": 1, "replacement_id": safe_d})
        assert not rep_ok.isError and rep_ok.structuredContent["items"][0]["id"] == safe_d
        raw_assert_safe(rep_ok.structuredContent, p, banned_extra=("peanut",))
        q = mcp_call(tok, "preview_order")
        assert not q.isError
        o = mcp_call(tok, "place_order", {"confirmation_id": q.structuredContent["confirmation_id"]})
        assert not o.isError and o.structuredContent["status"] == "PLACED"
        passed.append("CA25_safe_direct_mcp_replacement_then_checkout")

        # CA26: Multi-item cart conflict resolution (removing one conflicting item succeeds while another remains)
        tok, p, h = new_user(budget=1500)
        peanut_pair = find_dishes(rid=mixed_rid, has="peanut", limit=2)
        d1, d2 = peanut_pair[0]["id"], peanut_pair[1]["id"]
        safe_d = find_dishes(rid=mixed_rid, lacking=("peanut",), limit=1)[0]["id"]
        assert not mcp_call(tok, "add_to_cart", {"dish_id": d1, "quantity": 1}).isError
        assert not mcp_call(tok, "add_to_cart", {"dish_id": d2, "quantity": 1}).isError
        chat(h, "I am allergic to peanuts")
        assert mcp_call(tok, "preview_order").isError
        rem1 = mcp_call(tok, "update_cart_item", {"dish_id": d1, "quantity": 0})
        assert not rem1.isError and [x["id"] for x in rem1.structuredContent["items"]] == [d2]
        assert mcp_call(tok, "preview_order").isError
        rep2 = mcp_call(tok, "update_cart_item", {"dish_id": d2, "quantity": 1, "replacement_id": safe_d})
        assert not rep2.isError
        assert not mcp_call(tok, "preview_order").isError
        passed.append("CA26_multi_item_cart_conflict_resolution")

        # CA27: Group menu, set_group_item, and import enforce host & guest conversational restrictions privately
        ht, hp, hh = new_user(budget=2000)
        gt, gp, gh = new_user(budget=2000)
        gid = c.post("/api/group", headers=hh, json={"action": "create", "restaurant_id": mixed_rid}).raise_for_status().json()["id"]
        c.post("/api/group", headers=gh, json={"action": "join", "group_id": gid}).raise_for_status()
        peanut_d = find_dishes(rid=mixed_rid, has="peanut", limit=1)[0]["id"]
        dairy_only = find_dishes(rid=mixed_rid, has="dairy", lacking=("peanut",), limit=1)[0]["id"]
        # Guest adds peanut dish before host declares peanut allergy
        assert c.post("/api/group", headers=gh, json={"action": "set", "group_id": gid, "dish_id": peanut_d, "quantity": 1}).status_code == 200
        chat(hh, "I am allergic to peanuts")
        chat(gh, "I am allergic to dairy")
        gv = c.post("/api/group", headers=gh, json={"action": "view", "group_id": gid}).raise_for_status().json()
        assert all("peanut" not in RAW_DISHES[x["id"]]["allergens"] and "dairy" not in RAW_DISHES[x["id"]]["allergens"] for x in gv["menu"])
        # Guest cannot add dairy-conflicting dish or another peanut dish
        r_g_peanut = c.post("/api/group", headers=gh, json={"action": "set", "group_id": gid, "dish_id": peanut_d, "quantity": 2})
        assert r_g_peanut.status_code == 400 and "ALLERGEN_CONFLICT" in r_g_peanut.text
        r_g_dairy = c.post("/api/group", headers=gh, json={"action": "set", "group_id": gid, "dish_id": dairy_only, "quantity": 1})
        assert r_g_dairy.status_code == 400 and "ALLERGEN_CONFLICT" in r_g_dairy.text
        # Host cannot import group containing guest's pre-existing peanut item
        r_imp = c.post("/api/group", headers=hh, json={"action": "import", "group_id": gid})
        assert r_imp.status_code == 400 and "HOST_RESTRICTION_CHANGED" in r_imp.text
        assert not mcp_call(ht, "view_cart").structuredContent["items"]
        # Guest removing own conflicting item still succeeds!
        assert c.post("/api/group", headers=gh, json={"action": "set", "group_id": gid, "dish_id": peanut_d, "quantity": 0}).status_code == 200
        # Host unsupported allergen hides menu and blocks guest additions without leaking private term "sesame"
        chat(hh, "Without sesame")
        gv2 = c.post("/api/group", headers=gh, json={"action": "view", "group_id": gid}).raise_for_status().json()
        assert gv2["menu"] == []
        safe_d = find_dishes(rid=mixed_rid, lacking=("peanut", "dairy"), limit=1)[0]["id"]
        r_un = c.post("/api/group", headers=gh, json={"action": "set", "group_id": gid, "dish_id": safe_d, "quantity": 1})
        assert r_un.status_code == 400 and "HOST_RESTRICTION_UNRESOLVED" in r_un.text and "sesame" not in r_un.text.lower()
        passed.append("CA27_group_conversational_restrictions_and_privacy")

        # CA29: Cross-user isolation of conversational restrictions on direct MCP tools
        ta, pa, ha = new_user()
        tb, pb, hb = new_user()
        chat(ha, "I am allergic to peanuts")
        assert mcp_call(ta, "add_to_cart", {"dish_id": "D0010", "quantity": 1}).isError
        assert not mcp_call(tb, "add_to_cart", {"dish_id": "D0010", "quantity": 1}).isError
        assert mcp_call(tb, "view_cart").structuredContent["items"][0]["id"] == "D0010"
        passed.append("CA29_cross_user_isolation_direct_mcp")

        # CA30: Temporary reset re-enables additions, while permanent profile allergy still blocks direct MCP
        tok, p, h = new_user(allergens=["peanut"])
        chat(h, "I am allergic to dairy")
        dairy_only = find_dishes(rid=mixed_rid, has="dairy", lacking=("peanut",), limit=1)[0]["id"]
        assert mcp_call(tok, "add_to_cart", {"dish_id": dairy_only, "quantity": 1}).isError
        assert mcp_call(tok, "add_to_cart", {"dish_id": "D0010", "quantity": 1}).isError
        chat(h, "clear restrictions")
        # Temporary dairy restriction cleared -> allowed; permanent profile peanut allergy -> still blocked!
        assert not mcp_call(tok, "add_to_cart", {"dish_id": dairy_only, "quantity": 1}).isError
        res_p = mcp_call(tok, "add_to_cart", {"dish_id": "D0010", "quantity": 1})
        assert res_p.isError and "ALLERGEN_CONFLICT" in res_p.content[0].text
        passed.append("CA30_temp_reset_vs_permanent_profile_allergy")

    return passed


def run_restart_persistence_scenario():
    """CA18: Real server restart wipes in-memory state; durable chat_restrictions still block checkout."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        db_file = str(Path(folder) / "restart.db")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        env = os.environ.copy()
        for k in ("MODEL_KEY", "GROQ_API_KEY", "PUBLIC_DEMO", "MCP_BASE_URL"):
            env.pop(k, None)
        env.update(TWIGGY_DB=db_file, BASE_URL=base, MCP_BASE_URL=base)

        def start():
            p = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "main:app", "--port", str(port)],
                cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            with httpx.Client(base_url=base, trust_env=False, timeout=10) as c:
                for _ in range(150):
                    try:
                        if c.get("/healthz").status_code == 200:
                            return p
                    except httpx.HTTPError:
                        pass
                    time.sleep(0.1)
            p.kill()
            raise RuntimeError("Restart test server failed to start")

        def stop(p):
            p.terminate()
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()

        srv = start()
        try:
            with httpx.Client(base_url=base, trust_env=False, timeout=30) as c:
                tok = c.post("/api/eval/token", json={"city": "Bengaluru", "diet": "veg", "allergens": [], "budget": 500}).json()["token"]
                h = {"Authorization": f"Bearer {tok}"}
                c.post("/api/chat", headers=h, json={"text": "Order veg under 300"})
                c.post("/api/chat", headers=h, json={"text": "I am allergic to peanuts"})
        finally:
            stop(srv)

        # Restart fresh process — in-memory genie.states is completely empty!
        srv2 = start()
        try:
            with httpx.Client(base_url=base, trust_env=False, timeout=30) as c:
                h = {"Authorization": f"Bearer {tok}"}
                for cmd in ("preview", "yes", "haan"):
                    ev = [json.loads(x) for x in c.post("/api/chat", headers=h, json={"text": cmd}).text.splitlines() if x.strip()][-1]
                    assert not ev.get("order"), f"Restart bypassed restriction on {cmd}: {ev}"
                async def _probe():
                    async with connect(base, tok) as s:
                        a = await s.call_tool("add_to_cart", {"dish_id": "D0010", "quantity": 1})
                        p = await s.call_tool("preview_order", {})
                        return a, p
                add_res, prev_res = asyncio.run(_probe())
                assert add_res.isError and "ALLERGEN_CONFLICT" in add_res.content[0].text, "MCP add_to_cart bypassed durable restriction after restart!"
                assert prev_res.isError, "MCP preview_order bypassed durable restriction after restart!"
        finally:
            stop(srv2)
    return ["CA18_CA28_durable_restriction_survives_server_restart_add_and_preview"]


async def run_mocked_llm_scenarios():
    from genie import extract_allergens, parse
    from planner import Search

    passed = []
    # CA19: Mocked LLM dropping natural allergy declarations
    for phrase, expected in [
        ("I am allergic to peanuts", ["peanut"]),
        ("I have allergies to milk and tree nuts", ["dairy", "tree_nut"]),
        ("Mujhe moongfali se allergy hai", ["peanut"]),
    ]:
        ex, un = extract_allergens(phrase)
        for item in expected:
            assert item in ex, f"{phrase} -> {ex}, {un}"
    meta = {}
    with patch("genie.propose", new=AsyncMock(return_value=Search(query="dosa", exclude=[]))):
        plan = await parse("Order dosa, I have a dairy allergy", meta)
        assert "dairy" in plan.exclude
    passed.append("CA19_mock_llm_cannot_drop_natural_allergy_declarations")

    # CA20: Mocked LLM cannot bypass unsupported allergen extraction
    meta = {}
    with patch("genie.propose", new=AsyncMock(return_value=Search(query="dosa", exclude=[]))):
        await parse("Order dosa, I am allergic to sesame", meta)
        assert "sesame" in meta.get("unsupported_allergens", [])
    passed.append("CA20_mock_llm_preserves_unsupported_allergen")
    return passed


def main():
    base_url = os.getenv("BASE_URL", "http://127.0.0.1:8765")
    results = []
    results.extend(run_http_scenarios(base_url))
    results.extend(run_restart_persistence_scenario())
    results.extend(asyncio.run(run_mocked_llm_scenarios()))
    for r in results:
        print(f"PASS {r}")
    print(f"Conversational allergy suite passed: {len(results)}/{len(results)} scenarios")


if __name__ == "__main__":
    main()
