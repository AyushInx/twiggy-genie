"""No credentials needed. Simulate provider responses and verify the boundary."""

import asyncio
import json
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx

from planner import propose


async def run():
    for name, params, expected in [
        ("plan_search", {"query": "idli", "max_eta": 25}, "model"),
        ("place_order", {}, "fallback"),
        ("plan_search", {"quantity": 0}, "fallback"),
        ("plan_search", {"approve_budget": True}, "fallback"),
    ]:
        mock = httpx.Response(
            200,
            request=httpx.Request("POST", "https://mock.invalid"),
            json={
                "usage": {"prompt_tokens": 100, "completion_tokens": 20},
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {
                                    "function": {
                                        "name": name,
                                        "arguments": json.dumps(params),
                                    }
                                }
                            ]
                        }
                    }
                ],
            },
        )
        meta = {}
        with (
            patch.dict(
                os.environ,
                MODEL_KEY="testing",
                MODEL_URL="https://mock.invalid",
                MODEL_NAME="local",
                INPUT_USD_PER_M="1",
                OUTPUT_USD_PER_M="2",
            ),
            patch.object(httpx.AsyncClient, "post", new=AsyncMock(return_value=mock)),
        ):
            result = await propose("food", meta)
            assert meta["mode"] == expected and meta["cost_usd"] == 140 / 1e6
            assert result.query == ("idli" if expected == "model" else "")
    print("Planner boundary and usage checks passed (mock provider)")


asyncio.run(run())


async def faults():
    from run_live import check

    for status, reason in [
        (401, "http_401"),
        (429, "http_429"),
        (500, "http_500"),
        (200, "invalid_response"),
    ]:
        meta = {}
        with (
            patch.dict(
                os.environ,
                MODEL_KEY="testing",
                MODEL_NAME="local",
                MODEL_URL="https://mock.invalid",
            ),
            patch.object(
                httpx.AsyncClient,
                "post",
                new=AsyncMock(
                    return_value=httpx.Response(status, text="private provider failure")
                ),
            ),
        ):
            await propose("food", meta)
            assert meta["reason"] == reason and meta["cost_usd"] is None
            assert "private" not in str(meta) and "testing" not in str(meta)
            try:
                await check()
            except SystemExit:
                pass
            else:
                raise AssertionError("Launcher accepted failed provider response")
    print("Provider failure and launcher checks passed")


asyncio.run(faults())


async def venue_suffix():
    from genie import parse
    from planner import Search
    with patch("genie.propose",new=AsyncMock(return_value=Search(restaurant_name="Dosa Junction 7",quantity=7))):
        plan=await parse("order from dosa junction 7",{})
        assert plan.quantity==1 and plan.restaurant_name=="dosa junction 7"
    with patch("genie.propose",new=AsyncMock(return_value=Search(restaurant_name="Dosa Junction 7",quantity=7))):
        plan=await parse("order 2 desserts from dosa junction 7",{})
        assert plan.quantity==2
    print("Venue suffix regression passed")
asyncio.run(venue_suffix())
