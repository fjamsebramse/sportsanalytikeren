"""Afprøvning: hvor meget CS2 er der? Viser kun antal."""
import os
from collections import Counter, defaultdict
from statistics import median
import httpx

H = {"X-API-Key": os.environ["PROPLINE_KEY"]}
B = "https://api.prop-line.com/v1/sports/esports/"
OWN = ("unibet", "danskespil", "bet25")
dec = lambda a: 1 + (a / 100 if a > 0 else 100 / -a)
with httpx.Client(timeout=60, headers=H) as c:
    r = c.get(B + "odds", params={"markets": "h2h,spreads,totals"})
    print("odds", r.status_code, len(r.content))
    ev = r.json() if r.status_code == 200 else []
    print("kampe", len(ev), "felter", sorted(ev[0]) if ev else [])
    title = lambda e: next((str(e[k]) for k in ("league", "title", "tournament", "sport_title", "competition") if e.get(k)), "?")
    print("titler", Counter(title(e) for e in ev).most_common(25))
    books, both, value, marg = defaultdict(Counter), Counter(), defaultdict(list), defaultdict(list)
    for e in ev:
        t = "CS2" if any(x in str({k: v for k, v in e.items() if k != "bookmakers"}).lower() for x in ("cs2", "counter")) else "andet"
        q = {}
        for b in e.get("bookmakers", []):
            for m in b["markets"]:
                books[t][b["key"], m["key"]] += 1
                if m["key"] == "h2h" and len(m["outcomes"]) == 2:
                    q[b["key"]] = {o["name"]: dec(o["price"]) for o in m["outcomes"]}
        for b, o in q.items():
            marg[t, b].append(sum(1 / x for x in o.values()) - 1)
        own = [b for b in OWN if b in q]
        fair = {b: {n: 1 / x / sum(1 / y for y in o.values()) for n, x in o.items()} for b, o in q.items() if b not in OWN and .985 <= sum(1 / y for y in o.values()) <= 1.1}
        both[t, "alle"] += 1
        both[t, "egen bookmaker"] += bool(own)
        both[t, "pinnacle"] += "pinnacle" in q
        both[t, "egen + pinnacle"] += bool(own and "pinnacle" in q)
        if own and "pinnacle" in fair and len(fair) >= 3:
            both[t, "kan få units"] += 1
            for b in own:
                for n, x in q[b].items():
                    ps = [f[n] for f in fair.values() if n in f]
                    if len(ps) >= 3:
                        value[t, b].append(median(ps) * x - 1)
    print("dækning", dict(both))
    for t, x in books.items():
        print(t, x.most_common(45))
    print("margin", {k: round(median(v), 3) for k, v in marg.items()})
    print("værdi", {k: (len(v), round(median(v), 3), round(max(v), 3), sum(x >= .01 for x in v)) for k, v in value.items()})
    r = c.get(B + "scores", params={"daysFrom": 3})
    s = r.json() if r.status_code == 200 else []
    print("scores", r.status_code, len(s), Counter(str(x.get("status")) for x in s), sorted(s[0]) if s else [])
    print("kald tilbage", {k: v for k, v in r.headers.items() if "remaining" in k.lower()})
