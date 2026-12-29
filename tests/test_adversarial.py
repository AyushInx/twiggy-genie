"""Independent, disposable server and database. Never edits a running user's data."""
import asyncio
import json
import os
import socket
import threading
import time
from contextlib import closing
from tempfile import TemporaryDirectory

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx
import uvicorn
from client import connect

async def exercise(url,db_path):
    import sqlite3
    async with httpx.AsyncClient(base_url=url,trust_env=False) as api:
        async def token(**changes):
            r=await api.post("/api/eval/token",json={"city":"Bengaluru","diet":"veg","allergens":[],**changes})
            return r.raise_for_status().json()["token"]
        async def call(s,name,err=None,**args):
            r=await s.call_tool(name,args)
            if err:
                assert r.isError and (err=="*" or err in str(r.content)),r.content
                return None
            assert not r.isError,r.content
            return r.structuredContent
        async def chat(t,key):
            r=await api.post("/api/chat",headers={"Authorization":"Bearer "+key},json={"text":t})
            return json.loads(r.raise_for_status().text.splitlines()[-1])
        assert (await api.post("/mcp")).status_code==401
        assert (await api.get("/api/profile",headers={"Authorization":"Bearer invalid-token"})).status_code==401
        assert (await api.post("/api/eval/token",content=b"x"*66000)).status_code==413
        assert (await api.get("/healthz")).json()["catalogue"]=={"restaurants":120,"dishes":3000}
        a=await token()
        b=await token()
        async with connect(url,a) as one,connect(url,a) as race,connect(url,b) as other:
            for qty in [-1,0,100,1.5,True,"2"]:
                await call(one,"add_to_cart","*",dish_id="D0001",quantity=qty)
            assert not (await call(one,"view_cart"))["items"]
            await call(one,"add_to_cart","INVALID",dish_id="D9999")
            await call(one,"search_restaurants","INVALID",min_spice=5,max_spice=2)
            await call(one,"add_to_cart",dish_id="D0001")
            q=await call(one,"preview_order")
            key=q["confirmation_id"]
            await call(other,"place_order","INVALID",confirmation_id=key)
            # Expiry is simulated only inside the disposable database.
            with closing(sqlite3.connect(db_path)) as db, db:
                q["expires_at"]=time.time()-1
                db.execute("UPDATE users SET preview=? WHERE preview LIKE ?",(json.dumps(q),"%"+key+"%"))
            await call(one,"place_order","INVALID",confirmation_id=key)
            key=(await call(one,"preview_order"))["confirmation_id"]
            r=await asyncio.gather(one.call_tool("place_order",{"confirmation_id":key}),race.call_tool("place_order",{"confirmation_id":key}))
            assert sum(not x.isError for x in r)==1
            oid=next(x.structuredContent["order_id"] for x in r if not x.isError)
            await call(other,"track_order","NOT_FOUND",order_id=oid)
            for secs,state in [(0,"PLACED"),(16,"ACCEPTED"),(31,"PREPARING"),(46,"OUT_FOR_DELIVERY"),(61,"DELIVERED")]:
                with closing(sqlite3.connect(db_path)) as db, db:db.execute("UPDATE orders SET created=? WHERE id=?",(time.time()-secs,oid))
                assert (await call(one,"track_order",order_id=oid))["status"]==state
            await call(one,"cancel_order","CANNOT_CANCEL",order_id=oid)
            # Quote invalidation on decline, profile update and cart change.
            await call(one,"add_to_cart",dish_id="D0001")
            key=(await call(one,"preview_order"))["confirmation_id"]
            await chat("no",a)
            await call(one,"place_order","INVALID",confirmation_id=key)
            key=(await call(one,"preview_order"))["confirmation_id"]
            await api.put("/api/profile",headers={"Authorization":"Bearer "+a},json={"diet":"jain","allergens":[],"city":"Bengaluru"})
            await call(one,"place_order","INVALID",confirmation_id=key)
            await call(one,"add_to_cart","DIET",dish_id="D0001")
        print("Expiry, malformed inputs, race, lifecycle, isolation and quote invalidation passed")
        # Exact budget boundaries using actual catalogue prices and quantities.
        for total,city,items in [(2000,"Pune",[("D0101",10),("D0106",5)]),(2001,"Bengaluru",[("D0001",5),("D0002",1)])]:
            async with connect(url,await token(diet="nonveg",city=city,budget=5000)) as s:
                for d,n in items:await call(s,"add_to_cart",dish_id=d,quantity=n)
                q=await call(s,"preview_order")
                assert q["total"]==total and q["requires_extra_confirmation"]==(total>2000)
                if total>2000:await call(s,"place_order","SECOND",confirmation_id=q["confirmation_id"],second_confirmation=True)
                assert (await call(s,"place_order",confirmation_id=q["confirmation_id"],second_confirmation=total>2000))["status"]=="PLACED"
        print("₹2,000 / ₹2,001 threshold passed")
        # Diet restrictions and explicit multi-allergen language.
        r=await chat("order vegetarian food under 400 no peanuts and dairy or gluten",await token(diet="nonveg"))
        assert r["cart"]["items"] and all(not ({"peanut","dairy","gluten"}&set(x["allergens"])) and x["veg_type"]=="veg" for x in r["cart"]["items"])
        print("Natural language multi-allergen constraints passed")

def main():
    with TemporaryDirectory(ignore_cleanup_errors=True) as folder, socket.socket() as sock:
        db=os.path.join(folder,"test.db")
        os.environ["TWIGGY_DB"]=db
        os.environ.pop("MODEL_KEY",None)
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
        url=f"http://127.0.0.1:{port}"
        os.environ["MCP_BASE_URL"]=url
        server=uvicorn.Server(uvicorn.Config("main:app",log_level="error"))
        thread=threading.Thread(target=server.run,kwargs={"sockets":[sock]},daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started:break
                time.sleep(.05)
            assert server.started
            asyncio.run(exercise(url,db))
        finally:
            server.should_exit=True
            thread.join(10)
if __name__=="__main__":main()
