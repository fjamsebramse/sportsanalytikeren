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
    import collections
    import re
    import httpx
    with httpx.Client(timeout=60, headers={"X-API-Key": os.environ["PROPLINE_KEY"]}) as c:
        print("fodbold:", sorted(s["key"] for s in c.get(propline.API.rstrip("/")).json() if "soccer" in s["key"]))
        for sport in ("soccer_epl", "soccer_italy_serie_a", "soccer_australia_aleague", "basketball_nba", "football_nfl", "cycling"):
            seen = collections.Counter()
            for e in c.get(f"{propline.API}{sport}/odds", params=dict(markets="h2h,totals,spreads", bookmakers="danskespil,unibet,bet25")).json():
                for b in e["bookmakers"]:
                    for mk in b["markets"]:
                        d = re.sub(r"[-+]?\d+(\.\d+)?", "#", mk.get("description") or "").replace(e["home_team"], "HJEMME").replace(e["away_team"], "UDE")
                        seen[b["key"], mk["key"], d, "hold" if mk.get("team") else "", mk.get("period") or "", mk.get("line_type"), len(mk["outcomes"])] += 1
            print(sport, *seen.most_common(28), sep="\n   ")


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
