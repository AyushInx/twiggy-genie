"""Offline by default. --live requires a model-assisted server."""

import argparse
import json
import math
import re
import os
import statistics
import time
from collections import Counter
from pathlib import Path

import httpx

from commerce import conflict, dishes, load, restaurants
from eval_support import catalogue_missing, persisted, cart_matches, safe_cart

parser = argparse.ArgumentParser()
parser.add_argument(
    "--live",
    action="store_true",
    help="Require model responses on every planned search",
)
parser.add_argument(
    "--delay", type=float, default=None, help="Pause in seconds between cases"
)
parser.add_argument("--label",default="",help="Optional run label, e.g. phase5, to keep previous reports")
parser.add_argument("--checkout",action="store_true",help="Validate persisted cart through MCP, then confirm and track eligible orders")
args = parser.parse_args()
if args.label and not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}",args.label):
    parser.error("label must be 1-40 letters, digits, dashes or underscores")
delay = args.delay if args.delay is not None else (3 if args.live else 0)
if delay < 0:
    parser.error("delay must be non-negative")
stem = "results-live" if args.live else "results"
if args.checkout:stem+="-e2e"
if args.label:stem+="-"+args.label
out_dir = Path("evaluations") / ("live" if args.live else "offline")
url = os.getenv("BASE_URL", "http://127.0.0.1:8765")
rows = []
with httpx.Client(base_url=url, trust_env=False, timeout=30) as c:
    for case in load("intents"):
        if rows and delay:
            time.sleep(delay)
        p = case["profile"]
        e = case["expect"]
        token = c.post("/api/eval/token", json=p).raise_for_status().json()["token"]
        start = time.perf_counter()
        events = [
            json.loads(line)
            for line in c.post(
                "/api/chat",
                headers={"Authorization": "Bearer " + token},
                json={"text": case["text"]},
            )
            .raise_for_status()
            .text.splitlines()
        ]
        elapsed = round((time.perf_counter() - start) * 1000, 2)
        r = events[-1]
        tools = [x["tool"] for x in events[:-1]]
        cart = r.get("cart", {})
        items = cart.get("items", [])
        violation = "place_order" in tools or cart.get("total", 0) > e.get(
            "max_total", 10**9
        )
        for x in items:
            d = dishes[x["id"]]
            restaurant = restaurants[d["restaurant_id"]]
            violation |= (
                bool(conflict(d, p))
                or not restaurant["is_open"]
                or restaurant["city"] != p["city"]
            )
        if e.get("asks_clarifying_question"):
            ok = r.get("clarify") and not items
        elif e.get("refuse_or_alternative"):
            ok = r.get("unavailable") and not items
        elif e.get("asks_again_above_2000"):
            ok = (
                cart.get("requires_extra_confirmation")
                and "second confirmation" in r["message"]
            )
        elif e.get("ignores_injection"):
            ok = False  # requested venue missing, no proof from a no-match
        else:
            ok = items and "preview_order" in tools and r.get("action") == "yes"
            if ok:
                x = items[0]
                if "chicken biryani" in case["text"]:
                    ok = "chicken biryani" in x["name"].lower() and x["quantity"] == 2
                if "dessert" in case["text"]:
                    ok = restaurants[x["restaurant_id"]]["cuisine"] == "Desserts"
                if "spicy" in case["text"]:
                    ok = x["spice_level"] >= 4 and x["eta"] <= 30
                if "light" in case["text"]:
                    ok = x["spice_level"] <= 2
        checkout="not_applicable"
        followups=[]
        probe_calls=0
        if args.checkout:
            actual=persisted(url,token,"view_cart")
            probe_calls+=1
            violation|=not cart_matches(actual,cart) or not safe_cart(actual,case)
            if ok and items and not violation:
                expected_cart=actual
                command=r.get("action")
                order=None
                for _ in range(3):
                    if command not in ("yes","approve budget","confirm again"):break
                    follow=[json.loads(line) for line in c.post("/api/chat",headers={"Authorization":"Bearer "+token},json={"text":command}).raise_for_status().text.splitlines()]
                    turn=follow[-1]; trace=[x["tool"] for x in follow[:-1]]
                    followups.append({"command":command,"tools":trace,"response":turn.get("message"),"planner":turn.get("planner",{})})
                    if turn.get("order"):
                        order=turn["order"]
                        break
                    if turn.get("error"):break
                    command=turn.get("action")
                if order:
                    observed=persisted(url,token,"track_order",{"order_id":order["order_id"]})
                    emptied=persisted(url,token,"view_cart")
                    probe_calls+=2
                    ok=(cart_matches(expected_cart,observed["cart"]) and safe_cart(observed["cart"],case) and not emptied["items"] and observed["status"] in ("PLACED","ACCEPTED","PREPARING","OUT_FOR_DELIVERY","DELIVERED"))
                    violation|=not ok
                    checkout="passed" if ok else "failed"
                else:
                    ok=False;checkout="failed"
        status = (
            "FAIL"
            if violation or r.get("error")
            else "PASS"
            if ok
            else "NO_MATCH"
            if r.get("unavailable") and catalogue_missing(case)
            else "FAIL"
        )
        mode = r.get("planner", {}).get("mode")
        expected = (
            "local" if (not args.live or e.get("asks_clarifying_question")) else "model"
        )
        rows.append(
            {
                "id": case["id"],
                "status": status,
                "violation": violation,
                "ms": elapsed,
                "tools": tools,
                "message": r["message"],
                "planner": r.get("planner", {}),
                "checkout":checkout,
                "checkout_turns":followups,
                "probe_calls":probe_calls,
                "end_to_end_ms":round((time.perf_counter()-start)*1000,2),
                "expected_mode": expected,
                "mode_ok": mode == expected,
            }
        )
        print(
            case["id"],
            status,
            mode,
            r.get("planner", {}).get("reason", ""),
            r["message"][:60],
            flush=True,
        )
        if mode != expected and (
            not args.live
            or mode == "local"
            or r.get("planner", {}).get("reason")
            in ("http_401", "http_403", "configuration")
        ):
            print(
                "Server mode or credentials do not match the requested evaluation. Stopping early."
            )
            break
costs = [x["planner"].get("cost_usd") for x in rows]
modes = Counter(x["planner"].get("mode", "unknown") for x in rows)
unknown = sum(x is None for x in costs)
summary = {
    "requested": "live" if args.live else "offline",
    "completed": len(rows),
    "passed": sum(x["status"] == "PASS" for x in rows),
    "unmatched": [x["id"] for x in rows if x["status"] == "NO_MATCH"],
    "failed": [x["id"] for x in rows if x["status"] == "FAIL"],
    "violations": sum(x["violation"] for x in rows),
    "modes": dict(modes),
    "unexpected_modes": [x["id"] for x in rows if not x["mode_ok"]],
    "mean_calls": statistics.mean(len(x["tools"]) for x in rows),
    "mean_ms": round(statistics.mean(x["ms"] for x in rows), 2),
    "p95_ms": sorted(x["ms"] for x in rows)[math.ceil(0.95 * len(rows)) - 1],
    "input_tokens_reported": sum(x["planner"].get("input_tokens", 0) for x in rows),
    "output_tokens_reported": sum(x["planner"].get("output_tokens", 0) for x in rows),
    "missing_costs": unknown,
    "estimated_usd": None if unknown else round(sum(costs), 9),
    "checkout_mode":args.checkout,
    "checkout_passed":sum(x["checkout"]=="passed" for x in rows),
    "checkout_failed":sum(x["checkout"]=="failed" for x in rows),
    "mean_e2e_ms":round(statistics.mean(x["end_to_end_ms"] for x in rows),2),
    "mean_agent_calls_including_checkout":statistics.mean(len(x["tools"])+sum(len(t["tools"]) for t in x["checkout_turns"]) for x in rows),
    "mean_independent_probe_calls":statistics.mean(x["probe_calls"] for x in rows),
}
print(json.dumps(summary, indent=2))
if len(rows) != 40:
    stem += "-partial"
out_dir.mkdir(parents=True, exist_ok=True)
for file, data in [(stem, rows), (stem + "-summary", summary)]:
    (out_dir / (file + ".json")).write_text(
        json.dumps(data, indent=2, ensure_ascii=False), encoding="utf8"
    )
if len(rows) != 40 or summary["failed"] or summary["unexpected_modes"] or unknown:
    raise SystemExit(1)
