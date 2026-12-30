"""Afprøvning: hvilke fodboldligaer har både brugerens bookmakere og Pinnacle? Viser kun antal."""
import os, time
from collections import Counter
from datetime import date, timedelta
from statistics import median
import httpx
from .stats import careful

B = "https://api.prop-line.com/v1/sports"
OWN = ("unibet", "danskespil", "bet25")
MARKET = ("pinnacle", "matchbook", "betfair_ex", "sxbet", "novig", "betonlineag", "draftkings", "fanduel", "bovada", "heritage", "dafabet", "sbobet")
dec = lambda a: 1 + (a / 100 if a > 0 else 100 / -a)
with httpx.Client(timeout=60, headers={"X-API-Key": os.environ["PROPLINE_KEY"]}) as c:
    r = c.get(B); s = r.json(); s = s if isinstance(s, list) else s.get("sports", s)
    keys = sorted({x["key"] for x in s if x["key"].startswith("soccer")})
    print("ligaer", len(keys), keys)
    for k in keys:
        t = time.monotonic()
        r = c.get(f"{B}/{k}/odds", params=dict(markets="h2h,totals,spreads", bookmakers=",".join(OWN + MARKET)))
        if r.status_code != 200:
            print(k, "HTTP", r.status_code); continue
        n, val = Counter(), []
        for e in r.json():
            if e.get("live") or e.get("is_outright") or not e.get("away_team"): continue
            soon = e["commence_time"][:10] <= (date.today() + timedelta(16)).isoformat()
            n["kampe"] += 1; n["16 dage"] += soon
            lines = {}
            for b in e["bookmakers"]:
                for m in b["markets"]:
                    if m.get("period") or m.get("team"): continue
                    if m["key"] == "h2h" and len(m["outcomes"]) != 3: continue
                    pt = {abs(o.get("point") or 0) for o in m["outcomes"]}
                    if len(pt) == 1 and len(m["outcomes"]) in (2, 3):
                        lines.setdefault((m["key"], pt.pop()), {})[b["key"]] = {(o["name"], o.get("point")): dec(o["price"]) for o in m["outcomes"]}
            have = {b for q in lines.values() for b in q}
            for b in OWN + ("pinnacle",): n[b] += b in have
            ok = 0
            for q in lines.values():
                fair = {b: dict(zip(o, careful(list(o.values())))) for b, o in q.items() if b not in OWN and .985 < sum(1 / x for x in o.values()) < 1.1}
                sharp = fair.pop("pinnacle", None)
                if not sharp or len(fair) < 2: continue
                for b in OWN:
                    for o, x in q.get(b, {}).items():
                        f = [y[o] for y in fair.values() if o in y]
                        if o in sharp and f:
                            ok = 1; val.append(min(sharp[o], median(f)) * x - 1)
            n["kan få units"] += ok
        sc = c.get(f"{B}/{k}/scores", params=dict(date_from=(date.today() - timedelta(25)).isoformat(), date_to=date.today().isoformat()))
        st = Counter(x.get("status") for x in sc.json()) if sc.status_code == 200 else sc.status_code
        print(k, dict(n), "odds", len(val), "median", round(median(val), 3) if val else None, "1-15%", sum(.01 <= v <= .15 for v in val), "facit", dict(st) if isinstance(st, Counter) else st)
        time.sleep(max(0, .5 - (time.monotonic() - t)))
    print("tilbage", r.headers.get("x-daily-remaining"))
