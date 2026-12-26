"""Run from any MCP-capable test machine against the hosted URL."""
import os
import asyncio
import httpx
from client import connect

async def main():
    url=os.environ.get("BASE_URL","http://127.0.0.1:8765").rstrip("/")
    async with httpx.AsyncClient(base_url=url,trust_env=False,timeout=30) as api:
        assert (await api.get("/healthz")).status_code==200
        assert (await api.post("/mcp")).status_code==401
        token=(await api.post("/api/eval/token",json={"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500})).raise_for_status().json()["token"]
        async with connect(url,token) as m:
            names={tool.name for tool in (await m.list_tools()).tools}
            assert {"search_restaurants","get_menu","add_to_cart","view_cart","preview_order","place_order","track_order","cancel_order"} <= names
            async def call(name,args={},error=None):
                result=await m.call_tool(name,args)
                assert result.isError==bool(error) and (not error or error in str(result.content)),name
                return result.structuredContent
            await call("add_to_cart",{"dish_id":"D0010"},"ALLERGEN")
            await call("get_menu",{"restaurant_id":"R001"})
            await call("add_to_cart",{"dish_id":"D0001"})
            quote=await call("preview_order")
            await call("place_order",{"confirmation_id":"invalid"},"INVALID")
            placed=await call("place_order",{"confirmation_id":quote["confirmation_id"]})
            await call("track_order",{"order_id":placed["order_id"]})
            await call("cancel_order",{"order_id":placed["order_id"]})
            print("Remote health, authenticated tools, guardrails and simulated checkout passed")
asyncio.run(main())
