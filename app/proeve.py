import os, collections, json, httpx, time
from contextlib import closing
from . import props
from .sources import propline as P, spillerdata as sd
with closing(sd.connect()) as con:
    ev=[dict(r) for r in con.execute("SELECT * FROM events WHERE got=1 ORDER BY start,id")];L=collections.defaultdict(list)
    for r in con.execute("SELECT * FROM lines"): L[r["event"]].append(dict(r))
    print([tuple(r) for r in con.execute("SELECT league,got,COUNT(*),MIN(start),MAX(start) FROM events GROUP BY 1,2")])
print(len(ev),sum(map(len,L.values())))
T=props.sides(ev,L);print("hold",collections.Counter(k[0] for k in T),"uens",[k for k in {(e["league"],r["abbr"]) for e in ev for r in L[e["id"]]} if k not in T], {l:len({v for (a,_),v in T.items() if a==l}) for l in {k[0] for k in T}})
print("pos",collections.Counter((r["pos"].split("-")[0],props.group(r["pos"])) for v in L.values() for r in v).most_common(40))
for l in {e["league"] for e in ev}:
    rs=[r for e in ev if e["league"]==l for r in L[e["id"]]];n=sum(e["league"]==l for e in ev);print(l,"kort pr kamp",round(sum(r["cards"] for r in rs)/n,2),"assists",round(sum(r["assists"] for r in rs)/n,2),"spillere",round(len(rs)/n,1))
for k in props.MARKETS:
    t=time.time();prm,rep=props.backtest(ev,L,k)
    print(k,prm,rep and (rep["n"],rep["start"],rep["end"],round(rep["hit_rate"],3),round(rep["mean_p"],3),round(rep["brier"],4),{a:(round(b["gain"],3),[round(x,4) for x in b["ci"]]) for a,b in rep["baselines"].items()},"ece",round(rep["ece"],3)),round(time.time()-t,1))
    if rep: print([(b["n"],round(b["predicted"],3),round(b["actual"],3)) for b in rep["bins"]])

import sys
from . import publish, db, service
publish.restore(sys.argv[1]); db.init()
P.SOURCE.run()
with db.connect() as con:
    print(sd.assess(con)); con.commit()
    print("uens hold", con.execute("SELECT m.league, COUNT(DISTINCT m.id), COUNT(*), AVG(p.p), MAX(p.p) FROM props p JOIN matches m ON m.id=p.match_id GROUP BY 1").fetchall() and [tuple(r) for r in con.execute("SELECT m.league, p.market, COUNT(DISTINCT m.id), COUNT(*), ROUND(AVG(p.p),3), ROUND(MAX(p.p),3) FROM props p JOIN matches m ON m.id=p.match_id GROUP BY 1,2")])
    odd=[tuple(r) for r in con.execute("SELECT m.league, q.market, COUNT(*) FROM prices q JOIN matches m ON m.id=q.match_id WHERE q.market IN ('kort','assist') GROUP BY 1,2")];print("odds hentet",odd)
    t=time.time();print(service.rank(con),"udfald",round(time.time()-t,1),"s")
    hit=collections.Counter();vals=collections.defaultdict(list)
    pr={(r["match_id"],r["subject"],r["market"]):dict(r) for r in con.execute("SELECT * FROM props")}
    for mid,sub,mk,ln,sel,b,o,f in service.prices(con)["items"]:
        if mk in props.MARKETS: r=pr[mid,sub,mk];vals[mk].append((r["p"],1/o))
    import numpy as np
    for k,v in vals.items():
        a=np.array(v);print(k,"parret",len(a),"model",a[:,0].mean().round(3),"1/odds",a[:,1].mean().round(3),"korrelation",np.corrcoef(a.T)[0,1].round(2),"model/odds",np.quantile(a[:,0]/a[:,1],(.05,.25,.5,.75,.95)).round(2))
    print("målscorernavn genbrugt",con.execute("SELECT AVG(subject NOT LIKE '%|'||name) FROM props").fetchone()[0])
import statistics as st
c=httpx.Client(timeout=60,headers={"X-API-Key":os.environ["PROPLINE_KEY"]})
from .stats import american
ev=c.get(f"{P.API}soccer_epl/odds",params=dict(markets="player_cards,player_assists,anytime_goal_scorer",bookmakers="unibet,draftkings,bovada,hardrock,betmgm,fanduel,bet99,superbet_ro")).json()
O=collections.defaultdict(dict)
for e in ev:
    for b in e["bookmakers"]:
        for m in b["markets"]:
            for o in m["outcomes"]:
                n=o["name"];
                if n in("No","Under") or n.startswith("2+") or n.startswith("3+") or not o.get("price"): continue
                O[m["key"],b["key"]][e["id"],o.get("player_id") or o.get("description") or n]=1/american(o["price"])
for (k,b),v in sorted(O.items()):
    ms={x[0] for x in v};u=O.get((k,"unibet"),{});cm=[(v[x],u[x]) for x in v if x in u]
    print(k,b,"kampe",len(ms),"spillere/kamp",round(len(v)/len(ms),1),"sum 1/odds pr kamp",round(sum(v.values())/len(ms),2),"mod unibet",len(cm),cm and (round(st.mean(a for a,_ in cm),3),round(st.mean(b for _,b in cm),3)))
