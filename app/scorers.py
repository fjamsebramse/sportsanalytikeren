"""Målscorere i fodbold: spillerens andel af holdets mål i sæsonen gange holdets forventede mål i kampen.

Kilderne har ingen opstillinger. Sandsynligheden gælder derfor uanset, om spilleren kommer på banen.
"""
import functools
import json
import re
import unicodedata
from collections import defaultdict
from dataclasses import asdict, dataclass, replace

import numpy as np

from . import teams
from .stats import Unavailable, evaluate, logloss

MARKET = "maal"
LABEL = "Antal mål"
MIN_SHARE = .8  # så stor en del af holdets mål skal have kendt målscorer


@dataclass(frozen=True)
class Params:
    a: float = 0           # mål lagt til spilleren
    b: float = 5           # mål lagt til holdet; trækker små stikprøver mod a/b
    half_life: float = 12  # holdets kampe
    c0: float = 0          # kalibrering på log-odds: c0 + c1 * logit(p)
    c1: float = 1


# ---------- Navne ----------
@functools.lru_cache(20000)
def fold(s):
    s = s.lower().translate(str.maketrans({"ø": "o", "æ": "ae", "ı": "i", "ł": "l", "đ": "d", "ß": "ss", "ð": "d"}))
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    return " ".join(re.findall(r"[a-z0-9]+", s))


def same(short, full):
    """Er `short` ("Haaland", "E. Haaland") en kortere skrivemåde af `full` ("Erling Haaland")?"""
    a, b = fold(short).split(), fold(full).split()
    if not a or len(a) > len(b) or a == b:
        return a == b
    if len(a) == 1:
        return a[0] in (b[-1], b[0]) if len(b) > 1 else False
    return a[-1] == b[-1] and (b[0].startswith(a[0]) if len(a[0]) == 1 else set(a) <= set(b))


def canonical(names):
    """{skrivemåde: fælles navn} for ét hold i én sæson. Er en kort form tvetydig, holdes den for sig."""
    out = {}
    for n in names:
        fits = {fold(m): m for m in names if fold(m) != fold(n) and same(n, m)}
        longest = [m for m in fits.values() if not any(same(m, o) and fold(m) != fold(o) for o in fits.values())]
        out[n] = longest[0] if len(longest) == 1 else n
    first = {}
    return {n: first.setdefault(fold(v), v) for n, v in out.items()}


# ---------- Data ----------
class Data:
    """Holdenes kampe i sæsonen med målscorere. En kamp uden komplet målliste tælles ikke med i andelen."""

    def __init__(self, con, league=None):
        rows = defaultdict(list)
        for r in con.execute("SELECT s.* FROM scorers s JOIN matches m ON m.id=s.match_id WHERE ? IS NULL OR m.league=?",
                             (league, league)):
            rows[r["match_id"], r["team"]].append(r)
        self.games, spelled = defaultdict(list), defaultdict(set)
        for m in con.execute("SELECT * FROM matches WHERE sport='fodbold' AND source<>'propline' AND home_goals IS NOT NULL AND (? IS NULL OR league=?) "
                             "ORDER BY date, id", (league, league)):
            if "undated" in m["extra"]:
                continue
            for team, opp, n in ((m["home"], m["away"], m["home_goals"]), (m["away"], m["home"], m["away_goals"])):
                got = rows.get((m["id"], team), [])
                key = m["league"], m["season"], team
                self.games[key].append(dict(id=m["id"], date=m["date"], opponent=opp, home=team == m["home"], n=n,
                                            known=sum(r["goals"] for r in got) == n,
                                            by={r["name"]: r["goals"] for r in got if r["name"]}))
                spelled[key] |= {r["name"] for r in got if r["name"]}
        for key, gs in self.games.items():
            to = canonical(sorted(spelled[key]))
            for g in gs:
                by = defaultdict(int)
                for n, v in g["by"].items():
                    by[to[n]] += v
                g["by"] = dict(by)


def player_id(league, team, name):
    return f"fb|{league}|{team}|{name}"


def coverage(games):
    total = sum(g["n"] for g in games)
    return sum(g["n"] for g in games if g["known"]) / total if total else 0


def shares(games, prm, noise=None):
    """{spiller: andel af holdets mål}. noise (runder, kampe) giver én andel pr. runde."""
    known = [g["known"] for g in games]
    w = .5 ** ((len(games) - 1 - np.arange(len(games))) / prm.half_life) * known
    w = (np.ones((1, len(games))) if noise is None else noise) * w
    total = w @ np.array([g["n"] for g in games], float) + prm.b
    names = sorted({n for g in games if g["known"] for n in g["by"]})
    return {n: (w @ np.array([g["by"].get(n, 0) for g in games], float) + prm.a) / total for n in names}


def rate(mu, share, prm):
    """Spillerens forventede mål. Kalibreringen er fundet på chancen for mindst ét mål."""
    p = 1 - np.exp(-np.maximum(mu * share, 1e-5))
    z = prm.c0 + prm.c1 * np.log(p / (1 - p))
    return np.log1p(np.exp(z))  # = -log(1 - p)


def chance(mu, line):
    """P(flere mål end grænsen), Poisson."""
    term, under = np.exp(-mu), np.exp(-mu)
    for k in range(1, int(line) + 1):
        term = term * mu / k
        under = under + term
    return 1 - under


def squad(data, league, season, team):
    """Holdets målscorere i sæsonen, uden dem, der siden har scoret for et andet hold i ligaen."""
    games = data.games.get((league, season, team), [])
    last = {fold(n): g["date"] for g in games for n in g["by"]}
    for (l, s, t), gs in data.games.items():
        if (l, s) == (league, season) and t != team:
            for g in gs:
                for n in g["by"]:
                    k = fold(n)
                    if len(k.split()) > 1 and len(k.split()[0]) > 1 and last.get(k, "9") < g["date"]:
                        last.pop(k)
    return [n for n in {n for g in games for n in g["by"]} if fold(n) in last]


def usable(games):
    known = sum(g["known"] for g in games)
    if known < 5 or coverage(games) < MIN_SHARE:
        raise Unavailable(f"Kun {coverage(games):.0%} af holdets mål har kendt målscorer hos kilden".replace("%", " %"))
    return known


# ---------- Test ----------
def backtest(con, team_params, tune, test):
    data, cases = Data(con), []
    leagues = defaultdict(list)
    for m in con.execute("SELECT * FROM matches WHERE sport='fodbold' AND source<>'propline' AND home_goals IS NOT NULL ORDER BY date, id"):
        if "undated" not in m["extra"]:
            leagues[m["league"], m["season"]].append(dict(m) | dict(extra=json.loads(m["extra"])))
    for (league, season), ms in leagues.items():
        if season not in tune + test:
            continue
        for day in sorted({m["date"] for m in ms}):
            past = [m for m in ms if m["date"] < day]
            if len(past) < 20:
                continue
            R = teams.Ratings(past, "goals", team_params)
            for m in (m for m in ms if m["date"] == day):
                if min(R.n.get(m["home"], 0), R.n.get(m["away"], 0)) < 5:
                    continue
                for t, mu in zip((m["home"], m["away"]), R.expected(m["home"], m["away"])):
                    gs = data.games[league, season, t]
                    before, now = [g for g in gs if g["date"] < day], next(g for g in gs if g["id"] == m["id"])
                    if now["known"] and coverage(before) >= MIN_SHARE:
                        cases.append((season, day, m["id"], mu, before, now, league))

    def run(prm, seasons):
        out = []
        for season, day, mid, mu, before, now, league in cases:
            if season in seasons:
                kn = [g for g in before if g["known"]]
                for n, s in shares(before, prm).items():
                    out.append((float(chance(rate(mu, s[0], prm), 0)), now["by"].get(n, 0) > 0,
                                sum(g["by"].get(n, 0) > 0 for g in kn) / len(kn), mid, day, league))
        return out
    loss = lambda rs: logloss(np.array([r[0] for r in rs]), np.array([r[1] for r in rs], float)).mean()
    grid = [Params(a, b, h) for a in (0, .2, .4, .7, 1) for b in (4, 8, 12, 18, 25) for h in (12, 40, 200)]
    best = min(grid, key=lambda p: loss(run(p, tune)))
    old = run(best, tune)
    p, y = np.array([r[0] for r in old]), np.array([r[1] for r in old], float)
    X, c = np.column_stack([np.ones(len(p)), np.log(p / (1 - p))]), np.array([0., 1.])
    for _ in range(20):  # logistisk regression
        q = 1 / (1 + np.exp(-X @ c))
        c = c + np.linalg.solve((X.T * (q * (1 - q))) @ X, X.T @ (y - q))
    best, base = replace(best, c0=float(c[0]), c1=float(c[1])), y.mean()
    res = run(best, test)
    rep = evaluate([r[0] for r in res], [r[1] for r in res], [r[3] for r in res],
                   {"spillerens hyppighed": [r[2] for r in res], "gennemsnitlig målscorer": [base] * len(res)})
    return asdict(best), rep | dict(label="Spilleren scorer mindst ét mål", group="Fodbold, målscorere",
                                    start=min(r[4] for r in res), end=max(r[4] for r in res))
