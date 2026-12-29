"""NBA-spillere. Appen har ingen egen spillermodel i NBA: chancen er medianen af mindst tre bookmakeres chancer uden margin.

Tabellen nba_props har én række pr. spiller, marked og grænse, som en af brugerens bookmakere tilbyder. Facit skrives i samme række.
"""
import re
import unicodedata
from datetime import date, datetime, timedelta

import numpy as np

from .stats import Unavailable, devig

# marked: (navn i appen, PropLines nøgle for odds, PropLines nøgle for kampstatistik)
MARKETS = {
    "nba_point": ("Point", "player_points", "points"),
    "nba_rebounds": ("Rebounds", "player_rebounds", "rebounds"),
    "nba_assists": ("Assists", "player_assists", "assists"),
    "nba_treere": ("Trepointsscoringer", "player_threes", "threes"),
    "nba_pra": ("Point + rebounds + assists", "player_points_rebounds_assists", "points_rebounds_assists"),
    "nba_steals": ("Steals", "player_steals", "steals"),
    "nba_blocks": ("Blocks", "player_blocks", "blocks"),
}
LEAST = 3  # bookmakere


def key(name):
    """Samme spiller trods accenter, punktummer og Jr./III."""
    s = "".join(c for c in unicodedata.normalize("NFKD", name.lower()) if not unicodedata.combining(c))
    return " ".join(w for w in re.sub(r"[.'’`]", "", s).replace("-", " ").split() if w not in ("jr", "sr", "ii", "iii", "iv", "v"))


def refresh(con, names, own, others):
    """Beregn chancerne ud fra de nyeste odds. names: {emne: navn}, own: brugerens bookmakere, others: dem, chancen regnes af."""
    con.execute("UPDATE nba_props SET live=0")
    lines, n = {}, 0
    for r in con.execute("SELECT * FROM prices WHERE subject LIKE 'nb|%'"):
        lines.setdefault((r["match_id"], r["subject"], r["market"], r["line"]), {}).setdefault(r["book"], {})[r["selection"]] = r["odds"]
    for k, books in lines.items():
        fair = [devig([o["over"], o["under"]])[1][0] for b, o in books.items() if b in others and set(o) == {"over", "under"} and .985 < 1 / o["over"] + 1 / o["under"] < 1.1]
        if len(fair) < LEAST or not any(b in own and len(o) == 2 for b, o in books.items()):
            continue
        con.execute("INSERT INTO nba_props(match_id,subject,market,line,name,p,lo,hi,books,live) VALUES(?,?,?,?,?,?,?,?,?,1) ON CONFLICT DO UPDATE SET "
                    "name=excluded.name,p=excluded.p,lo=excluded.lo,hi=excluded.hi,books=excluded.books,live=1",
                    (*k, names.get(k[1], k[1][3:]), *(round(float(v), 5) for v in (np.median(fair), min(fair), max(fair))), len(fair)))
        n += 1
    con.execute("DELETE FROM nba_props WHERE match_id IN (SELECT id FROM matches WHERE date<?)", ((date.today() - timedelta(45)).isoformat(),))
    return n


def offered(con, mid):
    return [dict(r) for r in con.execute("SELECT * FROM nba_props WHERE match_id=? AND live=1 ORDER BY market='nba_point' DESC, line DESC, name", (mid,))]


def squad(con, mid):
    """Kampens spillere med bookmakernes grænser."""
    out = {}
    for r in offered(con, mid):
        p = out.setdefault(r["subject"], dict(player_id=r["subject"], name=r["name"], team="", pos="", available=True, note="", markets={}, lines={}))
        if r["market"] not in p["markets"]:
            p["markets"][r["market"]], p["lines"][r["market"]] = r["line"], dict(p=r["p"], books=r["books"])
    return list(out.values())


def estimate(con, m, subject, market, line):
    if market not in MARKETS:
        raise ValueError("Ukendt marked")
    rows = con.execute("SELECT * FROM nba_props WHERE match_id=? AND subject=? AND market=? ORDER BY live DESC, line", (m["id"], subject, market)).fetchall()
    r = next((r for r in rows if r["line"] == line), None)
    if not r:
        known = ", ".join(sorted({f"{x['line']:g}".replace(".", ",") for x in rows if x["live"]}))
        raise Unavailable(f"Appen har ingen model for NBA-spillere og kan kun vurdere bookmakernes egne grænser{f' ({known})' if known else ''}")
    dk = lambda v: f"{v:.1%}".replace(".", ",").replace("%", " %")
    return dict(subject=subject, label=r["name"], title=MARKETS[market][0], mean=r["p"], mean_label="Chancen er bookmakernes, ikke appens egen model",
                sample=r["books"], sample_label=f"{r['books']} bookmakere", warnings=[] if r["live"] else ["Bookmakerne har flyttet grænsen, så chancen kan være forældet."], line=line,
                factors=[dict(name="Bookmakernes midterste chance for over", value=dk(r["p"]), effect=None, note="uden margin"),
                         dict(name="Laveste og højeste", value=f"{dk(r['lo'])} til {dk(r['hi'])}", effect=None, note="usikkerheden viser kun, hvor uenige de er")],
                options=[dict(selection="over", label="Over", p=r["p"], lo=r["lo"], hi=r["hi"]), dict(selection="under", label="Under", p=1 - r["p"], lo=1 - r["hi"], hi=1 - r["lo"])],
                missing=["spillerens egen form", "sene afbud"], few=LEAST, many=6)


def outcome(con, r, m):
    got = con.execute("SELECT value, done FROM nba_props WHERE match_id=? AND subject=? AND market=? ORDER BY done DESC LIMIT 1", (m["id"], r["subject"], r["market"])).fetchone()
    if not got or not got["done"]:  # tallene kommer som regel inden for et døgn
        return ("annulleret", "tal mangler hos kilden") if m["date"] < (date.today() - timedelta(21)).isoformat() else None
    if got["value"] is None:
        return "annulleret", "spillede ikke"
    return ("ramt" if (got["value"] > r["line"]) == (r["selection"] == "over") else "ikke ramt"), f"{got['value']:g}"


def results(con, client, url, head, team, keep, log=print):
    """Hent facit til de spillede kampe, appen har vurderet. Kun tal til vurderede spillere gemmes."""
    todo = [dict(m) for m in con.execute("SELECT DISTINCT m.id, m.home, m.away, m.date FROM nba_props p JOIN matches m ON m.id=p.match_id WHERE p.done=0 AND m.home_goals IS NOT NULL ORDER BY m.date")]
    if not todo:
        return 0
    known = {t for r in con.execute("SELECT home, away FROM matches WHERE league='NBA' AND season=(SELECT MAX(season) FROM matches WHERE league='NBA')") for t in r}
    first = max(date.fromisoformat(todo[0]["date"]) - timedelta(1), date.today() - timedelta(29))
    r = client.get(url + "/scores", headers=head, params=dict(date_from=first.isoformat(), date_to=date.today().isoformat()))
    if r.status_code != 200:
        log(f"[nba] facit: HTTP {r.status_code}")
        return 0
    games, n = {}, 0
    for e in r.json():
        if e.get("status") == "final":
            games.setdefault((team(e["home_team"], "NBA", known), team(e["away_team"], "NBA", known)), []).append((datetime.fromisoformat(e["commence_time"]).date(), e["id"]))
    for m in todo:
        hits = [i for d, i in games.get((m["home"], m["away"]), []) if abs((d - date.fromisoformat(m["date"])).days) <= 1]
        if len(hits) != 1:
            continue
        r = client.get(f"{url}/events/{hits[0]}/stats", headers=head, params=dict(stat_type=",".join(["minutes", *(v[2] for v in MARKETS.values())])))
        if r.status_code != 200:
            log(f"[nba] kampstatistik: HTTP {r.status_code}")
            break
        by, on = {}, set()
        for s in r.json()["stats"]:
            for who in {s.get("player_id"), key(s.get("player_name") or "")} - {None, ""}:
                by.setdefault(who, {})[s["stat_type"]] = s["stat_value"]
                if s["stat_type"] == "minutes" and s["stat_value"]:
                    on.add(who)
        if sum(1 for w in on if not str(w).startswith("nba:")) < 14:  # ufuldstændig; prøves igen
            continue
        for p in con.execute("SELECT rowid AS id, * FROM nba_props WHERE match_id=?", (m["id"],)).fetchall():
            who = next((w for w in (p["subject"][3:], key(p["name"])) if w in on), None)
            con.execute("UPDATE nba_props SET done=1, live=0, value=? WHERE rowid=?", (by[who].get(MARKETS[p["market"]][2], 0) if who else None, p["id"]))
        n += 1
        if int(r.headers.get("x-daily-remaining", 10 ** 6)) < keep:
            break
    log(f"[nba] facit til {n} af {len(todo)} kampe")
    return n
