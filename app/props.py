"""Kort og assists pr. spiller i fodbold, hvis spilleren kommer på banen.

Spillerens hyppighed pr. 90 minutter i sæsonen trækkes mod et gennemsnit for positionen, og justeres for
modstanderen, hjemme/ude og spillerens normale spilletid. Bookmakernes spil går normalt tilbage, hvis spilleren ikke er med.
"""
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass

import numpy as np

from .stats import evaluate, logloss

MARKETS = {"kort": ("cards", "Kort (gult eller rødt)"), "assist": ("assists", "Assists")}
LAST = 5       # spilleren skal have været på banen i en af holdets seneste kampe
MIN_GAMES = 3  # kampe på banen, før en spiller vurderes


@dataclass(frozen=True)
class Params:
    k: float = 8     # 90-minutters kampe med positionens gennemsnit
    k_opp: float = 8  # kampe med en gennemsnitlig modstander


def group(pos):
    p = (pos or "").upper().split("-")[0]
    if p in ("", "SUB"):
        return ""
    return "G" if p in ("G", "GK") else "F" if p in ("F", "CF", "ST", "S", "W", "LW", "RW", "LF", "RF", "AM", "RCF", "LCF") else "D" if "B" in p or p.endswith("D") or p == "SW" else "M"


def sides(events, lines):
    """{(liga, holdforkortelse): holdnavn}. Kilden skriver kun forkortelsen ud for spilleren."""
    seen = defaultdict(Counter)
    for e in events:
        for a in {r["abbr"] for r in lines.get(e["id"], [])}:
            seen[e["league"], a].update((e["home"], e["away"]))
    out = {}
    for key, c in seen.items():
        top = c.most_common(2)
        if len(top) == 1 or top[0][1] > top[1][1]:
            out[key] = top[0][0]
    return out


class Season:
    """Alt, der er set til og med den seneste kamp. add() lægger en kamp til, features() bruger kun det, der allerede er lagt til."""

    def __init__(self, stat, team_of):
        self.stat, self.team_of = stat, team_of
        self.pos = defaultdict(lambda: [0., 0.])      # (liga, position): hændelser, 90'ere
        self.own = defaultdict(lambda: [0., 0.])      # spiller
        self.minutes, self.games = defaultdict(list), defaultdict(list)
        self.home = defaultdict(lambda: [0., 0.])     # (liga, hjemme)
        self.opp = defaultdict(lambda: [0., 0.])      # (liga, modstander): hændelser imod mod det normale, kampe
        self.where, self.name, self.role, self.last = {}, {}, {}, {}
        self.matches = Counter()

    def base(self, league, role):
        ev, n = self.pos[league, "alle"]
        flat = (ev + 1) / (n + 1 / .12)
        ev, n = self.pos[league, role]
        return flat if not role else (ev + 40 * flat) / (n + 40)

    def features(self, league, player, opponent, home):
        role = self.role.get(player, "")
        ev, n = self.own[player]
        h, hn = self.home[league, home]
        all_ev, all_n = self.pos[league, "alle"]
        side = (h + 300 * .12) / max(all_ev / max(all_n, 1) * hn + 300 * .12, 1e-9)
        ratio, m = self.opp[league, opponent]
        mins = self.minutes[player][-8:]
        return self.base(league, role), ev, n, ratio, m, side, (sum(mins) + 60) / (len(mins) + 1) / 90, self.base(league, "")

    def add(self, e, rows):
        league, against, norm = e["league"], Counter(), Counter()
        for r in rows:
            team = self.team_of.get((league, r["abbr"]))
            if team not in (e["home"], e["away"]):
                continue
            other = e["away"] if team == e["home"] else e["home"]
            y, n, p = float(r[self.stat]), r["minutes"] / 90, r["player"]
            role = group(r["pos"]) or self.role.get(p, "")
            against[other] += y
            norm[other] += n * self.base(league, role)
            for t, k in ((self.pos, (league, "alle")), (self.own, p), (self.home, (league, team == e["home"])), *([(self.pos, (league, role))] if role else [])):
                t[k][0] += y
                t[k][1] += n
            self.minutes[p].append(r["minutes"])
            self.games[p].append(y)
            self.where[p], self.name[p], self.role[p], self.last[p] = (league, team), r["name"], role, e["start"][:10]
        for t in norm:
            self.opp[league, t][0] += against[t] / max(norm[t], .1)
            self.opp[league, t][1] += 1
        self.matches[league] += 1


def chance(f, prm):
    base, ev, n, ratio, m, side, mins, _ = np.asarray(f, float).T
    return 1 - np.exp(-(prm.k * base + ev) / (prm.k + n) * (prm.k_opp + ratio) / (prm.k_opp + m) * side * mins)


def spread(f, prm, rounds=400):
    """80 %-interval: usikkerheden om spillerens egen hyppighed og modstanderen."""
    base, ev, n, ratio, m, side, mins, _ = np.asarray(f, float).T
    rng = np.random.default_rng(7)
    own = rng.gamma(prm.k * base + ev, 1 / (prm.k + n), (rounds, len(base)))
    opp = rng.gamma(prm.k_opp + ratio, 1 / (prm.k_opp + m), (rounds, len(base)))
    return np.quantile(1 - np.exp(-own * opp * side * mins), (.1, .9), axis=0)


def backtest(events, lines, market):
    """Indstillinger vælges på første halvdel af sæsonen og måles på anden. Hver kamp vurderes kun ud fra tidligere kampe."""
    stat, title = MARKETS[market]
    s, F, y, ids, day, own = Season(stat, sides(events, lines)), [], [], [], [], []
    for e in events:
        rows = lines.get(e["id"], [])
        if s.matches[e["league"]] >= 30:
            for r in rows:
                team, p = s.team_of.get((e["league"], r["abbr"])), r["player"]
                if team in (e["home"], e["away"]) and len(s.games[p]) >= MIN_GAMES:
                    F.append(s.features(e["league"], p, e["away"] if team == e["home"] else e["home"], team == e["home"]))
                    y.append(float(r[stat] > 0))
                    ids.append(e["id"])
                    day.append(e["start"])
                    own.append(np.mean(np.array(s.games[p]) > 0))
        s.add(e, rows)
    F, y, ids, day, own = np.array(F), np.array(y), np.array(ids), np.array(day), np.array(own)
    if len(y) < 2000:
        return None, None
    old = day < day[len(y) // 2]  # kampene er i tidsorden; en kampdag deles ikke
    grid = [Params(k, o) for k in (3, 5, 8, 12, 20, 35, 60) for o in (4, 8, 16, 40, 1000)]
    prm = min(grid, key=lambda g: logloss(chance(F[old], g), y[old]).mean())
    new = ~old
    flat = 1 - np.exp(-F[new, 7] * F[new, 6])
    rep = evaluate(chance(F[new], prm), y[new], ids[new], {"ligaens gennemsnit": flat, "spillerens eget gennemsnit": own[new]})
    rep.update(group="Fodbold, spillere", label=f"{'Får kort' if market == 'kort' else 'Laver assist'}, hvis spilleren er på banen", line=.5, start=str(day[new].min())[:10], end=str(day[new].max())[:10])
    return asdict(prm), rep
