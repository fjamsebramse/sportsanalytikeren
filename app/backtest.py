"""Kører alle backtests. Indstillinger vælges på ældre sæsoner og måles på nyere.

Hver vurdering bruger kun tidligere kampdage i samme sæson.
"""
import json
import time

from . import cycling, db, players, scorers, teams
from .stats import Unavailable


def save(con, key, params, rep):
    con.execute("INSERT OR REPLACE INTO backtests VALUES(?,?,?,?)", (key, db.now(), json.dumps(params), json.dumps(rep)))


def show(log, rep):
    log(f"[backtest] {rep['group']}: {rep['label']}: n={rep['n']} Brier {rep['brier']:.4f} | "
        + ", ".join(f"{k} {b['brier']:.4f} ({b['gain']:+.1%}, CI {b['ci'][0]:+.4f}..{b['ci'][1]:+.4f})"
                    for k, b in rep["baselines"].items()) + f" | kalibreringsfejl {rep['ece']:.3f}")


def league_games(con, sport):
    out = {}
    for m in con.execute("SELECT * FROM matches WHERE sport=? AND source<>'propline' AND home_goals IS NOT NULL ORDER BY date, id", (sport,)):
        m = dict(m)
        m["extra"] = json.loads(m["extra"])
        if "undated" not in m["extra"]:
            out.setdefault((m["league"], m["season"]), []).append(m)
    return out


def run_teams(sport, log=print):
    with db.connect() as con:
        games = league_games(con, sport)
    if sport != "fodbold":
        seasons, stats = sorted({s for _, s in games}), ["points"]
        plan = (seasons[:1], seasons[1:])
    else:
        full = sorted({s for _, s in games if any(k[1] == s and len(v) > 150 for k, v in games.items())})
        stats, plan = ["goals"], (full[-3:-2] or full[:1], full[-2:])
    for stat in stats:
        usable = {k: v for k, v in games.items() if sum(teams.value(m, stat) is not None for m in v) >= 80}
        have = sorted({s for _, s in usable if s in plan[0] + plan[1]})
        if len(have) < 2:
            log(f"[backtest] {sport} {stat}: for få sæsoner med data til en test")
            continue
        t0, t1 = [s for s in have if s in plan[0]] or have[:1], None
        t1 = [s for s in have if s not in t0]
        prm, reps = teams.backtest(usable, stat, t0, t1)
        with db.connect() as con:
            for name, rep in reps.items():
                save(con, f"hold:{sport}:{stat}:{name}", prm, rep)
                show(log, rep)


def run_players(log=print):
    with db.connect() as con:
        data = players.Data(con)
    seasons = sorted({r["season"] for r in data.rows})
    if len(seasons) < 2:
        raise Unavailable("For få sæsoner til backtest")
    for key in players.MARKETS:
        prm, rep = players.backtest(data, key, seasons[:1], seasons[1:])
        with db.connect() as con:
            save(con, f"spiller:{key}", prm, rep)
        show(log, rep)
        log(f"           {prm}")


def run_scorers(log=print):
    with db.connect() as con:
        seasons = [r[0] for r in con.execute("SELECT DISTINCT m.season FROM scorers s JOIN matches m ON m.id=s.match_id ORDER BY 1")]
        r = con.execute("SELECT params FROM backtests WHERE id='hold:fodbold:goals:total'").fetchone()
        if len(seasons) < 2 or not r:
            log("[backtest] målscorere: for få sæsoner med data til en test")
            return
        prm, rep = scorers.backtest(con, teams.Params(**json.loads(r[0])), seasons[:1], seasons[1:])
        save(con, f"spiller:{scorers.MARKET}", prm, rep)
    show(log, rep)


def run_cycling(log=print):
    with db.connect() as con:
        # Testen måler på den nyeste sæson med resultater. Løb fra før det giver historik og indstillinger.
        seasons = [r[0] for r in con.execute("SELECT season FROM matches WHERE sport='cykling' AND home_goals IS NOT NULL "
                                             "GROUP BY season HAVING COUNT(*)>=15 ORDER BY season")]
        if len(seasons) < 2:
            log("[backtest] cykling: for få sæsoner med data til en test")
            return
        prm, _, reports = cycling.backtest(con, seasons[-2:-1], seasons[-1:])
        for name, rep in reports.items():
            save(con, f"cykling:{name}", prm, rep)
    for rep in reports.values():
        show(log, rep)


def run(log=print):
    t = time.time()
    run_players(log)
    run_teams("nfl", log)
    run_teams("nba", log)
    run_teams("fodbold", log)
    run_scorers(log)
    run_cycling(log)
    log(f"[backtest] færdig på {time.time() - t:.0f} s")
