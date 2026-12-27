import json
import math
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

ROOT = Path(__file__).parent
DB = os.getenv("TWIGGY_DB", str(ROOT / "twiggy.db"))
centers = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.076, 72.8777),
    "Delhi": (28.6139, 77.209),
    "Hyderabad": (17.385, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}


def load(name):
    return json.loads((ROOT / "data" / (name + ".json")).read_text(encoding="utf8"))


restaurants = {x["id"]: x for x in load("restaurants")}
dishes = {x["id"]: x for x in load("dishes")}
menus = {r: [] for r in restaurants}
for d in dishes.values():
    menus[d["restaurant_id"]].append(d)
assert len(restaurants) == 120 and all(len(v) == 25 for v in menus.values())
Allergen = Literal["peanut", "tree_nut", "egg", "dairy", "soy", "shellfish", "gluten"]
Diet = Literal["veg", "jain", "eggetarian", "nonveg"]


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    diet: Diet
    city: str = Field(max_length=40)
    allergens: list[Allergen] = Field(default_factory=list,max_length=20)
    budget: int | None = Field(None, gt=0,le=1000000)
    address: str = Field("", max_length=300)
    lat: float | None = Field(None, ge=-90, le=90)
    lng: float | None = Field(None, ge=-180, le=180)

    @model_validator(mode="after")
    def check(self):
        self.city = self.city.strip().title()
        self.allergens=list(dict.fromkeys(self.allergens))
        if self.city not in centers or (self.lat is None) != (self.lng is None):
            raise ValueError(
                "Choose a supported city and supply both coordinates or neither"
            )
        return self


@contextmanager
def transaction():
    db = sqlite3.connect(DB, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            yield db
    finally:
        db.close()


@contextmanager
def read_db():
    db=sqlite3.connect(DB,timeout=10)
    db.row_factory=sqlite3.Row
    try:yield db
    finally:db.close()

with read_db() as db:
    db.execute("PRAGMA journal_mode=WAL")
with transaction() as db:
    db.executescript("""
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,email TEXT UNIQUE,password TEXT,profile TEXT NOT NULL,cart TEXT DEFAULT '{}',preview TEXT);
    CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY,uid INTEGER,expires REAL);
    CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY,uid INTEGER,created REAL,summary TEXT,cancelled INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS groups(id TEXT PRIMARY KEY,host INTEGER NOT NULL,rid TEXT NOT NULL,expires REAL NOT NULL,status TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS group_members(gid TEXT NOT NULL,uid INTEGER NOT NULL,number INTEGER NOT NULL,PRIMARY KEY(gid,uid),UNIQUE(gid,number));
    CREATE TABLE IF NOT EXISTS group_items(gid TEXT NOT NULL,uid INTEGER NOT NULL,dish_id TEXT NOT NULL,quantity INTEGER NOT NULL,PRIMARY KEY(gid,uid,dish_id));
    CREATE TABLE IF NOT EXISTS group_imports(host INTEGER PRIMARY KEY,gid TEXT NOT NULL UNIQUE,snapshot TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS chat_restrictions(uid INTEGER PRIMARY KEY,data TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires);
    CREATE INDEX IF NOT EXISTS orders_user_created ON orders(uid,created);
    CREATE INDEX IF NOT EXISTS groups_host ON groups(host);


    """)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def _empty_chat_restrictions():
    return {"exclude": [], "unsupported": [], "veg": False, "jain": False}


def load_chat_restrictions(db, uid):
    row = db.execute("SELECT data FROM chat_restrictions WHERE uid=?", (uid,)).fetchone()
    if not row:
        return _empty_chat_restrictions()
    raw = json.loads(row[0] or "{}")
    return {
        "exclude": list(dict.fromkeys(raw.get("exclude", []))),
        "unsupported": list(dict.fromkeys(raw.get("unsupported", []))),
        "veg": bool(raw.get("veg", False)),
        "jain": bool(raw.get("jain", False)),
    }


def save_chat_restrictions(db, uid, data):
    clean = {
        "exclude": list(dict.fromkeys(data.get("exclude", []))),
        "unsupported": list(dict.fromkeys(data.get("unsupported", []))),
        "veg": bool(data.get("veg", False)),
        "jain": bool(data.get("jain", False)),
    }
    if any((clean["exclude"], clean["unsupported"], clean["veg"], clean["jain"])):
        db.execute(
            "INSERT OR REPLACE INTO chat_restrictions(uid,data) VALUES(?,?)",
            (uid, json.dumps(clean)),
        )
    else:
        db.execute("DELETE FROM chat_restrictions WHERE uid=?", (uid,))
    return clean


def clear_chat_restrictions(db, uid):
    db.execute("DELETE FROM chat_restrictions WHERE uid=?", (uid,))


def conflict(d, p):
    if set(d["allergens"]) & set(p["allergens"]):
        return "ALLERGEN_CONFLICT"
    if p["diet"] == "jain" and not d["jain_friendly"]:
        return "DIET_CONFLICT"
    if p["diet"] in ("veg", "jain") and d["veg_type"] != "veg":
        return "DIET_CONFLICT"
    if p["diet"] == "eggetarian" and d["veg_type"] == "nonveg":
        return "DIET_CONFLICT"


def effective_conflict(d, p, cr=None):
    """Check permanent profile restrictions plus durable conversational restrictions."""
    reason = conflict(d, p)
    if reason:
        return reason
    if cr:
        if set(d["allergens"]) & set(cr.get("exclude", ())):
            return "ALLERGEN_CONFLICT"
        if cr.get("jain") and (not d["jain_friendly"] or d["veg_type"] != "veg"):
            return "DIET_CONFLICT"
        if cr.get("veg") and d["veg_type"] != "veg":
            return "DIET_CONFLICT"
    return None


def travel(r, p):
    lat, lng = centers[p["city"]] if p["lat"] is None else (p["lat"], p["lng"])
    a, b, c, d = map(math.radians, [lat, lng, r["lat"], r["lng"]])
    h = (
        math.sin((a - c) / 2) ** 2
        + math.cos(a) * math.cos(c) * math.sin((b - d) / 2) ** 2
    )
    return math.ceil(2 * 6371 * math.asin(math.sqrt(min(1, h))) * 60 / 25)


class Item(BaseModel):
    id: str
    restaurant_id: str
    name: str
    veg_type: str
    jain_friendly: bool
    allergens: list[str]
    price: int
    spice_level: int
    rating: float
    prep_minutes: int
    eta: int
    quantity: int = 1


class Match(BaseModel):
    id: str
    name: str
    cuisine: str
    rating: float
    city: str
    is_open: bool
    best: Item


class Results(BaseModel):
    restaurants: list[Match]


class Menu(BaseModel):
    restaurant_id: str
    items: list[Item]


class Cart(BaseModel):
    items: list[Item]
    total: int
    eta: int
    address: str
    exceeds_budget: bool
    requires_extra_confirmation: bool


class Preview(Cart):
    confirmation_id: str
    expires_at: float


class Order(BaseModel):
    order_id: str
    status: str
    cart: Cart


def item(d, p, n=1):
    return Item(
        **d,
        quantity=n,
        eta=d["prep_minutes"] + travel(restaurants[d["restaurant_id"]], p),
    )


class Store:
    def __init__(self, db, uid):
        self.db, self.uid = db, uid
        u = db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        self.p = json.loads(u["profile"])
        self.cart = json.loads(u["cart"])
        self.preview = json.loads(u["preview"] or "null")
        self.cr = load_chat_restrictions(db, uid)

    def dish_conflict(self, d):
        return effective_conflict(d, self.p, self.cr)

    def require_no_unsupported(self):
        require(
            not self.cr["unsupported"],
            "UNSUPPORTED_ALLERGEN_UNRESOLVED:" + ",".join(self.cr["unsupported"]),
        )

    def available(self, r):
        return r["city"] == self.p["city"] and r["is_open"]

    def summary(self):
        items = []
        for key, n in self.cart.items():
            d = dishes[key]
            reason = conflict(d, self.p)
            require(not reason, reason)
            require(
                self.available(restaurants[d["restaurant_id"]]),
                "RESTAURANT_UNAVAILABLE",
            )
            items.append(item(d, self.p, n))
        require(len({x.restaurant_id for x in items}) <= 1, "ONE_RESTAURANT_PER_CART")
        total = sum(x.price * x.quantity for x in items)
        return Cart(
            items=items,
            total=total,
            eta=max((x.eta for x in items), default=0),
            address=self.p["address"] or self.p["city"],
            exceeds_budget=total > (self.p["budget"] or math.inf),
            requires_extra_confirmation=total > 2000,
        )

    def save(self):
        linked=self.db.execute("SELECT * FROM group_imports WHERE host=?",(self.uid,)).fetchone()
        if linked and json.loads(linked["snapshot"])!=self.cart:
            require(not self.cart,"GROUP_CART_LOCKED_CLEAR_FIRST")
            self.db.execute("UPDATE groups SET status='ABANDONED' WHERE id=?", (linked["gid"],))
            self.db.execute("DELETE FROM group_imports WHERE host=?",(self.uid,))
        result = self.summary()
        self.db.execute(
            "UPDATE users SET cart=?,preview=NULL WHERE id=?",
            (json.dumps(self.cart), self.uid),
        )
        return result

    def _check_chat_restrictions(self):
        self.require_no_unsupported()
        for key in self.cart:
            reason = self.dish_conflict(dishes[key])
            require(not reason, reason)

    def quote(self):
        require(self.cart, "EMPTY_CART")
        self._check_chat_restrictions()
        from groups import checkout_check
        checkout_check(self)
        q = Preview(
            **self.summary().model_dump(),
            confirmation_id=secrets.token_urlsafe(24),
            expires_at=time.time() + 300,
        )
        self.db.execute(
            "UPDATE users SET preview=? WHERE id=?", (q.model_dump_json(), self.uid)
        )
        return q

    def place(self, key, budget, extra):
        q = self.preview
        require(
            q and q["confirmation_id"] == key and q["expires_at"] > time.time(),
            "INVALID_OR_EXPIRED_CONFIRMATION",
        )
        self._check_chat_restrictions()
        from groups import checkout_check
        checkout_check(self)
        cart = self.summary()
        require(all(q[k] == v for k, v in cart.model_dump().items()), "CART_CHANGED")
        require(not cart.exceeds_budget or budget, "BUDGET_APPROVAL_REQUIRED")
        if cart.requires_extra_confirmation:
            if not q.get("asked"):
                q["asked"] = True
                self.db.execute(
                    "UPDATE users SET preview=? WHERE id=?", (json.dumps(q), self.uid)
                )
                return None
            require(extra, "SECOND_CONFIRMATION_REQUIRED")
        oid = secrets.token_hex(10)
        self.db.execute(
            "INSERT INTO orders(id,uid,created,summary) VALUES(?,?,?,?)",
            (oid, self.uid, time.time(), cart.model_dump_json()),
        )
        self.db.execute("UPDATE groups SET status='PLACED' WHERE id IN (SELECT gid FROM group_imports WHERE host=?)",(self.uid,))
        self.db.execute("DELETE FROM group_imports WHERE host=?",(self.uid,))
        self.cart = {}
        self.save()
        return Order(order_id=oid, status="PLACED", cart=cart)

    def track(self, oid, cancel=False):
        row = self.db.execute(
            "SELECT * FROM orders WHERE id=? AND uid=?", (oid, self.uid)
        ).fetchone()
        require(row, "ORDER_NOT_FOUND")
        stage = min(4, max(0, int((time.time() - row["created"]) // 15)))
        if cancel:
            require(stage < 2 and not row["cancelled"], "CANNOT_CANCEL")
            self.db.execute(
                "UPDATE orders SET cancelled=1 WHERE id=? AND uid=?", (oid, self.uid)
            )
        status = (
            "CANCELLED"
            if cancel or row["cancelled"]
            else ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"][
                stage
            ]
        )
        return Order(
            order_id=oid, status=status, cart=Cart.model_validate_json(row["summary"])
        )
