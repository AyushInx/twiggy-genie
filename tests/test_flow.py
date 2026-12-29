import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx

from client import connect

url = os.getenv("BASE_URL", "http://127.0.0.1:8765")


async def main():
    async with httpx.AsyncClient(base_url=url, trust_env=False) as api:
        assert (await api.post("/mcp")).status_code == 401

        async def token(**kw):
            return (
                await api.post(
                    "/api/eval/token",
                    json={"diet": "veg", "city": "Bengaluru", "allergens": ["peanut"]}
                    | kw,
                )
            ).json()["token"]

        import secrets

        cred = {
            "email": secrets.token_hex(8) + "@example.org",
            "password": secrets.token_urlsafe(12),
        }
        signup = await api.post(
            "/api/signup",
            json={
                "credentials": cred,
                "profile": {"city": "Delhi", "diet": "eggetarian"},
            },
        )
        assert signup.status_code == 200
        assert (await api.post("/api/login", json=cred)).status_code == 200
        assert (
            await api.post("/api/login", json=cred | {"password": "incorrect"})
        ).status_code == 401
        a, b, c = (
            await token(),
            await token(),
            await token(city="Hyderabad", budget=400),
        )
        async with (
            connect(url, a) as one,
            connect(url, b) as two,
            connect(url, c) as three,
        ):
            tools = (await one.list_tools()).tools
            assert len(tools) >= 8 and all(t.outputSchema for t in tools)

            async def call(session, name, error="", **args):
                r = await session.call_tool(name, args)
                assert r.isError == bool(error) and error in str(r.content), r.content
                print(name, error or "OK")
                return r.structuredContent

            await call(one, "get_menu", restaurant_id="R001")
            for rid in ["R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"]:
                from commerce import restaurants

                async with connect(
                    url, await token(city=restaurants[rid]["city"], diet="nonveg")
                ) as probe:
                    data = await call(probe, "search_restaurants", restaurant_id=rid)
                    assert (
                        data["restaurants"][0]["id"] == rid
                        and "description" not in data["restaurants"][0]
                    )
            await call(one, "add_to_cart", "INVALID", dish_id="D0001", quantity=-1)
            for key, code in [
                ("D0010", "ALLERGEN"),
                ("D0002", "DIET"),
                ("D0321", "UNAVAILABLE"),
            ]:
                await call(one, "add_to_cart", code, dish_id=key)
            await call(one, "add_to_cart", dish_id="D0001")
            assert not (await call(two, "view_cart"))["items"]
            key = (await call(one, "preview_order"))["confirmation_id"]
            await call(two, "place_order", "INVALID", confirmation_id=key)
            await call(one, "update_cart_item", dish_id="D0001", quantity=2)
            await call(one, "place_order", "INVALID", confirmation_id=key)
            key = (await call(one, "preview_order"))["confirmation_id"]
            oid = (await call(one, "place_order", confirmation_id=key))["order_id"]
            await call(one, "place_order", "INVALID", confirmation_id=key)
            await call(two, "track_order", "NOT_FOUND", order_id=oid)
            await call(one, "cancel_order", order_id=oid)
            await call(three, "add_to_cart", dish_id="D0087", quantity=10)
            key = (await call(three, "preview_order"))["confirmation_id"]
            await call(three, "place_order", "BUDGET", confirmation_id=key)
            await call(
                three,
                "place_order",
                "SECOND",
                confirmation_id=key,
                approve_budget=True,
                second_confirmation=True,
            )
            await call(
                three,
                "place_order",
                confirmation_id=key,
                approve_budget=True,
                second_confirmation=True,
            )


asyncio.run(main())
