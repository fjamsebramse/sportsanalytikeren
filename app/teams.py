"""Holdmarkeder for fodbold og NFL. Styrken måles KUN på den aktuelle sæsons kampe.

Hvert hold får et angrebs- og et forsvarstal i forhold til ligaens gennemsnit, justeret for
modstandernes styrke og trukket mod gennemsnittet (k kampe). Fodbold: (over)spredt Poisson.
NFL: normalfordelt pointforskel og pointsum.
"""
import math
from dataclasses import asdict, dataclass, replace
from datetime import date

import numpy as np

from .stats import Unavailable, devig, evaluate, logloss, nb_pmf

STAT_LABEL = {"goals": "mål", "points": "point"}
GROUP = {"nfl": "NFL, hold", "nba": "NBA, hold", "fodbold": "Fodbold, hold"}


@dataclass(frozen=True)
class Params:
    k: float = 5           # kampe, hvert hold trækkes mod gennemsnittet
    half_life: float = 30  # kampe
    sd_margin: float = 13
    sd_total: float = 13
    margin: float = 1      # udslag på holdenes forskel. Over 1: modellen var for forsigtig med favoritter
    level: float = 1       # udslag på kampens sum. Under 1: modellen var for skråsikker om antal mål eller point


def value(m, stat):
    return (m["home_goals"], m["away_goals"]) if m["home_goals"] is not None else None


def max_missing(played):
    """Så mange resultater må mangle: en NBA-spilledag alene kan have 15 kampe, som kilden endnu ikke har."""
    return max(10, .08 * played)


def adjust(mh, ma, avg, hf, af, prm):
    """Justér forskel og sum i forhold til en kamp mellem to gennemsnitlige hold."""
    total, diff = avg * (hf + af), avg * (hf - af)
    t, d = total + prm.level * (mh + ma - total), diff + prm.margin * (mh - ma - diff)
    return np.maximum((t + d) / 2, .1 * avg), np.maximum((t - d) / 2, .1 * avg)


class Ratings:
    def __init__(self, games, stat, params, noise=None):
        """games: spillede kampe i sæsonen før den vurderede dato, ældste først."""
        g = [(m["home"], m["away"], *value(m, stat)) for m in games if value(m, stat) is not None]
        self.n, self.prm = {}, params
        for h, a, *_ in g:
            for t in (h, a):
                self.n[t] = self.n.get(t, 0) + 1
        self.games = len(g)
        if not g:
            return
        names = {t: i for i, t in enumerate(self.n)}
        H, A = np.array([names[x[0]] for x in g]), np.array([names[x[1]] for x in g])
        yh, ya = np.array([x[2] for x in g], float), np.array([x[3] for x in g], float)
        per_round = len(names) / 2
        w = .5 ** ((len(g) - 1 - np.arange(len(g))) / per_round / params.half_life)
        if noise is not None:
            w = w * noise
        W = w.sum()
        th, ta = (w * yh).sum(), (w * ya).sum()
        avg = max((th + ta) / (2 * W), 1e-6)
        pad = 30 * avg  # hjemmefordel trækkes mod ingen fordel, svarende til 30 kampe
        hf, af = (th + pad) / (W * avg + pad), (ta + pad) / (W * avg + pad)
        N = len(names)
        att, dfn, k = np.ones(N), np.ones(N), params.k * avg
        add = lambda ix, v: np.bincount(ix, v, N)
        for _ in range(12):
            att = (add(H, w * yh) + add(A, w * ya) + k) / (add(H, w * avg * hf * dfn[A]) + add(A, w * avg * af * dfn[H]) + k)
            dfn = (add(A, w * yh) + add(H, w * ya) + k) / (add(A, w * avg * hf * att[H]) + add(H, w * avg * af * att[A]) + k)
        self.names, self.att, self.dfn, self.avg, self.hf, self.af = names, att, dfn, avg, hf, af
        mu = np.concatenate([avg * hf * att[H] * dfn[A], avg * af * att[A] * dfn[H]])
        y = np.concatenate([yh, ya])
        self.over = float(np.clip((((y - mu) ** 2) / np.maximum(mu, .1)).mean() - 1, 0, 1.5))

    def bootstrap(self, games, stat, params, home, away, noise):
        """Forventede tal for hver række vægte i `noise`. Samme beregning som ovenfor, men samlet for alle rækker."""
        g = [(self.names[m["home"]], self.names[m["away"]], *value(m, stat)) for m in games if value(m, stat) is not None]
        H, A, yh, ya = (np.array(c) for c in zip(*g))
        N, k0 = len(self.names), params.k
        w = noise * .5 ** ((len(g) - 1 - np.arange(len(g))) / (N / 2) / params.half_life)
        IH, IA = np.eye(N)[H], np.eye(N)[A]
        W, th, ta = w.sum(1, keepdims=True), (w * yh).sum(1, keepdims=True), (w * ya).sum(1, keepdims=True)
        avg = np.maximum((th + ta) / (2 * W), 1e-6)
        hf, af = (th + 30 * avg) / (W * avg + 30 * avg), (ta + 30 * avg) / (W * avg + 30 * avg)
        att, dfn, k = np.ones((len(w), N)), np.ones((len(w), N)), k0 * avg
        wh, wa = w * avg * hf, w * avg * af
        up_att, up_dfn = (w * yh) @ IH + (w * ya) @ IA + k, (w * yh) @ IA + (w * ya) @ IH + k
        for _ in range(12):
            att = up_att / ((wh * dfn[:, A]) @ IH + (wa * dfn[:, H]) @ IA + k)
            dfn = up_dfn / ((wh * att[:, H]) @ IA + (wa * att[:, A]) @ IH + k)
        h, a = self.names[home], self.names[away]
        avg, hf, af = avg[:, 0], hf[:, 0], af[:, 0]
        return zip(*adjust(avg * hf * att[:, h] * dfn[:, a], avg * af * att[:, a] * dfn[:, h], avg, hf, af, params))

    def expected(self, home, away):
        h, a = self.names[home], self.names[away]
        mh, ma = adjust(self.avg * self.hf * self.att[h] * self.dfn[a], self.avg * self.af * self.att[a] * self.dfn[h], self.avg, self.hf, self.af, self.prm)
        return float(mh), float(ma)


def cdf(z):
    return .5 * (1 + math.erf(z / math.sqrt(2)))


def probabilities(stat, mh, ma, over, prm, market, line):
    """Sandsynlighed pr. valgmulighed. market: vinder | total | handicap | hjemme | ude"""
    if stat == "points":
        if market == "vinder":
            p = cdf((mh - ma) / prm.sd_margin)
            return {"home": p, "away": 1 - p}
        if market == "handicap":
            p = cdf((mh - ma + line) / prm.sd_margin)
            return {"home": p, "away": 1 - p}
        sd = prm.sd_total if market == "total" else math.sqrt(prm.sd_margin ** 2 + prm.sd_total ** 2) / 2
        p = 1 - cdf((line - {"total": mh + ma, "hjemme": mh, "ude": ma}[market]) / sd)
        return {"over": p, "under": 1 - p}
    n = 14
    ph, pa = nb_pmf(mh, over, n), nb_pmf(ma, over, n)
    if market in ("hjemme", "ude"):
        q, x = (ph if market == "hjemme" else pa), np.arange(n)
        over, under = q[x > line].sum(), q[x < line].sum()
        return {"over": float(over / (over + under)), "under": float(under / (over + under))}
    J = np.outer(ph, pa) / (ph.sum() * pa.sum())
    i, j = np.indices(J.shape)
    if market == "vinder":
        return {"home": float(J[i > j].sum()), "draw": float(J[i == j].sum()), "away": float(J[i < j].sum())}
    diff = i - j + line if market == "handicap" else i + j - line
    win, lose = J[diff > 0].sum(), J[diff < 0].sum()  # hele linjer: uafgjort linje giver pengene tilbage
    p = float(win / (win + lose))
    return {"home": p, "away": 1 - p} if market == "handicap" else {"over": p, "under": 1 - p}


def check(games, stat, home, away, day, scheduled_missing=0):
    r = {t: sum(1 for m in games if t in (m["home"], m["away"]) and value(m, stat) is not None) for t in (home, away)}
    if min(r.values()) < 4:
        t = min(r, key=r.get)
        raise Unavailable(f"{t} har kun {r[t]} kendte kampe med {STAT_LABEL[stat]} i denne sæson")
    last = max(m["date"] for m in games)
    gap = (date.fromisoformat(day) - date.fromisoformat(last)).days
    if scheduled_missing > max_missing(len(games)) or gap > 100:  # vinterpausen er op til 11 uger
        raise Unavailable(f"Sæsonens resultater er forældede: nyeste kendte resultat er fra {last}, og "
                          f"{scheduled_missing} spillede kampe mangler")
    return min(r.values())


def backtest(leagues, stat, tune_seasons, test_seasons, min_games=5):
    """leagues: {(liga, sæson): kampe}. Vælger k og halveringstid på tune, måler på test."""
    def run(prm, seasons):
        out = []
        for (league, season), games in leagues.items():
            if season not in seasons:
                continue
            played = [m for m in games if value(m, stat) is not None]
            for day in sorted({m["date"] for m in played}):
                past = [m for m in played if m["date"] < day]
                if len(past) < 20:
                    continue
                R = Ratings(past, stat, prm)
                for m in (m for m in played if m["date"] == day):
                    if min(R.n.get(m["home"], 0), R.n.get(m["away"], 0)) >= min_games:
                        out.append((m, *R.expected(m["home"], m["away"]), R.over, past))
        return out

    def loss(res):
        d = np.array([(v[0] - mh, v[1] - ma, mh, ma) for m, mh, ma, _, _ in res for v in [value(m, stat)]])
        return float(((d[:, :2] ** 2) / np.maximum(d[:, 2:], .1)).mean())
    best = min((Params(k=k, half_life=h) for k in (2, 4, 7, 12) for h in (12, 40)),
               key=lambda p: loss(run(p, tune_seasons)))
    # Hældningen mellem forventet og faktisk forskel og sum på den ældste sæson. 1 betyder, at udslagene allerede passer.
    t = np.array([(h - a, mh - ma, h + a, mh + ma) for m, mh, ma, _, _ in run(best, tune_seasons) for h, a in [value(m, stat)]])
    slope = lambda y, x: float(np.cov(x, y)[0, 1] / max(np.var(x, ddof=1), 1e-9))
    best = replace(best, margin=float(np.clip(slope(t[:, 0], t[:, 1]), .7, 1.5)), level=float(np.clip(slope(t[:, 2], t[:, 3]), 0, 1.2)))
    if stat == "points":
        t = [(*value(m, stat), mh, ma) for m, mh, ma, _, _ in run(best, tune_seasons)]
        best = replace(best, sd_margin=float(np.sqrt(np.mean([(h - a - mh + ma) ** 2 for h, a, mh, ma in t]))),
                       sd_total=float(np.sqrt(np.mean([(h + a - mh - ma) ** 2 for h, a, mh, ma in t]))))
    res = run(best, test_seasons)
    ids, reports = [r[0]["id"] for r in res], {}
    group = GROUP[res[0][0]["sport"]]

    def add(key, label, p, y, base, market=None):
        b = {"ligaens hyppighed": base}
        if market is not None:
            b["bookmaker (lukkeodds)" if stat == "points" else "bookmaker"] = market
        reports[key] = evaluate(p, y, ids, b) | dict(label=label, group=group, start=min(r[0]["date"] for r in res),
                                                     end=max(r[0]["date"] for r in res))
    if stat in ("goals", "points"):
        from .stats import american
        p = [probabilities(stat, mh, ma, o, best, "vinder", None)["home"] for _, mh, ma, o, _ in res]
        y = [m["home_goals"] > m["away_goals"] for m, *_ in res]
        base = [np.mean([x["home_goals"] > x["away_goals"] for x in past]) for *_, past in res]
        mkt = []
        for m, *_ in res:
            x = m["extra"]
            o = (american(x.get("home_moneyline")), american(x.get("away_moneyline"))) if stat == "points" else \
                x.get("odds", {}).get("1x2", (None,))
            mkt.append(devig(o)[1][0] if all(o) else np.nan)
        add("vinder", "Hjemmesejr", p, y, base, mkt)
    totals = {id(past): np.median([sum(value(x, stat)) for x in past]) for *_, past in res}
    lines = [2.5 if stat == "goals" else math.floor(totals[id(past)]) + .5 for *_, past in res]
    p = [probabilities(stat, mh, ma, o, best, "total", ln)["over"] for (_, mh, ma, o, _), ln in zip(res, lines)]
    y = [sum(value(m, stat)) > ln for (m, *_), ln in zip(res, lines)]
    base = [np.mean([sum(value(x, stat)) > ln for x in past]) for (*_, past), ln in zip(res, lines)]
    name = "Over 2,5 mål" if stat == "goals" else f"Over/under {STAT_LABEL[stat]} i kampen"
    add("total", name, p, y, base)
    return asdict(best), reports
