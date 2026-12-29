"""Afprøvning: viser kun antal."""
import collections, os, statistics as st, time
from .service import BOOKS, MARKET
from .sources.base import Client
from .sources.propline import API
from .stats import american
K = {"basketball_nba": "player_points,player_rebounds,player_assists,player_threes,player_steals,player_blocks,player_turnovers,player_points_rebounds_assists,player_points_assists,player_points_rebounds,player_rebounds_assists,player_double_double",
     "football_nfl": "player_pass_yds,player_pass_tds,player_pass_attempts,player_pass_completions,player_pass_interceptions,player_rush_yds,player_rush_attempts,player_reception_yds,player_receptions,player_anytime_td"}
with Client() as c:
    H = {"X-API-Key": os.environ["PROPLINE_KEY"]}
    for sp, mk in K.items():
        t = time.time()
        r = c.get(f"{API}{sp}/odds", headers=H, params=dict(markets=mk, bookmakers=",".join([*BOOKS, *MARKET])))
        d = r.json() if r.status_code == 200 else []
        print(sp, r.status_code, len(r.content), round(time.time() - t, 1), "s; kampe", len(d), "tilbage", r.headers.get("x-daily-remaining"))
        shape, cover, both, lt = collections.Counter(), collections.defaultdict(set), collections.defaultdict(lambda: collections.defaultdict(dict)), collections.Counter()
        for e in d:
            for b in e["bookmakers"]:
                for m in b["markets"]:
                    lt[b["key"], m.get("line_type"), bool(m.get("period"))] += 1
                    for o in m["outcomes"]:
                        n = o["name"] if o["name"] in ("Over", "Under", "Yes", "No") else ("N+" if "+" in o["name"] else "navn")
                        shape[m["key"], b["key"], n, o.get("point") is not None, bool(o.get("description")), bool(o.get("player_id"))] += 1
                        if n in ("Over", "Under") and o.get("price") and not m.get("period") and not m.get("suspended_at"):
                            both[m["key"]][e["id"], o.get("description"), o.get("point")].setdefault(b["key"], {})[n] = american(o["price"])
        for k, v in sorted(shape.items(), key=str): print("form", *k, v)
        print("typer", dict(lt))
        for k, x in both.items():
            two = {q: {b for b, o in v.items() if len(o) == 2} for q, v in x.items()}
            own = [q for q, v in x.items() if set(v) & set(BOOKS)]
            sharp = [q for q in own if "pinnacle" in two[q]]
            full = [q for q in sharp if len(two[q] & set(MARKET)) >= 3]
            anyb = [q for q in own if len(two[q] & set(MARKET)) >= 3]
            print("dækning", k, "linjer", len(x), "danske", len(own), "+pinnacle", len(sharp), "+2 andre", len(full), "3+ uden krav om pinnacle", len(anyb), "kampe", len({q[0] for q in own}), "spillere", len({q[:2] for q in own}))
            for b in ("pinnacle", *BOOKS, "draftkings", "fanduel", "novig"):
                g = [sum(1 / z for z in v[b].values()) for v in x.values() if len(v.get(b, {})) == 2]
                if g: print("  margin", b, len(g), round(st.median(g), 3), round(max(g), 3))
    r = c.get(f"{API}basketball_nba/scores", headers=H, params=dict(date_from="2026-12-01", date_to="2026-12-28")); s = r.json()
    print("scores", r.status_code, len(s), collections.Counter(e.get("status") for e in s))
    e = next(e for e in s if e.get("status") == "final")
    r = c.get(f"{API}basketball_nba/events/{e['id']}/stats", headers=H); x = r.json()["stats"]
    print("stats", r.status_code, len(x), sorted({q["stat_type"] for q in x}), {k: type(v).__name__ for k, v in x[0].items()}, len({q["player_name"] for q in x}))
    r = c.get(f"{API}basketball_nba/injuries", headers=H); j = r.json(); print("skader", r.status_code, str(type(j)), len(j), list(j)[:8] if isinstance(j, dict) else list(j[0]))
