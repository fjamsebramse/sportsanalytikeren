"""Fodboldligaer, der kun er med for oddsenes skyld. Der er ingen model: chancen er medianen af mindst tre bookmakeres chancer uden margin.

Kampprogram, odds og resultater kommer fra PropLine. Spil afgøres efter 90 minutter, så i pokalkampe lægges de to halvlege sammen.
"""
from datetime import date, datetime, timedelta, timezone

import numpy as np

from .stats import devig

# liga: (PropLines nøgle, kan have forlænget spilletid). Med er kun ligaer, hvor en af brugerens bookmakere og Pinnacle har set odds.
LEAGUES = {
    "Champions League": ("soccer_uefa_champions_league", True), "Europa League": ("soccer_uefa_europa_league", True), "Conference League": ("soccer_uefa_conference_league", True),
    "Championship": ("soccer_championship", False), "League One": ("soccer_england_league1", False), "League Two": ("soccer_england_league2", False),
    "FA Cup": ("soccer_fa_cup", True), "EFL Cup": ("soccer_england_efl_cup", True), "Ligue 1": ("soccer_ligue_1", False), "LaLiga 2": ("soccer_spain_segunda_division", False),
    "Primeira Liga": ("soccer_primeira_liga", False), "Scottish Premiership": ("soccer_scottish_premiership", False), "Saudi Pro League": ("soccer_saudi_pro", False)}
LEAST = 3    # bookmakere
GIVE_UP = 14  # dage uden resultat, før et spil annulleres


def season(day):
    y = int(day[:4]) - (day[5:7] < "07")
    return f"{y}-{(y + 1) % 100:02d}"


def begins(event):
    return datetime.fromisoformat(event["commence_time"]).astimezone(timezone.utc)


def match(con, league, event):
    """Find eller opret kampen. En flyttet kamp beholder sit id, også når kilden giver den et nyt."""
    t = begins(event)
    day, home, away = t.date(), event["home_team"], event["away_team"]
    r = con.execute("SELECT id FROM matches WHERE id=?", (f"pl|{event['id']}",)).fetchone() or con.execute(
        "SELECT id FROM matches WHERE league=? AND home=? AND away=? AND home_goals IS NULL AND date BETWEEN ? AND ?",
        (league, home, away, (day - timedelta(3)).isoformat(), (day + timedelta(3)).isoformat())).fetchone()
    mid = r[0] if r else f"pl|{event['id']}"
    con.execute("INSERT INTO matches(id,source,sport,league,season,date,kickoff_utc,home,away) VALUES(?,'propline','fodbold',?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET date=excluded.date, kickoff_utc=excluded.kickoff_utc",
                (mid, league, season(day.isoformat()), day.isoformat(), t.strftime("%Y-%m-%dT%H:%M:%SZ"), home, away))
    return mid


def refresh(con, own, others, needed):
    """Beregn chancerne ud fra de nyeste odds, kun for grænser som en af brugerens bookmakere har."""
    con.execute("DELETE FROM market_lines")
    lines, rows = {}, []
    marks = ",".join("?" * len(LEAGUES))
    for r in con.execute(f"SELECT p.* FROM prices p JOIN matches m ON m.id=p.match_id WHERE p.subject='hold' AND m.league IN ({marks})", (*LEAGUES,)):
        lines.setdefault((r["match_id"], r["market"], r["line"]), {}).setdefault(r["book"], {})[r["selection"]] = r["odds"]
    for (mid, mk, line), books in lines.items():
        want = needed(dict(sport="fodbold"), mk)
        fair = [dict(zip(o, devig(list(o.values()))[1])) for b, o in books.items() if b in others and set(o) == want and .985 < sum(1 / x for x in o.values()) < 1.1]
        if len(fair) < LEAST or not any(b in own and set(o) == want for b, o in books.items()):
            continue
        mid_p = {s: float(np.median([f[s] for f in fair])) for s in want}
        total = sum(mid_p.values())
        rows += [(mid, mk, line, s, round(p / total, 5), round(min(p / total, *(f[s] for f in fair)), 5), round(max(p / total, *(f[s] for f in fair)), 5), len(fair)) for s, p in mid_p.items()]
    con.executemany("INSERT INTO market_lines VALUES(?,?,?,?,?,?,?,?)", rows)
    return len({r[:3] for r in rows})


def lines(con, mid):
    """{marked: {grænse: {udfald: række}}}"""
    out = {}
    for r in con.execute("SELECT * FROM market_lines WHERE match_id=? ORDER BY market, line", (mid,)):
        out.setdefault(r["market"], {}).setdefault(r["line"], {})[r["selection"]] = dict(r)
    return out


def main(by_line):
    """Den halve grænse med mest lige chancer."""
    return min(by_line, key=lambda x: (x is not None and x % 1 == 0, max(r["p"] for r in by_line[x].values())))


def full_time(event, stats):
    """Stillingen efter 90 minutter eller None. stats: kampens tal hos kilden; kræves kun i pokalkampe."""
    if stats is None:
        return (event["home_score"], event["away_score"]) if event.get("period") in (None, "", "FT") else None
    got = {s["stat_type"]: s["stat_value"] for s in stats if str(s["stat_type"]).startswith("period_h")}
    try:
        h, a = (int(got[f"period_h1_{x}"] + got[f"period_h2_{x}"]) for x in ("home", "away"))
    except (KeyError, TypeError):
        return None
    return (h, a) if h <= event["home_score"] and a <= event["away_score"] else None


def results(con, client, api, head, keep, log=print, now=None):
    """Hent resultater til spillede kampe. Kun ligaer, der mangler nogle, koster et kald."""
    now = now or datetime.now(timezone.utc)
    marks = ",".join("?" * len(LEAGUES))
    todo = {}
    for m in con.execute(f"SELECT id, league, home, away, date, kickoff_utc FROM matches WHERE league IN ({marks}) AND home_goals IS NULL AND kickoff_utc<? AND date>=?",
                         (*LEAGUES, (now - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M"), (now.date() - timedelta(GIVE_UP)).isoformat())):
        todo.setdefault(m["league"], []).append(dict(m))
    n, left, failed = 0, 10 ** 6, []
    for league, ms in todo.items():
        key, cup = LEAGUES[league]
        if left < keep:
            break
        r = client.get(f"{api}{key}/scores", headers=head, params=dict(date_from=min(m["date"] for m in ms), date_to=now.date().isoformat()))
        left = int(r.headers.get("x-daily-remaining", left))
        if r.status_code != 200:
            failed.append(f"{league} (HTTP {r.status_code})")
            continue
        final = [e for e in r.json() if e.get("status") == "final" and e.get("home_score") is not None and e.get("away_score") is not None]
        for m in ms:
            hits = [e for e in final if f"pl|{e['id']}" == m["id"]] or [e for e in final if (e["home_team"], e["away_team"]) == (m["home"], m["away"]) and abs((begins(e).date() - date.fromisoformat(m["date"])).days) <= 1]
            if len(hits) != 1:
                continue
            stats = None
            if cup:
                if left < keep:
                    break
                s = client.get(f"{api}{key}/events/{hits[0]['id']}/stats", headers=head)
                left = int(s.headers.get("x-daily-remaining", left))
                if s.status_code != 200:
                    continue
                stats = s.json().get("stats", [])
            score = full_time(hits[0], stats)
            if score:
                con.execute("UPDATE matches SET home_goals=?, away_goals=? WHERE id=?", (*score, m["id"]))
                n += 1
    log(f"[odds-ligaer] {n} af {sum(map(len, todo.values()))} resultater hentet. Fejlede: {failed or 'ingen'}")
    return n
