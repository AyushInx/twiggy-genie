"""Integration test with fake provider responses and real HTTP chat/MCP traffic.
No live keys, network model requests or score files are used.
"""

import json
import os
import socket
import sys
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx
import uvicorn

original = httpx.AsyncClient.post
calls = []


async def reply(self, url, *args, **kwargs):
    if url != "https://mock.invalid/chat":
        return await original(self, url, *args, **kwargs)
    payload = kwargs["json"]
    assert payload["tool_choice"] == "required"
    assert [f["function"]["name"] for f in payload["tools"]] == ["plan_search"]
    text = payload["messages"][-1]["content"]
    calls.append(text)
    if "error" in text:
        return httpx.Response(429)
    tool = {
        "name": "plan_search",
        "arguments": json.dumps(
            {"query": "dosa", "quantity": 2, "max_eta": 40, "max_price": 600}
        ),
    }
    return httpx.Response(
        200,
        json={
            "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            "choices": [{"message": {"tool_calls": [{"function": tool}]}}],
        },
    )


def main():
    with (
        TemporaryDirectory() as folder,
        patch.dict(
            os.environ,
            TWIGGY_DB=os.path.join(folder, "test.db"),
            MODEL_KEY="fake",
            MODEL_NAME="mock",
            MODEL_URL="https://mock.invalid/chat",
            INPUT_USD_PER_M="1",
            OUTPUT_USD_PER_M="2",
        ),
        patch.object(httpx.AsyncClient, "post", new=reply),
    ):
        import asyncio

        from run_live import check

        asyncio.run(check())
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            os.environ["MCP_BASE_URL"] = f"http://127.0.0.1:{port}"
            server = uvicorn.Server(uvicorn.Config("main:app", log_level="error"))
            thread = threading.Thread(
                target=server.run, kwargs={"sockets": [sock]}, daemon=True
            )
            thread.start()
            try:
                for _ in range(150):
                    if server.started:
                        break
                    time.sleep(0.05)
                assert server.started
                with httpx.Client(
                    base_url=os.environ["MCP_BASE_URL"], trust_env=False
                ) as client:
                    key = client.post(
                        "/api/eval/token", json={"diet": "veg", "city": "Bengaluru"}
                    ).json()["token"]
                    client.headers["Authorization"] = "Bearer " + key

                    def chat(text):
                        return [
                            json.loads(line)
                            for line in client.post("/api/chat", json={"text": text})
                            .raise_for_status()
                            .text.splitlines()
                        ]

                    events = chat("a couple of those crispy south indian crepes")
                    result = events[-1]
                    assert [x["tool"] for x in events[:-1]] == [
                        "view_cart",
                        "search_restaurants",
                        "add_to_cart",
                        "preview_order",
                    ]
                    assert (
                        result["planner"]["mode"] == "model"
                        and result["planner"]["cost_usd"] == 0.00014
                    )
                    dish = result["cart"]["items"][0]
                    assert "Dosa" in dish["name"] and dish["quantity"] == 2
                    assert chat("yes")[-1]["order"]["status"] == "PLACED"
                    assert len(calls) == 2
                    last = chat("error dosa")[-1]
                    assert (
                        last["planner"]["mode"] == "fallback"
                        and last["planner"]["reason"] == "http_429"
                    )
                    print(
                        "Simulated planning through HTTP chat, MCP preview, local consent and fallback passed"
                    )
            finally:
                server.should_exit = True
                thread.join(10)


if __name__ == "__main__":
    main()
