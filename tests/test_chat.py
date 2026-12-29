"""Run against a local server with MODEL_KEY unset. Uses fresh eval users."""

import json
import os

import httpx

client = httpx.Client(
    base_url=os.getenv("BASE_URL", "http://127.0.0.1:8765"), trust_env=False, timeout=30
)
profile = {"diet": "veg", "city": "Bengaluru", "allergens": ["peanut"], "budget": 500}


def user(**changes):
    token = (
        client.post("/api/eval/token", json=profile | changes)
        .raise_for_status()
        .json()["token"]
    )
    return {"Authorization": "Bearer " + token}


def turn(h, t):
    events = [
        json.loads(x)
        for x in client.post("/api/chat", headers=h, json={"text": t})
        .raise_for_status()
        .text.splitlines()
    ]
    r = events[-1]
    print(t, "→", r["message"])
    assert not r.get("error")
    if t not in ("yes", "approve budget", "confirm again"):
        assert not any(x.get("tool") == "place_order" for x in events)
    return r


a = user()
q = turn(
    a,
    "Order something spicy under 300 that arrives within 30 minutes, no peanuts, I am vegetarian.",
)
cart = q["cart"]
assert cart["total"] == 272 and cart["eta"] <= 30
edit = turn(a, "make it two")
assert edit["clarify"] and edit["cart"]["total"] == 272 and "544" in edit["message"]
assert not turn(a, "yes").get("order")
turn(a, "preview")
assert turn(a, "yes")["order"]["status"] == "PLACED"
assert not turn(user(), "my usual")["cart"]["items"]
assert turn(a, "my usual")["cart"]["total"] == 272
turn(a, "clear")
turn(a, "cancel order")
assert not turn(a, "my usual")["cart"]["items"]
assert turn(a, "order 0 paneer")["clarify"]
assert turn(a, "bhai teekha veg 300 ke andar moongfali nahi")["cart"]["total"] < 300
turn(a, "clear")
assert "Dosa" in turn(a, "order dosa")["cart"]["items"][0]["name"]
assert turn(a, "do kar do")["cart"]["items"][0]["quantity"] == 2
b = user(city="Hyderabad", budget=400)
assert turn(b, "order 10 paneer biryanis")["action"] == "approve budget"
assert turn(b, "approve budget")["action"] == "confirm again"
assert turn(b, "confirm again")["order"]["status"] == "PLACED"
turn(a, "clear")
assert turn(a, "order dosa from Dosa Junction 7")["unavailable"]
assert (
    turn(a, "order from Dosa Junction 7")["cart"]["items"][0]["restaurant_id"] == "R007"
)
print("Chat checks passed")
c = user()
choices = turn(c, "suggest veg under ₹300")
assert choices["choices"] == 3 and not choices["cart"]["items"]
assert not turn(c, "yes").get("order")
assert turn(c, "option 2")["action"] == "yes"
turn(c, "no")
assert not turn(c, "yes").get("order")
print("Suggestion and explicit selection checks passed")
