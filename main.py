import asyncio
import hashlib
import hmac
from contextvars import ContextVar

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import StrictInt
from security import DemoLimits
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from commerce import (
    ROOT,
    Allergen,
    BaseModel,
    Cart,
    Field,
    Item,
    Match,
    Menu,
    Order,
    Preview,
    Profile,
    Results,
    Store,
    clear_chat_restrictions,
    conflict,
    contextmanager,
    dishes,
    item,
    json,
    menus,
    os,
    require,
    read_db,
    restaurants,
    secrets,
    sqlite3,
    time,
    transaction,
)
from genie import Chat, reply, reset_state
import groups
from context_meals import NowResults, suggestions

uid = ContextVar("uid")
hosts = ["localhost:*", "127.0.0.1:*"] + os.getenv("PUBLIC_HOST", "localhost").split(
    ","
)
server = FastMCP(
    "Twiggy Genie",
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts,
        allowed_origins=["https://" + h for h in hosts]
        + ["http://localhost:*", "http://127.0.0.1:*"],
    ),
)
transport = server.streamable_http_app()
app = FastAPI(lifespan=lambda app: server.session_manager.run())
app.add_middleware(DemoLimits)

@app.get("/healthz")
def health():
    with read_db() as db:db.execute("SELECT 1").fetchone()
    return {"status":"ok","catalogue":{"restaurants":len(restaurants),"dishes":len(dishes)}}

def authenticated_user(token):
    if token[:7].lower()!="bearer " or not 10<=len(token)<=256:return None
    with read_db() as db:
        row=db.execute("SELECT uid FROM sessions WHERE token=? AND expires>?",(digest(token[7:]),time.time())).fetchone()
        return row[0] if row else None



def digest(t):
    return hashlib.sha256(t.encode()).hexdigest()


@app.middleware("http")
async def auth(request: Request, call_next):
    if request.url.path.startswith(("/mcp", "/api/")) and request.url.path not in (
        "/api/eval/token",
        "/api/signup",
        "/api/login",
    ):
        user=await run_in_threadpool(authenticated_user,request.headers.get("authorization",""))
        if user is None:return JSONResponse({"detail":"Unauthorized"},401)
        uid.set(user)
    return await call_next(request)


@app.get("/")
def index():
    return FileResponse(ROOT / "index.html")


def issue(db, user):
    token = secrets.token_urlsafe(32)
    db.execute("DELETE FROM sessions WHERE expires<=?",(time.time(),))
    db.execute(
        "INSERT INTO sessions VALUES(?,?,?)", (digest(token), user, time.time() + 86400)
    )
    return {"token": token}


@app.post("/api/eval/token")
def evaluate(profile: Profile):
    with transaction() as db:
        return issue(
            db,
            db.execute(
                "INSERT INTO users(profile) VALUES(?)", (profile.model_dump_json(),)
            ).lastrowid,
        )


class Credentials(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=254)
    password: str = Field(min_length=8, max_length=128)


def password(value, salt):
    return (
        salt
        + ":"
        + hashlib.scrypt(
            value.encode(), salt=salt.encode(), n=2**15, r=8, p=1, maxmem=67108864
        ).hex()
    )


@app.post("/api/signup")
def signup(credentials: Credentials, profile: Profile):
    hashed = password(credentials.password, secrets.token_hex(16))
    with transaction() as db:
        try:
            user = db.execute(
                "INSERT INTO users(email,password,profile) VALUES(?,?,?)",
                (credentials.email.lower(), hashed, profile.model_dump_json()),
            ).lastrowid
        except sqlite3.IntegrityError:
            raise HTTPException(409, "Account exists")
        return issue(db, user)


@app.post("/api/login")
def login(credentials: Credentials):
    with read_db() as db:
        row=db.execute("SELECT * FROM users WHERE email=?",(credentials.email.lower(),)).fetchone()
    # Hash outside the write lock, and spend similar work for unknown accounts.
    hashed=row["password"] if row else "0"*32+":dummy"
    match=hmac.compare_digest(hashed,password(credentials.password,hashed.split(":")[0]))
    if not row or not match:raise HTTPException(401,"Invalid credentials")
    with transaction() as db:return issue(db,row["id"])


@app.get("/api/profile")
def profile() -> Profile:
    with transaction() as db:
        return Profile(**Store(db, uid.get()).p)


@app.put("/api/profile")
def change(profile: Profile):
    with transaction() as db:
        db.execute("UPDATE groups SET status='ABANDONED' WHERE id IN (SELECT gid FROM group_imports WHERE host=?)",(uid.get(),))
        db.execute("DELETE FROM group_imports WHERE host=?",(uid.get(),))
        db.execute(
            "UPDATE users SET profile=?,cart='{}',preview=NULL WHERE id=?",
            (profile.model_dump_json(), uid.get()),
        )
        clear_chat_restrictions(db, uid.get())
    reset_state(uid.get())
    return profile


@contextmanager
def store():
    with transaction() as db:
        yield Store(db, uid.get())


@server.tool()
def search_restaurants(
    query: str = "",
    cuisine: str = "",
    veg: bool = False,
    max_price: int | None = None,
    min_rating: float = 0,
    max_eta: int | None = None,
    min_spice: int = 0,
    max_spice: int = 5,
    exclude: list[Allergen] | None = None,
    jain: bool = False,
    restaurant_id: str = "",
    restaurant_name: str = "",
    dish_only: bool = False,
) -> Results:
    """Open local restaurants ranked by cheapest matching safe dish. Price per unit, ETA in minutes, rating for restaurant. Use dish_only to prevent a venue name matching a dish request. restaurant_name matches the exact venue."""
    require(0<=min_rating<=5 and 0<=min_spice<=max_spice<=5,"INVALID_FILTERS")
    require(max_price is None or max_price>=0,"INVALID_PRICE")
    require(max_eta is None or max_eta>=0,"INVALID_ETA")
    found = []
    with store() as s:
        if s.cr["unsupported"]:
            return Results(restaurants=[])
        for r in restaurants.values():
            if (
                not s.available(r)
                or (
                    restaurant_name
                    and r["name"].casefold() != restaurant_name.strip().casefold()
                )
                or r["rating"] < min_rating
                or cuisine.lower() not in r["cuisine"].lower()
                or restaurant_id
                and restaurant_id != r["id"]
            ):
                continue
            options = []
            for d in menus[r["id"]]:
                if (
                    s.dish_conflict(d)
                    or (veg and d["veg_type"] != "veg")
                    or (jain and not d["jain_friendly"])
                    or set(exclude or []) & set(d["allergens"])
                ):
                    continue
                if (
                    not min_spice <= d["spice_level"] <= max_spice
                    or max_price is not None
                    and d["price"] > max_price
                ):
                    continue
                if query.lower() not in d["name"].lower() and (
                    dish_only or query.lower() not in r["name"].lower()
                ):
                    continue
                x = item(d, s.p)
                if max_eta is None or x.eta <= max_eta:
                    options.append(x)
            if options:
                found.append(
                    Match(
                        **r,
                        best=min(options, key=lambda x: (x.price, x.eta, -x.rating)),
                    )
                )
    return Results(
        restaurants=sorted(found, key=lambda m: (m.best.price, m.best.eta, -m.rating))
    )


@server.tool()
def get_menu(restaurant_id: str) -> Menu:
    """Return eligible dishes for an open restaurant in your city."""
    with store() as s:
        require(
            restaurant_id in restaurants and s.available(restaurants[restaurant_id]),
            "RESTAURANT_UNAVAILABLE",
        )
        if s.cr["unsupported"]:
            return Menu(restaurant_id=restaurant_id, items=[])
        return Menu(
            restaurant_id=restaurant_id,
            items=[item(d, s.p) for d in menus[restaurant_id] if not s.dish_conflict(d)],
        )


@server.tool()
def add_to_cart(dish_id: str, quantity: StrictInt = 1) -> Cart:
    """Add 1-99 portions of one eligible dish."""
    with store() as s:
        require(
            dish_id in dishes and 0 < quantity <= 99 - s.cart.get(dish_id, 0),
            "INVALID_ITEM_OR_QUANTITY",
        )
        s.require_no_unsupported()
        d = dishes[dish_id]
        reason = s.dish_conflict(d)
        require(not reason, reason)
        require(s.available(restaurants[d["restaurant_id"]]), "RESTAURANT_UNAVAILABLE")
        s.cart[dish_id] = s.cart.get(dish_id, 0) + quantity
        return s.save()


@server.tool()
def update_cart_item(dish_id: str, quantity: StrictInt, replacement_id: str = "") -> Cart:
    """Set quantity, remove with zero, or replace atomically."""
    with store() as s:
        require(dish_id in s.cart and 0 <= quantity <= 99, "INVALID_UPDATE")
        del s.cart[dish_id]
        key = replacement_id or dish_id
        require(
            key in dishes and quantity + s.cart.get(key, 0) <= 99, "INVALID_REPLACEMENT"
        )
        if quantity:
            s.require_no_unsupported()
            d = dishes[key]
            reason = s.dish_conflict(d)
            require(not reason, reason)
            require(s.available(restaurants[d["restaurant_id"]]), "RESTAURANT_UNAVAILABLE")
            s.cart[key] = quantity + s.cart.get(key, 0)
        return s.save()


@server.tool()
def view_cart() -> Cart:
    """Current authenticated cart."""
    with store() as s:
        return s.summary()


@server.tool()
def preview_order() -> Preview:
    """Issue a five minute quote. Show it and wait for explicit approval."""
    with store() as s:
        return s.quote()


@server.tool()
def place_order(
    confirmation_id: str,
    approve_budget: bool = False,
    second_confirmation: bool = False,
) -> Order:
    """Only after explicit yes. Obtain separate permission for budget excess. If challenged, ask again before retrying with second_confirmation."""
    with store() as s:
        result = s.place(confirmation_id, approve_budget, second_confirmation)
    require(result, "SECOND_CONFIRMATION_REQUIRED")
    return result


@server.tool()
def track_order(order_id: str) -> Order:
    """Read your simulated order status."""
    with store() as s:
        return s.track(order_id)


@server.tool()
def cancel_order(order_id: str) -> Order:
    """Cancel before preparation begins."""
    with store() as s:
        return s.track(order_id, True)


class Usual(BaseModel):
    restaurant: str = ""
    items: list[Item] = Field(default_factory=list)
    times_ordered: int = 0


@server.tool()
def get_usual(restaurant: str = "", latest: bool = False) -> Usual:
    """Suggest the most frequent eligible single-dish order for this account. Never changes the cart."""
    counts = {}
    options = {}
    with store() as s:
        if s.cr["unsupported"]:
            return Usual()
        history = s.db.execute(
            "SELECT summary FROM orders WHERE uid=? AND cancelled=0 ORDER BY created DESC",
            (s.uid,),
        )
        for row in history:
            line = json.loads(row["summary"])["items"]
            if len(line) != 1:
                continue
            d = dishes.get(line[0]["id"])
            if not d or s.dish_conflict(d):
                continue
            r = restaurants[d["restaurant_id"]]
            if (
                not s.available(r)
                or restaurant.casefold().strip() not in r["name"].casefold()
            ):
                continue
            key = d["id"]
            counts[key] = counts.get(key, 0) + 1
            options.setdefault(
                key,
                Usual(
                    restaurant=r["name"],
                    items=[item(d, s.p, line[0]["quantity"]).model_dump()],
                ),
            )
            if latest:
                break
    if not counts:
        return Usual()
    key = max(counts, key=counts.get)
    options[key].times_ordered = counts[key]
    return options[key]


@server.tool()
def recommend_now(max_price:int|None=None)->NowResults:
    """Recommend eligible meals for the current time in India; never modifies cart."""
    with store() as s:return suggestions(s,max_price=max_price)

@server.tool()
def group_venues()->list[groups.Venue]:
    """Available restaurants for a shared basket in your city."""
    with store() as s:return groups.venues(s)

@server.tool()
def create_group(restaurant_id:str)->groups.GroupView:
    """Create a 30-minute shared basket invitation."""
    with store() as s:return groups.create(s,restaurant_id)

@server.tool()
def join_group(group_id:str)->groups.GroupView:
    """Join an invited group in the same city."""
    with store() as s:return groups.view(s,group_id,join=True)

@server.tool()
def view_group(group_id:str)->groups.GroupView:
    """View your group basket and eligible menu."""
    with store() as s:return groups.view(s,group_id)

@server.tool()
def set_group_item(group_id:str,dish_id:str,quantity:StrictInt)->groups.GroupView:
    """Set your own group item quantity. Zero removes it."""
    with store() as s:return groups.change_item(s,group_id,dish_id,quantity)

@server.tool()
def import_group_cart(group_id:str)->Cart:
    """Host only. Transfer group items to empty personal cart, then require standard preview and consent."""
    with store() as s:return groups.transfer(s,group_id)

@server.tool()
def clear_cart()->Cart:
    """Clear authenticated cart and abandon any imported group basket."""
    with store() as s:
        s.cart={}
        return s.save()

class GroupAction(BaseModel):
    action:str=Field(max_length=30)
    group_id:str=Field("",max_length=80)
    restaurant_id:str=Field("",max_length=20)
    dish_id:str=Field("",max_length=20)
    quantity:int=Field(0,ge=0,le=99)

@app.post("/api/group")
async def group_action(body:GroupAction,request:Request):
    from client import connect
    actions={"venues":("group_venues",{}),"create":("create_group",{"restaurant_id":body.restaurant_id}),"join":("join_group",{"group_id":body.group_id}),"view":("view_group",{"group_id":body.group_id}),"set":("set_group_item",{"group_id":body.group_id,"dish_id":body.dish_id,"quantity":body.quantity}),"import":("import_group_cart",{"group_id":body.group_id})}
    if body.action not in actions:raise HTTPException(400,"Unknown action")
    name,args=actions[body.action]
    async with connect(local_url(request),request.headers["authorization"][7:]) as session:
        result=await session.call_tool(name,args)
    if result.isError:raise HTTPException(400,result.content[0].text)
    return result.structuredContent

@server.tool()
def discard_preview()->Cart:
    """Invalidate the pending quote without changing the user's cart."""
    with store() as s:
        s.db.execute("UPDATE users SET preview=NULL WHERE id=?",(s.uid,))
        return s.summary()

app.router.routes.extend(transport.routes)


def local_url(request):
    return os.getenv("MCP_BASE_URL", f"http://127.0.0.1:{request.scope['server'][1]}")


@app.post("/api/chat")
async def chat(request: Request, body: Chat):
    queue = asyncio.Queue()

    async def worker():
        try:
            meta = {"mode": "local", "cost_usd": 0}
            result = await reply(
                uid.get(),
                local_url(request),
                request.headers["authorization"][7:],
                body.text,
                profile(),
                queue.put,
                meta,
            )
            result["planner"] = meta
            await queue.put(result)
        except Exception:
            import logging

            logging.getLogger(__name__).exception("Chat failed")
            await queue.put(
                {
                    "error": True,
                    "message": "Connection failed. Check your cart before retrying.",
                }
            )
        finally:
            await queue.put(None)

    async def stream():
        task = asyncio.create_task(worker())
        try:
            while (event := await queue.get()) is not None:
                yield json.dumps(event) + "\n"
        finally:
            task.cancel()

    return StreamingResponse(stream(), media_type="application/x-ndjson")


@app.get("/api/events/{oid}")
async def events(oid: str, request: Request):
    from client import connect

    async def stream():
        async with connect(
            local_url(request), request.headers["authorization"][7:]
        ) as session:
            previous = None
            while True:
                r = await session.call_tool("track_order", {"order_id": oid})
                if r.isError:
                    break
                status = r.structuredContent["status"]
                if status != previous:
                    yield "data: " + status + "\n\n"
                if status in ("DELIVERED", "CANCELLED"):
                    break
                previous = status
                await asyncio.sleep(2)

    return StreamingResponse(stream(), media_type="text/event-stream")
