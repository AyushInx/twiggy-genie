"""Lightweight single-process request protection for public demo deployments."""
import os
import time
from collections import defaultdict,deque
from starlette.responses import JSONResponse

class DemoLimits:
    def __init__(self,app):
        self.app=app
        self.enabled=os.getenv("PUBLIC_DEMO","0")=="1"
        self.buckets=defaultdict(deque)
        self.last_cleanup=0

    async def __call__(self,scope,receive,send):
        if scope["type"]!="http":
            return await self.app(scope,receive,send)
        path=scope["path"]
        # Limits also apply locally to prevent oversized bodies. Only bounded
        # POST/PUT JSON endpoints are buffered; streaming responses stay intact.
        if scope["method"] in ("POST","PUT") and (path.startswith("/api/") or path=="/mcp"):
            chunks=[]
            length=0
            while True:
                message=await receive()
                if message["type"]=="http.disconnect":return
                data=message.get("body",b"")
                length+=len(data)
                if length>65536:
                    await JSONResponse({"detail":"Request body too large"},413)(scope,receive,send)
                    return
                chunks.append(data)
                if not message.get("more_body"):break
            body=b"".join(chunks)
            original_receive=receive
            sent=False
            async def buffered():
                nonlocal sent
                if not sent:
                    sent=True
                    return {"type":"http.request","body":body,"more_body":False}
                return await original_receive()
            receive=buffered
        if self.enabled:
            now=time.monotonic()
            if now-self.last_cleanup>60:
                self.buckets={k:v for k,v in self.buckets.items() if v and v[-1]>now-60}
                self.buckets=defaultdict(deque,self.buckets)
                self.last_cleanup=now
            ip=(scope.get("client") or ("unknown",0))[0]
            cap=None
            if path in ("/api/eval/token","/api/signup"):cap=120
            elif path=="/api/login":cap=30
            elif path=="/api/chat":cap=120
            if cap:
                key=(ip,path)
                history=self.buckets[key]
                while history and history[0]<=now-60:history.popleft()
                if len(history)>=cap:
                    await JSONResponse({"detail":"Rate limit. Retry in a minute."},429,headers={"Retry-After":"60"})(scope,receive,send)
                    return
                history.append(now)
        return await self.app(scope,receive,send)
