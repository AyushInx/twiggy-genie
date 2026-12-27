"""Phase 7F conversational allergy safety regression suite (20 scenarios).

Verifies actual raw dataset metadata, persisted MCP cart/order state, durable
restart survival (simulated by clearing in-memory genie state and direct MCP
calls), and mocked LLM boundaries. Never relies solely on response text.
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

from client import connect

ROOT = Path(__file__).resolve().parent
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
        assert ru.get("unavailable") and not mcp_call(tok, "view_cart").structuredContent["items"]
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

        # CA16: Unsupported allergen blocks "suggest now", "my usual", and group checkout
        tok, p, h = new_user()
        chat(h, "Without sesame")
        assert chat(h, "suggest now")[0].get("unavailable")
        assert chat(h, "my usual")[0].get("unavailable")
        gid = c.post("/api/group", headers=h, json={"action": "create", "restaurant_id": "R001"}).raise_for_status().json()["id"]
        c.post("/api/group", headers=h, json={"action": "set", "group_id": gid, "dish_id": "D0001", "quantity": 1}).raise_for_status()
        c.post("/api/group", headers=h, json={"action": "import", "group_id": gid}).raise_for_status()
        assert mcp_call(tok, "preview_order").isError
        assert_no_order_placed(h, tok)
        passed.append("CA16_unsupported_allergen_blocks_suggestions_usual_group")

        # CA17: Clear cart then recreate preview cannot bypass unresolved restriction
        tok, p, h = new_user()
        chat(h, "Order veg under 300")
        chat(h, "I cannot eat peanuts")
        chat(h, "clear cart")
        # Direct MCP sneaking peanut dish into cart is still blocked at preview_order
        peanut_dish = next(
            d["id"] for d in RAW_DISHES.values()
            if RAW_RESTAURANTS[d["restaurant_id"]]["city"] == "Bengaluru"
            and RAW_RESTAURANTS[d["restaurant_id"]]["is_open"]
            and d["veg_type"] == "veg"
            and "peanut" in d["allergens"]
        )
        mcp_call(tok, "add_to_cart", {"dish_id": peanut_dish, "quantity": 1})
        assert mcp_call(tok, "preview_order").isError
        assert_no_order_placed(h, tok)
        passed.append("CA17_clear_cart_and_direct_mcp_cannot_bypass_checkout")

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
                        return await s.call_tool("preview_order", {})
                assert asyncio.run(_probe()).isError, "MCP preview_order bypassed durable restriction after restart!"
        finally:
            stop(srv2)
    return ["CA18_durable_restriction_survives_server_restart"]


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
