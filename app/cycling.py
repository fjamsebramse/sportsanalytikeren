"""Cykling, WorldTour: vinder, top 3 og top 10 i endagsløb og samlet klassement.

Hver rytter får en styrke ud fra sine placeringer før løbet. Rækkefølgen i mål følger en Plackett-Luce-model:
chancen for at blive nr. 1 er proportional med exp(styrke), derefter nr. 2 blandt de tilbageværende osv.
Sæsonen er for kort til at stå alene i foråret, så løb fra de seneste 400 dage tæller med, de nyeste mest.
"""
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import date

import numpy as np

from .stats import Unavailable, evaluate

MARKETS = {"vinder": ("Vinder løbet", 1), "top3": ("Slutter i top 3", 3), "top10": ("Slutter i top 10", 10)}
KINDS = {"dag": "Endagsløb", "etape": "Etapeløb, samlet"}
MIN_FIELD = .85       # så stor en del af det ventede felt skal stå på startlisten
WINDOW, SIMS = 400, 4000
HALF, OFF = (100, 200, 400), (0, .1, .2, .3, .4)
NAMES = ("Resultater i alle løb", "Resultater i samme slags løb", "Tidligere i samme løb", "Seneste måned")


@dataclass(frozen=True)
class Params:
    dag: tuple = (0., 0., 0., 0.)
    etape: tuple = (0., 0., 0., 0.)
    half_life: float = 150  # dage
    off_dag: float = 0      # risiko for styrt, sygdom eller en dårlig dag: rytteren er ude af kampen om top 10
    off_etape: float = 0


class Data:
    """Alle løb med startfelt. rank er None for ryttere, der udgik eller mangler en placering."""

    def __init__(self, con):
        self.names = dict(con.execute("SELECT rider_id, name FROM riders").fetchall())
        self.races, self.by_id = [], {}
        for m in con.execute("SELECT m.id, m.date, m.season, m.home, m.home_goals, m.extra, r.end_date, r.kind, r.series FROM matches m "
                             "JOIN races r ON r.id=m.id ORDER BY m.date, m.id"):
            r = dict(id=m["id"], start=m["date"], end=m["end_date"], season=m["season"], name=m["home"], kind=m["kind"],
                     series=m["series"], done=m["home_goals"] is not None, field={}, bib={})
            self.races.append(r)
            self.by_id[r["id"]] = r
        for x in con.execute("SELECT * FROM race_riders"):
            if x["race_id"] in self.by_id:
                self.by_id[x["race_id"]]["field"][x["rider_id"]] = x["rank"]
                self.by_id[x["race_id"]]["bib"][x["rider_id"]] = x["bib"]

    def history(self, race):
        """Afsluttede løb, der var slut, før dette begyndte."""
        t = date.fromisoformat(race["start"]).toordinal()
        out = [(t - date.fromisoformat(r["end"]).toordinal(), r) for r in self.races if r["done"] and r["end"] < race["start"]]
        return [(a, r) for a, r in out if a <= WINDOW]

    def expected_field(self, race):
        last = [r for r in self.races if r["series"] == race["series"] and r["done"] and r["end"] < race["start"]]
        if last:
            return len(last[-1]["field"])
        sizes = [len(r["field"]) for r in self.races if r["done"]]
        return float(np.median(sizes)) if sizes else 150


def points(rank):
    return 1 / (rank + 3) if rank else 0.


def features(race, history, half_life, noise=None):
    """(ryttere, x[runder, ryttere, 4], antal løb pr. rytter). noise[runder, løb] vægter løbene tilfældigt."""
    riders = sorted(race["field"])
    ages = np.array([a for a, _ in history], float)
    V = np.array([[points(r["field"].get(i)) for r in (r for _, r in history)] for i in riders]).reshape(len(riders), len(history))
    here = np.array([[i in r["field"] for _, r in history] for i in riders], float).reshape(V.shape)
    same = np.array([r["kind"] == race["kind"] for _, r in history], float)
    series = np.array([r["series"] == race["series"] for _, r in history], float)
    w = np.ones((1, len(history))) if noise is None else noise
    slow, fast = w * .5 ** (ages / half_life), w * .5 ** (ages / 30)
    mean = lambda q: (q @ V.T) / (q @ here.T + 1)
    f = [mean(slow), mean(slow * same), mean(w * series), mean(fast)]
    return riders, np.stack([np.log(.03 + v) - np.log(.03) for v in f], -1), here.sum(1).astype(int)


def simulate(strength, off, seed=7, sims=SIMS):
    """P(vinder, top 3, top 10) for hver rytter: Gumbel-støj giver præcis Plackett-Luce-rækkefølgen."""
    rng = np.random.default_rng(seed)
    g = strength + rng.gumbel(size=(sims, len(strength))) - 1e3 * (rng.random((sims, len(strength))) < off)
    order = np.argsort(-g, axis=1)[:, :10]
    return np.stack([np.bincount(order[:, :k].ravel(), minlength=len(strength)) / sims for k in (1, 3, 10)], -1)


def fit(cases, ridge=1.):
    """Vægte, der gør de faktiske top 10-rækkefølger mest sandsynlige (Newton). cases: [(x, placeringer)]"""
    def loglik(b):
        out = -ridge * b @ b / 2
        for x, rank in cases:
            s, left = x @ b, np.ones(len(x), bool)
            for i in sorted((i for i, r in enumerate(rank) if r and r <= 10), key=lambda i: rank[i]):
                top = s[left].max()
                out += s[i] - top - np.log(np.exp(s[left] - top).sum())
                left[i] = False
        return out
    b = np.zeros(4)
    now = loglik(b)
    for _ in range(25):
        g, H = -ridge * b, ridge * np.eye(4)
        for x, rank in cases:
            left = np.ones(len(x), bool)
            for i in sorted((i for i, r in enumerate(rank) if r and r <= 10), key=lambda i: rank[i]):
                p = np.exp(x[left] @ b - (x[left] @ b).max())
                p /= p.sum()
                m = p @ x[left]
                g += x[i] - m
                H += (x[left] * p[:, None]).T @ x[left] - np.outer(m, m)
                left[i] = False
        step = np.linalg.solve(H, g)
        while (new := loglik(b + step)) < now and abs(step).max() > 1e-6:
            step = step / 2  # fuldt skridt kan skyde over målet
        if abs(step).max() < 1e-5:
            break
        b, now = b + step, new
    return b


def complete(race):
    ranks = [r for r in race["field"].values() if r]
    return len({r for r in ranks if r <= 10}) >= 9 and len(ranks) >= 40


def predict(data, race, prm, rounds=0):
    """(ryttere, p[ryttere, 3], usikkerhed (lo, hi) eller None, x, antal løb)"""
    history = data.history(race)
    b = np.array(getattr(prm, race["kind"]))
    riders, x, n = features(race, history, prm.half_life)
    off = getattr(prm, "off_" + race["kind"])
    p, band = simulate(x[0] @ b, off), None
    if rounds:
        noise = np.random.default_rng(11).exponential(1, (rounds, len(history)))
        _, xs, _ = features(race, history, prm.half_life, noise)
        band = np.quantile(np.stack([simulate(v @ b, off, sims=1000) for v in xs]), (.1, .9), axis=0)
    return riders, p, band, x[0], n


def check(data, race):
    n, need = len(race["field"]), MIN_FIELD * data.expected_field(race)
    if n < need:
        raise Unavailable(f"Startlisten er ikke komplet endnu: {n} ryttere hos kilden, og der ventes omkring {round(need / MIN_FIELD)}. "
                          "Den kommer typisk få dage før start")
    if len(data.history(race)) < 10:
        raise Unavailable("For få tidligere løb i databasen")


def backtest(con, tune, test):
    data, ready = Data(con), {}
    for kind in KINDS:
        for hl in HALF:
            for r in data.races:
                h = data.history(r)
                if r["kind"] == kind and r["done"] and complete(r) and len(h) >= 10:
                    riders, x, _ = features(r, h, hl)
                    ready[r["id"], hl] = r, riders, x[0], [r["field"][i] for i in riders]

    def loss(b, off, cases):
        out = []
        for _, _, x, rank in cases:
            p = simulate(x @ b, off, sims=2000)[:, 2]
            out.append(np.mean((p - np.array([bool(r and r <= 10) for r in rank])) ** 2))
        return np.mean(out)
    pick = lambda hl, kind, seasons: [c for (i, h), c in ready.items() if h == hl and c[0]["kind"] == kind and c[0]["season"] in seasons]
    train = lambda hl, kind, seasons: fit([(x, k) for _, _, x, k in pick(hl, kind, seasons)])
    grid = {}
    for hl in HALF:
        for k in KINDS:
            b, cases = train(hl, k, tune), pick(hl, k, tune)
            grid[hl, k] = min((loss(b, off, cases), off) for off in OFF)
    best = min(HALF, key=lambda hl: sum(grid[hl, k][0] for k in KINDS))
    make = lambda seasons: Params(*([float(v) for v in train(best, k, seasons)] for k in KINDS), half_life=best,
                                  **{f"off_{k}": grid[best, k][1] for k in KINDS})
    old = make(tune)
    reports = {}
    for kind, label in KINDS.items():
        rows = []
        for race, riders, x, rank in pick(best, kind, test):
            p = simulate(x @ np.array(getattr(old, kind)), getattr(old, f"off_{kind}"))
            rows += [(race["id"], race["start"], *p[i], rank[i] or 999, len(riders)) for i in range(len(riders))]
        if not rows:
            continue
        for j, (key, (name, k)) in enumerate(MARKETS.items()):
            rep = evaluate([r[2 + j] for r in rows], [r[5] <= k for r in rows], [r[0] for r in rows],
                           {"lige chance til alle": [k / r[6] for r in rows]})
            reports[f"{key}:{kind}"] = rep | dict(label=f"{label}: {name.lower()}", group="Cykling, WorldTour",
                                                  start=min(r[1] for r in rows), end=max(r[1] for r in rows))
    # Til kommende løb læres vægtene af alle sæsoner. Testen ovenfor er lavet uden de nyeste.
    final = make(tune + test)
    return asdict(final), asdict(old), reports
