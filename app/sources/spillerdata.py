"""Kort, assists og spilletid pr. spiller i fodbold fra PropLines kampstatistik (gratis plan).

Vilkårene tillader beregninger på tallene, men ikke at de udgives som datasæt. Rådata ligger derfor i en fil for sig,
som kun findes i GitHubs byggecache. Appen får de færdige vurderinger. Mangler filen, hentes sæsonen igen.
"""
import os
import sqlite3
import time
from contextlib import closing
from datetime import date, timedelta

from .. import db
from .propline import API, SPORTS

LEAGUES = {k: v for k, v in SPORTS.items() if v.startswith("soccer")}
KEEP = 120        # så mange af dagens kald skal være tilbage til odds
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
        for e in todo:
            t = time.monotonic()
            r = client.get(f"{API}{LEAGUES[e['league']]}/events/{e['id']}/stats", headers=head, params=dict(stat_type=",".join(STATS)))
            left = int(r.headers.get("x-daily-remaining", 10 ** 6))
            if r.status_code in (401, 403, 429):
                failed.append(f"statistik (HTTP {r.status_code})")
                break
            rows = parse(r.json()["stats"]) if r.status_code == 200 else []
            if len(rows) >= 18:
                con.executemany("INSERT OR REPLACE INTO lines VALUES(?,?,?,?,?,?,?,?,?)", [(e["id"], *x) for x in rows])
                n += 1
            if len(rows) >= 18 or e["start"][:10] < (today - timedelta(3)).isoformat():
                con.execute("UPDATE events SET got=? WHERE id=?", (1 if len(rows) >= 18 else 2, e["id"]))
            con.commit()
            if left < KEEP:
                break
            time.sleep(max(0, .25 - (time.monotonic() - t)))
        have = [f"{r[0]} {r[1]}/{r[2]}" for r in con.execute("SELECT league, SUM(got=1), COUNT(*) FROM events GROUP BY league")]
    log(f"[spillerdata] {n} kampe hentet. Kampe med tal: {', '.join(have) or 'ingen'}. Kald tilbage i dag: {left}. Fejlede: {failed or 'ingen'}")
    return n
