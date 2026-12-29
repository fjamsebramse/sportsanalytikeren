"""python -m app.tjek <adresse>: afprøv PropLine på den offentliggjorte database. Udgiver intet og viser kun antal."""
import os
import sys

from . import db, publish, service
from .sources import propline


def kontrol(con):
    """Er odds knyttet til det rigtige udfald? Sammenlign bookmakerne indbyrdes og med modellen."""
    dup = con.execute("SELECT market, book, COUNT(*), SUM(lo<>hi), MAX(hi/lo) FROM (SELECT market, book, MIN(odds) lo, MAX(odds) hi FROM prices GROUP BY match_id, subject, market, line, selection, book HAVING COUNT(*)>1) GROUP BY 1,2").fetchall()
    print("Dubletter (marked, bookmaker, antal, forskellige odds, største forhold):", [tuple(r) for r in dup])
    diff, wide, margin = {}, [], {}
    for (mid,) in con.execute("SELECT DISTINCT match_id FROM prices").fetchall():
        m = service.get_match(con, mid)
        own = {t["key"]: t for t in service.team_markets(con, m)[0]}
        for (subject, market), lines in service.priced(con, m).items():
            for line, books in lines.items():
                fair = {}
                for b, o in books.items():
                    if len(o) > 1:
                        g, f = service.devig(list(o.values()))
                        margin.setdefault((m["league"], b, market), []).append(g)
                        fair[b] = dict(zip(o, f))
                known = own.get(market)
                if known and known["odds"] and known["line"] == line:
                    fair["nflverse"] = dict(zip(known["selections"], service.devig(known["odds"])[1]))
                bs = sorted(fair)
                for i, a in enumerate(bs):
                    for b in bs[i + 1:]:
                        d = max(abs(fair[a][s] - fair[b][s]) for s in fair[a])
                        diff.setdefault((m["league"], market, a, b), []).append(d)
                        if d > .08:
                            wide.append((m["home"], m["away"], market, line, a, b, round(d, 2)))
    for k, v in sorted(diff.items()):
        print("forskel", *k, len(v), "median", round(sorted(v)[len(v) // 2], 3), "størst", round(max(v), 3), sep=" | ")
    print("Store forskelle:", len(wide), wide[:12])
    for k, v in sorted(margin.items()):
        print("margin", *k, len(v), "mindst", round(min(v), 3), "median", round(sorted(v)[len(v) // 2], 3), "størst", round(max(v), 3), sep=" | ")
    names = con.execute("SELECT COUNT(DISTINCT match_id||subject) FROM prices WHERE market='maal'").fetchone()[0]
    found = sum(1 for (mid,) in con.execute("SELECT DISTINCT match_id FROM prices WHERE market='maal'").fetchall() for k in service.priced(con, service.get_match(con, mid)) if k[1] == "maal")
    print("Målscorere hos bookmaker:", names, "genkendt:", found)


def kilden():
    import httpx
    head = {"X-API-Key": os.environ["PROPLINE_KEY"]}
    with httpx.Client(timeout=60, headers=head) as c:
        print("ligaer:", [(s["key"], s["active"]) for s in c.get(propline.API.rstrip("/")).json() if any(w in s["key"] for w in ("denmark", "danish", "superliga", "aleague", "cycl"))])
        for sport in ("soccer_epl", "basketball_nba", "soccer_italy_serie_a"):
            r = c.get(f"{propline.API}{sport}/odds", params=dict(markets="h2h"))
            print(sport, "bookmakere:", sorted({b["key"] for e in r.json() for b in e["bookmakers"]}))
        for sport, t in (("soccer_spain_la_liga", ("Celta Vigo", "Elche")), ("soccer_germany_bundesliga", ("1. FC Cologne",))):
            print([(e["home_team"], e["away_team"], e["commence_time"]) for e in c.get(f"{propline.API}{sport}/events").json() if e["home_team"] in t])
        r = c.get(f"{propline.API}soccer_epl/odds", params=dict(markets="totals,spreads,anytime_goal_scorer", bookmakers="danskespil,unibet")).json()
        e = next(e for e in r if len(e["bookmakers"]) > 1)
        for b in e["bookmakers"]:
            for mk in b["markets"][:14]:
                print("eksempel", b["key"], {k: v for k, v in mk.items() if k not in ("outcomes", "last_update")}, [{k: v for k, v in o.items() if v is not None and k in ("name", "description", "point", "side", "period")} for o in mk["outcomes"][:2]])
        print("nulstillet kvote:", {k: v for k, v in c.get(propline.API.rstrip("/")).headers.items() if k.lower().startswith("x-daily")})


def main():
    if not os.environ.get("PROPLINE_KEY"):
        print("Nøglen PROPLINE_KEY er ikke sat endnu. Intet er afprøvet.")
        return
    publish.restore(sys.argv[1])
    db.init()
    kilden()
    if not propline.SOURCE.run():
        raise SystemExit("Ingen odds hentet. Se fejlen ovenfor")
    with db.connect() as con:
        kontrol(con)
        for r in con.execute("SELECT m.league, p.book, p.market, COUNT(DISTINCT m.id), COUNT(*) FROM prices p JOIN matches m ON m.id=p.match_id GROUP BY 1,2,3"):
            print(*r, sep=" | ")
        print(service.rank(con), "udfald på toplisten,", len(service.prices(con)["items"]), "sammenligninger med bookmakere")


if __name__ == "__main__":
    main()
