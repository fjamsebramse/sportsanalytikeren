"""Afprøvning: hvordan ser slutresultater ud i pokalkampe? Viser kun antal og statuskoder."""
import os
from collections import Counter
from datetime import date, timedelta
import httpx
B = "https://api.prop-line.com/v1/sports"
with httpx.Client(timeout=60, headers={"X-API-Key": os.environ["PROPLINE_KEY"]}) as c:
    for k in ("soccer_england_efl_cup", "soccer_fa_cup", "soccer_france_coupe_de_france", "soccer_spain_copa_del_rey", "soccer_england_league1", "soccer_championship", "soccer_uefa_europa_league"):
        r = c.get(f"{B}/{k}/scores", params=dict(date_from=(date.today() - timedelta(28)).isoformat(), date_to=date.today().isoformat()))
        fin = [e for e in r.json() if e.get("status") == "final"]
        print(k, len(fin), Counter((str(e.get("period")), str(e.get("clock")), "uafgjort" if e["home_score"] == e["away_score"] else "vinder") for e in fin).most_common(8), "situation", Counter(type(e.get("situation")).__name__ for e in fin), "uden mål", sum(e["home_score"] is None for e in fin))
        odd = [e for e in fin if str(e.get("period")) not in ("2", "None", "FT", "2.0")][:2]
        for e in odd + fin[:1]:
            x = c.get(f"{B}/{k}/events/{e['id']}/stats")
            j = x.json() if x.status_code == 200 else {}
            print("  stats", x.status_code, sorted(j)[:20], Counter(s["stat_type"] for s in j.get("stats", [])).most_common(30), "længste minutter", max([s["stat_value"] for s in j.get("stats", []) if s["stat_type"] == "minutes"], default=None))
    print("tilbage", r.headers.get("x-daily-remaining"))
