"""Shared restaurant basket. Membership grants access only to group data."""
from collections import Counter
from typing import Literal
from commerce import (
    BaseModel, Item, Store, conflict, dishes, item, json, menus, require,
    restaurants, secrets, time,
)

class Venue(BaseModel):
    id:str
    name:str
    cuisine:str
    rating:float
class GroupLine(BaseModel):
    member:int
    dish_id:str
    name:str
    quantity:int
    price:int
    subtotal:int
    allergens:list[str]
class GroupMember(BaseModel):
    number:int
    label:str
    subtotal:int
class GroupView(BaseModel):
    id:str
    restaurant:Venue
    city:str
    status:Literal["OPEN","IMPORTED","PLACED","ABANDONED","EXPIRED"]
    host:bool
    member_number:int
    expires_at:float
    members:list[GroupMember]
    items:list[GroupLine]
    menu:list[Item]
    total:int

def venues(s):
    if s.cr["unsupported"]:
        return []
    return [Venue(**r) for r in restaurants.values() if s.available(r) and any(not s.dish_conflict(d) for d in menus[r["id"]])]

def load_group(s,key,join=False):
    row=s.db.execute("SELECT * FROM groups WHERE id=?",(key,)).fetchone()
    require(row,"GROUP_NOT_FOUND")
    member=s.db.execute("SELECT number FROM group_members WHERE gid=? AND uid=?",(key,s.uid)).fetchone()
    if not member and join:
        require(row["status"]=="OPEN" and row["expires"]>time.time(),"GROUP_CLOSED")
        require(restaurants[row["rid"]]["city"]==s.p["city"],"GROUP_CITY_MISMATCH")
        count=s.db.execute("SELECT COUNT(*) FROM group_members WHERE gid=?",(key,)).fetchone()[0]
        require(count<8,"GROUP_FULL")
        s.db.execute("INSERT INTO group_members VALUES(?,?,?)",(key,s.uid,count+1))
        member={"number":count+1}
    require(member,"GROUP_NOT_FOUND")
    return row,member["number"]

def member_stores(s,key):
    return [(Store(s.db,x["uid"]),x["number"]) for x in s.db.execute("SELECT uid,number FROM group_members WHERE gid=? ORDER BY number",(key,))]
def snapshot(s,row,host):
    result=Counter()
    lines=[]
    for guest,number in member_stores(s,row["id"]):
        for x in s.db.execute("SELECT dish_id,quantity FROM group_items WHERE gid=? AND uid=? ORDER BY dish_id",(row["id"],guest.uid)):
            d=dishes[x["dish_id"]]
            qty=x["quantity"]
            require(d["restaurant_id"]==row["rid"],"WRONG_RESTAURANT")
            require(guest.available(restaurants[row["rid"]]) and host.available(restaurants[row["rid"]]),"RESTAURANT_UNAVAILABLE")
            require(not guest.cr["unsupported"], "PARTICIPANT_RESTRICTION_UNRESOLVED" if guest.uid != s.uid else "UNSUPPORTED_ALLERGEN_UNRESOLVED:" + ",".join(guest.cr["unsupported"]))
            require(not host.cr["unsupported"], "HOST_RESTRICTION_UNRESOLVED" if host.uid != s.uid else "UNSUPPORTED_ALLERGEN_UNRESOLVED:" + ",".join(host.cr["unsupported"]))
            require(not guest.dish_conflict(d), "PARTICIPANT_RESTRICTION_CHANGED")
            require(not host.dish_conflict(d), "HOST_RESTRICTION_CHANGED")
            result[d["id"]]+=qty
            require(result[d["id"]]<=99,"GROUP_QUANTITY_LIMIT")
            lines.append(GroupLine(member=number,dish_id=d["id"],name=d["name"],quantity=qty,price=d["price"],subtotal=qty*d["price"],allergens=d["allergens"]))
    return dict(result),lines

def view(s,key,join=False):
    row,number=load_group(s,key,join)
    host=Store(s.db,row["host"])
    r=restaurants[row["rid"]]
    status="EXPIRED" if row["status"]=="OPEN" and row["expires"]<=time.time() else row["status"]
    # Read views may show incompatible existing requests so members can remove them.
    lines=[]
    members=[]
    for guest,n in member_stores(s,key):
        subtotal=0
        for x in s.db.execute("SELECT dish_id,quantity FROM group_items WHERE gid=? AND uid=? ORDER BY dish_id",(key,guest.uid)):
            d=dishes[x["dish_id"]]
            cost=x["quantity"]*d["price"]
            subtotal+=cost
            lines.append(GroupLine(member=n,dish_id=d["id"],name=d["name"],quantity=x["quantity"],price=d["price"],subtotal=cost,allergens=d["allergens"]))
        members.append(GroupMember(number=n,label="Host" if n==1 else f"Guest {n-1}",subtotal=subtotal))
    eligible=[item(d,host.p) for d in menus[row["rid"]] if not s.dish_conflict(d) and not host.dish_conflict(d)] if status=="OPEN" and s.available(r) and host.available(r) and not s.cr["unsupported"] and not host.cr["unsupported"] else []
    return GroupView(id=key,restaurant=Venue(**r),city=r["city"],status=status,host=s.uid==host.uid,member_number=number,expires_at=row["expires"],members=members,items=lines,menu=eligible,total=sum(x.subtotal for x in lines))
def create(s,rid):
    require(rid in restaurants and s.available(restaurants[rid]),"RESTAURANT_UNAVAILABLE")
    key=secrets.token_urlsafe(24)
    s.db.execute("INSERT INTO groups VALUES(?,?,?,?,?)",(key,s.uid,rid,time.time()+1800,"OPEN"))
    s.db.execute("INSERT INTO group_members VALUES(?,?,1)",(key,s.uid))
    return view(s,key)
def change_item(s,key,dish_id,quantity):
    row,_=load_group(s,key)
    require(row["status"]=="OPEN" and row["expires"]>time.time(),"GROUP_CLOSED")
    require(dish_id in dishes and 0<=quantity<=99,"INVALID_ITEM_OR_QUANTITY")
    d=dishes[dish_id]; host=Store(s.db,row["host"])
    require(d["restaurant_id"]==row["rid"],"WRONG_RESTAURANT")
    if quantity:
        require(s.available(restaurants[row["rid"]]) and host.available(restaurants[row["rid"]]),"RESTAURANT_UNAVAILABLE")
        s.require_no_unsupported()
        require(not host.cr["unsupported"], "HOST_RESTRICTION_UNRESOLVED" if host.uid != s.uid else "UNSUPPORTED_ALLERGEN_UNRESOLVED:" + ",".join(host.cr["unsupported"]))
        reason = s.dish_conflict(d) or host.dish_conflict(d)
        require(not reason, reason)
        total=s.db.execute("SELECT COALESCE(SUM(quantity),0) FROM group_items WHERE gid=? AND dish_id=? AND uid!=?",(key,dish_id,s.uid)).fetchone()[0]
        require(total+quantity<=99,"GROUP_QUANTITY_LIMIT")
        s.db.execute("INSERT INTO group_items VALUES(?,?,?,?) ON CONFLICT(gid,uid,dish_id) DO UPDATE SET quantity=excluded.quantity",(key,s.uid,dish_id,quantity))
    else:s.db.execute("DELETE FROM group_items WHERE gid=? AND uid=? AND dish_id=?",(key,s.uid,dish_id))
    return view(s,key)

def transfer(s,key):
    row,_=load_group(s,key)
    require(row["host"]==s.uid,"HOST_ONLY")
    require(row["status"]=="OPEN" and row["expires"]>time.time(),"GROUP_CLOSED")
    require(not s.cart,"CLEAR_PERSONAL_CART_FIRST")
    combined,_=snapshot(s,row,s)
    require(combined,"EMPTY_GROUP")
    s.cart=combined
    cart=s.save()
    s.db.execute("UPDATE groups SET status='IMPORTED' WHERE id=?",(key,))
    s.db.execute("INSERT INTO group_imports VALUES(?,?,?)",(s.uid,key,json.dumps(combined)))
    return cart

def checkout_check(s):
    """Imported basket is immutable unless cleared. Recheck guests at checkout."""
    row=s.db.execute("SELECT * FROM group_imports WHERE host=?",(s.uid,)).fetchone()
    if not row:return
    group=s.db.execute("SELECT * FROM groups WHERE id=?",(row["gid"],)).fetchone()
    combined,_=snapshot(s,group,s)
    require(combined==s.cart==json.loads(row["snapshot"]),"GROUP_CART_CHANGED")
