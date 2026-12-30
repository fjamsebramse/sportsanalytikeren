"""Kort, assists og spilletid pr. spiller i fodbold fra PropLines kampstatistik (gratis plan).

Vilkårene tillader beregninger på tallene, men ikke at de udgives som datasæt. Rådata ligger derfor i en fil for sig,
som kun findes i GitHubs byggecache. Appen får de færdige vurderinger. Mangler filen, hentes sæsonen igen.
"""
import json
import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, timedelta

from .. import db, props, scorers
from .propline import API, SPORTS, team

LEAGUES = {k: v for k, v in SPORTS.items() if v.startswith("soccer")}
KEEP = 250        # så mange af dagens kald skal være tilbage til odds
MOST = 420        # kampe pr. kørsel
STATS = ("yellow_cards", "red_cards", "assists", "minutes", "started")


def path():
    return db.DB_PATH.parent / "kampdata" / "kampdata.db"


def connect():
    path().parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path(), timeout=30)
    con.row_factory = sqlite3.Row
    con.executescript("""
        CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, league TEXT, start TEXT, home TEXT, away TEXT, got INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS lines(event TEXT, player TEXT, name TEXT, abbr TEXT, pos TEXT, started INTEGER, minutes REAL,
            cards INTEGER, assists INTEGER, PRIMARY KEY(event, player));""")
    return con


def parse(stats):
    """Én række pr. spiller, der var på banen. Spillere uden minutter eller kendt hold springes over."""
    out = {}
    for s in stats:
        if s["stat_type"] in STATS and s.get("player_name"):
            r = out.setdefault(s.get("player_id") or s["player_name"], dict(name=s["player_name"], abbr=s.get("team_abbr"), pos=s.get("position") or ""))
            r[s["stat_type"]] = s["stat_value"]
    return [(k, r["name"], r["abbr"], r["pos"], int(r.get("started") or 0), r["minutes"], int(bool(r["yellow_cards"] or r.get("red_cards"))), int(r["assists"]))
            for k, r in out.items() if r["abbr"] and r.get("minutes") and r.get("yellow_cards") is not None and r.get("assists") is not None]


def season_start(today=None):
    d = today or date.today()
    return date(d.year if d.month >= 8 else d.year - 1, 8, 1)


def collect(client, log=print, today=None):
    today = today or date.today()
    head, n, left, failed = {"X-API-Key": os.environ["PROPLINE_KEY"]}, 0, None, []
    with closing(connect()) as con:
        for league, sport in LEAGUES.items():
            newest = con.execute("SELECT MAX(start) FROM events WHERE league=? AND got=1", (league,)).fetchone()[0]
            day = max(season_start(today), date.fromisoformat(newest[:10]) - timedelta(7)) if newest else season_start(today)
            if con.execute("SELECT 1 FROM events WHERE league=? AND got=0 LIMIT 1", (league,)).fetchone() and newest:
                day = max(day, today - timedelta(30))
            while day <= today:
                end = min(day + timedelta(30), today)
                r = client.get(f"{API}{sport}/scores", headers=head, params=dict(date_from=day.isoformat(), date_to=end.isoformat()))
                if r.status_code != 200:
                    failed.append(f"{league} (HTTP {r.status_code})")
                    break
                con.executemany("INSERT INTO events(id,league,start,home,away) VALUES(?,?,?,?,?) ON CONFLICT(id) DO NOTHING",
                                [(e["id"], league, e["commence_time"], e["home_team"], e["away_team"]) for e in r.json() if e.get("status") == "final"])
                day = end + timedelta(1)
        con.execute("DELETE FROM lines WHERE event IN (SELECT id FROM events WHERE start<?)", (season_start(today).isoformat(),))
        con.execute("DELETE FROM events WHERE start<?", (season_start(today).isoformat(),))
        con.commit()
        # Nyeste først. En kamp uden statistik prøves igen i tre dage.
        todo = con.execute("SELECT id, league, start FROM events WHERE got=0 ORDER BY start DESC LIMIT ?", (MOST,)).fetchall()
        ask = lambda e: client.get(f"{API}{LEAGUES[e['league']]}/events/{e['id']}/stats", headers=head, params=dict(stat_type=",".join(STATS)))
        with ThreadPoolExecutor(4) as pool:
            for i in range(0, len(todo), 4):  # højst 4 kald i sekundet; planen tillader 5
                t = time.monotonic()
                got = list(zip(todo[i:i + 4], pool.map(ask, todo[i:i + 4])))
                for e, r in got:
                    left = min(left or 10 ** 6, int(r.headers.get("x-daily-remaining", 10 ** 6)))
                    if r.status_code != 200:
                        failed.append(f"statistik (HTTP {r.status_code})")
                        continue
                    rows = parse(r.json()["stats"])
                    if len(rows) >= 18:
                        con.executemany("INSERT OR REPLACE INTO lines VALUES(?,?,?,?,?,?,?,?,?)", [(e["id"], *x) for x in rows])
                        n += 1
                    if len(rows) >= 18 or e["start"][:10] < (today - timedelta(3)).isoformat():
                        con.execute("UPDATE events SET got=? WHERE id=?", (1 if len(rows) >= 18 else 2, e["id"]))
                con.commit()
                if left < KEEP or any(r.status_code in (401, 403, 429) for _, r in got):
                    break
                time.sleep(max(0, 1 - (time.monotonic() - t)))
        have = [f"{r[0]} {r[1]}/{r[2]}" for r in con.execute("SELECT league, SUM(got=1), COUNT(*) FROM events GROUP BY league")]
    log(f"[spillerdata] {n} kampe hentet. Kampe med tal: {', '.join(have) or 'ingen'}. Kald tilbage i dag: {left}. Fejlede: {sorted(set(failed)) or 'ingen'}")
    return n


# ---------- Vurderinger til appen ----------
def load():
    with closing(connect()) as con:
        events, lines = [dict(r) for r in con.execute("SELECT * FROM events WHERE got=1 ORDER BY start, id")], {}
        for r in con.execute("SELECT * FROM lines ORDER BY event, player"):
            lines.setdefault(r["event"], []).append(dict(r))
    return events, lines


def rename(con, events, today):
    """Giv holdene appens navne. Kilden staver samme hold på flere måder; et ukendt navn findes ud fra modstanderen og datoen."""
    known, games, alias = {}, {}, {}
    for league in LEAGUES:
        ms = con.execute("SELECT home, away, date FROM matches WHERE league=? AND season=(SELECT MAX(season) FROM matches WHERE league=? AND date<=?)",
                         (league, league, (today + timedelta(14)).isoformat())).fetchall()
        known[league] = {t for m in ms for t in (m["home"], m["away"])}
        for m in ms:
            games[league, m["home"], 1] = games.get((league, m["home"], 1), []) + [(m["date"], m["away"])]
            games[league, m["away"], 0] = games.get((league, m["away"], 0), []) + [(m["date"], m["home"])]
    for e in events:
        for k in ("home", "away"):
            alias[e["league"], e[k]] = team(e[k], e["league"], known[e["league"]])
    votes = {}
    for e in events:
        h, a = (alias[e["league"], e[k]] for k in ("home", "away"))
        if bool(h) != bool(a):
            day = date.fromisoformat(e["start"][:10])
            hits = [o for d, o in games.get((e["league"], h or a, int(bool(h))), []) if abs((date.fromisoformat(d) - day).days) <= 1]
            if len(hits) == 1:
                votes.setdefault((e["league"], e["away" if h else "home"]), []).append(hits[0])
    alias |= {k: v[0] for k, v in votes.items() if len(set(v)) == 1}
    out = [e | dict(home=alias[e["league"], e["home"]], away=alias[e["league"], e["away"]]) for e in events]
    return [e for e in out if e["home"] and e["away"]], sorted(k for k, v in alias.items() if not v)


def assess(con, log=print, today=None):
    """Skriv vurderinger af de kommende kampe og facit for de spillede i tabellen props."""
    today = today or date.today()
    events, lines = load()
    if not events:
        return 0
    events, strange = rename(con, events, today)
    team_of = props.sides(events, lines)
    # Facit
    played = {(e["league"], e["home"], e["away"]): e for e in events}
    for m in con.execute("SELECT DISTINCT m.* FROM props p JOIN matches m ON m.id=p.match_id WHERE p.done=0 AND m.date<=?", (today.isoformat(),)).fetchall():
        e = played.get((m["league"], m["home"], m["away"]))
        if e and abs((date.fromisoformat(e["start"][:10]) - date.fromisoformat(m["date"])).days) <= 4:
            by = {r["player"]: r for r in lines[e["id"]]}
            for p in con.execute("SELECT rowid AS id, * FROM props WHERE match_id=?", (m["id"],)).fetchall():
                r = by.get(p["player"])
                con.execute("UPDATE props SET done=1, value=? WHERE rowid=?", (r and r[props.MARKETS[p["market"]][0]], p["id"]))
    con.execute("DELETE FROM props WHERE match_id IN (SELECT id FROM matches WHERE date<?)", ((today - timedelta(60)).isoformat(),))
    # Test og vurderinger
    end, open_ = (today + timedelta(14)).isoformat(), "SELECT * FROM matches WHERE sport='fodbold' AND home_goals IS NULL AND date BETWEEN ? AND ? AND (kickoff_utc IS NULL OR substr(kickoff_utc,1,16)>?)"
    ahead = [dict(m) for m in con.execute(open_, (today.isoformat(), end, db.now()[:16])) if m["league"] in LEAGUES]
    goals, n = scorers.Data(con), 0
    for market, (stat, _) in props.MARKETS.items():
        prm, rep = props.backtest(events, lines, market)
        if not prm:
            log(f"[spillerdata] {market}: for få kampe til en test")
            continue
        con.execute("INSERT OR REPLACE INTO backtests VALUES(?,?,?,?)", (f"spiller:{market}", db.now(), json.dumps(prm), json.dumps(rep)))
        log(f"[backtest] {rep['label']}: n={rep['n']} Brier {rep['brier']:.4f} | " + ", ".join(
            f"{k} ({b['gain']:+.1%}, CI {b['ci'][0]:+.4f}..{b['ci'][1]:+.4f})" for k, b in rep["baselines"].items()) + f" | kalibreringsfejl {rep['ece']:.3f} | {prm}")
        s, prm, recent = props.Season(stat, team_of), props.Params(**prm), {}
        for e in events:
            s.add(e, lines[e["id"]])
            for side in ("home", "away"):
                recent.setdefault((e["league"], e[side]), []).append({r["player"] for r in lines[e["id"]] if team_of.get((e["league"], r["abbr"])) == e[side]})
        con.executemany("DELETE FROM props WHERE match_id=? AND market=? AND done=0", [(m["id"], market) for m in ahead])
        for m in ahead:
            names = [m["home"], m["away"]]
            done = con.execute("SELECT COUNT(*) FROM matches WHERE league=? AND season=? AND home_goals IS NOT NULL", (m["league"], m["season"])).fetchone()[0]
            if s.matches[m["league"]] < max(30, .85 * done):
                continue
            for i, own in enumerate(names):
                last = recent.get((m["league"], own), [])[-props.LAST:]
                squad = [p for p, w in s.where.items() if w == (m["league"], own) and len(s.games[p]) >= props.MIN_GAMES and any(p in x for x in last)]
                if len(last) < props.LAST or not squad:
                    continue
                known_as = scorers.squad(goals, m["league"], m["season"], m["away" if i else "home"])
                F = [s.features(m["league"], p, names[1 - i], i == 0) for p in squad]
                lo, hi = props.spread(F, prm)
                for p, f, q, a, b in zip(squad, F, props.chance(F, prm), lo, hi):
                    same = [x for x in known_as if scorers.fold(x) == scorers.fold(s.name[p])] or [x for x in known_as if scorers.same(x, s.name[p]) or scorers.same(s.name[p], x)]
                    # Kun én spiller må svare til navnet, ellers står de hver for sig.
                    alone = len(same) == 1 and sum(scorers.same(same[0], s.name[o]) or scorers.fold(same[0]) == scorers.fold(s.name[o]) for o in squad) == 1
                    con.execute("INSERT OR REPLACE INTO props(match_id,subject,market,player,name,team,p,lo,hi,games,hits,minutes,recent,rate,base,opp,side) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                        m["id"], scorers.player_id(m["league"], m["away" if i else "home"], same[0] if alone else s.name[p]), market, p, s.name[p], m["away" if i else "home"],
                        round(float(q), 5), round(min(float(a), float(q)), 5), round(max(float(b), float(q)), 5), len(s.games[p]), int(sum(y > 0 for y in s.games[p])), round(f[6] * 90, 1), sum(p in x for x in last),
                        round((prm.k * f[0] + f[1]) / (prm.k + f[2]), 4), round(f[0], 4), round((prm.k_opp + f[3]) / (prm.k_opp + f[4]) - 1, 4), round(f[5] - 1, 4)))
                    n += 1
    log(f"[spillerdata] {n} vurderinger i {len(ahead)} kampe. Hold uden match: {strange or 'ingen'}")
    return n
