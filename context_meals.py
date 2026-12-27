from datetime import datetime,timezone,timedelta
from commerce import BaseModel, Match, item, menus, restaurants, conflict

class NowResults(BaseModel):
    meal:str
    restaurants:list[Match]

def meal_at(hour):
    if 5<=hour<11:return "breakfast",("South Indian","Healthy"),("dosa","idli","poha","upma")
    if 11<=hour<16:return "lunch",("North Indian","Biryani","Healthy","South Indian"),("biryani","thali","rice","dal","roti")
    if 16<=hour<19:return "evening snack",("Street Food","South Indian","Desserts"),("chaat","vada","samosa","dosa")
    return "dinner" if hour>=19 else "late-night meal",("North Indian","Biryani","Chinese","Healthy"),("paneer","biryani","noodles","thali","rice")

def suggestions(s,hour=None,max_price=None):
    meal,cuisines,names=meal_at(datetime.now(timezone(timedelta(hours=5,minutes=30))).hour if hour is None else hour)
    if s.cr["unsupported"]:
        return NowResults(meal=meal,restaurants=[])
    limit=min(x for x in (s.p["budget"],max_price,10**9) if x is not None)
    ranked=[]
    for r in restaurants.values():
        if not s.available(r):continue
        choices=[]
        for d in menus[r["id"]]:
            if s.dish_conflict(d) or d["price"]>limit:continue
            score=2*(r["cuisine"] in cuisines)+2*any(n in d["name"].lower() for n in names)
            x=item(d,s.p)
            choices.append((-score,x.eta,x.price,-x.rating,d["id"],x))
        if choices:
            best=min(choices,key=lambda x:x[:5])
            ranked.append((best[:5],Match(**r,best=best[-1])))
    return NowResults(meal=meal,restaurants=[m for _,m in sorted(ranked,key=lambda x:x[0])[:3]])
