"""Shared cart integration via authenticated HTTP routes and MCP."""
import os, json, sys, httpx
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from context_meals import meal_at
url=os.getenv("BASE_URL","http://127.0.0.1:8765")
c=httpx.Client(base_url=url,trust_env=False,timeout=30)
def user(**kw):
    data={"diet":"veg","allergens":[],"city":"Bengaluru","budget":2500}|kw
    return {"Authorization":"Bearer "+c.post("/api/eval/token",json=data).raise_for_status().json()["token"]}
def group(h,a,error=None,**kw):
    r=c.post("/api/group",headers=h,json={"action":a,**kw})
    if error:
        assert r.status_code==400 and error in r.text,r.text
        return
    r.raise_for_status()
    return r.json()
def turn(h,t):
    return json.loads(c.post("/api/chat",headers=h,json={"text":t}).raise_for_status().text.splitlines()[-1])
host,guest,stranger=user(allergens=["peanut"]),user(allergens=["dairy"]),user()
key=group(host,"create",restaurant_id="R001")["id"]
group(guest,"view",error="GROUP_NOT_FOUND",group_id=key)
group(user(city="Delhi"),"join",error="GROUP_CITY_MISMATCH",group_id=key)
joined=group(guest,"join",group_id=key)
assert not joined["host"] and len(joined["members"])==2
assert all("dairy" not in x["allergens"] and "peanut" not in x["allergens"] for x in joined["menu"])
group(guest,"set",error="ALLERGEN_CONFLICT",group_id=key,dish_id="D0010",quantity=1)
group(guest,"set",error="DIET_CONFLICT",group_id=key,dish_id="D0002",quantity=1)
group(guest,"set",error="WRONG_RESTAURANT",group_id=key,dish_id="D0087",quantity=1)
group(guest,"set",group_id=key,dish_id="D0001",quantity=2)
group(host,"set",group_id=key,dish_id="D0001",quantity=1)
assert group(host,"view",group_id=key)["total"]==1029
group(guest,"import",error="HOST_ONLY",group_id=key)
assert not turn(guest,"preview")["cart"]["items"]
assert not turn(stranger,"preview")["cart"]["items"]
assert group(host,"import",group_id=key)["total"]==1029
group(host,"import",error="GROUP_CLOSED",group_id=key)
group(guest,"set",error="GROUP_CLOSED",group_id=key,dish_id="D0001",quantity=1)
assert not turn(host,"yes").get("order")
assert turn(host,"preview")["action"]=="yes"
assert turn(host,"yes")["order"]["cart"]["total"]==1029
assert group(guest,"view",group_id=key)["status"]=="PLACED"
print("Group host checkout and member isolation passed")
# Create a second group and change guest profile after import.
key2=group(host,"create",restaurant_id="R001")["id"]
group(guest,"join",group_id=key2)
group(guest,"set",group_id=key2,dish_id="D0001",quantity=1)
group(host,"import",group_id=key2)
assert turn(host,"preview")["action"]=="yes"
c.put("/api/profile",headers=guest,json={"diet":"jain","city":"Bengaluru","allergens":[]}).raise_for_status()
r=turn(host,"yes")
assert r.get("error") and "PARTICIPANT_RESTRICTION_CHANGED" in r["message"]
assert turn(host,"clear")["cart"]["items"]==[]
assert group(guest,"view",group_id=key2)["status"]=="ABANDONED"
# Time suggestions stay in budget, use the right meal period and require preview.
assert [meal_at(n)[0] for n in (7,13,17,21,2)]==["breakfast","lunch","evening snack","dinner","late-night meal"]
u=user(budget=300,allergens=["peanut"])
r=turn(u,"suggest now")
assert r["choices"] and not r["cart"]["items"]
r=turn(u,"option 1")
assert r["cart"]["total"]<=300 and r["action"]=="yes"
assert all("peanut" not in d["allergens"] for d in r["cart"]["items"])
print("Participant revalidation and contextual meal checks passed")
