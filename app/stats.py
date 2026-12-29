"""Fælles beregninger: fordelinger, odds og måltal."""
import numpy as np


class Unavailable(Exception):
    """Der er ikke data nok til et ærligt estimat."""


def nb_tail(mu, a, b, line):
    """P(X > line) for en negativ binomial med varians (1+a)*mu + b*mu^2. Vektoriseret."""
    mu, line = np.broadcast_arrays(np.maximum(np.asarray(mu, float), 1e-6), np.asarray(line, float))
    size = np.clip(mu / np.maximum(a + b * mu, 1e-9), 1e-9, 1e7)
    q = mu / (size + mu)
    p = np.exp(-size * np.log1p(mu / size))
    cdf, top = p.copy(), np.floor(line)
    for k in range(1, int(top.max()) + 1):
        p = p * (size + k - 1) / k * q
        cdf = cdf + np.where(k <= top, p, 0)
    return np.clip(1 - cdf, 0, 1)


def nb_pmf(mu, a, n):
    size = min(mu / max(a, 1e-9), 1e7)
    q, p = mu / (size + mu), [np.exp(-size * np.log1p(mu / size))]
    for k in range(1, n):
        p.append(p[-1] * (size + k - 1) / k * q)
    return np.array(p)


def logloss(p, y):
    p = np.clip(p, 1e-4, 1 - 1e-4)
    return -(y * np.log(p) + (1 - y) * np.log(1 - p))


def devig(odds):
    """Fjern bookmakerens margin proportionalt."""
    if any(o is None or o <= 1 for o in odds):
        raise ValueError("Odds skal være over 1")
    raw = sum(1 / o for o in odds)
    return raw - 1, [1 / o / raw for o in odds]


def careful(odds):
    """Chancer uden margin, regnet på to måder. Den laveste gælder, for proportional fjernelse giver outsidere for høj chance."""
    _, even = devig(odds)
    if sum(1 / o for o in odds) <= 1:
        return even
    lo, hi = 1., 5.
    for _ in range(40):
        k = (lo + hi) / 2
        lo, hi = (k, hi) if sum(o ** -k for o in odds) > 1 else (lo, k)
    return [min(a, o ** -lo) for a, o in zip(even, odds)]


def american(x):
    return None if x is None else 1 + (x / 100 if x > 0 else 100 / -x)


def calibration(p, y, edges=(0, .1, .2, .3, .4, .5, .6, .7, .8, .9, 1.01)):
    out = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        m = (p >= lo) & (p < hi)
        n, k = int(m.sum()), float(y[m].sum())
        if n < 10:
            continue
        z, f = 1.96, k / n  # Wilson-interval, 95 %
        mid = (f + z * z / 2 / n) / (1 + z * z / n)
        half = z * np.sqrt(f * (1 - f) / n + z * z / 4 / n / n) / (1 + z * z / n)
        out.append(dict(n=n, hits=int(k), predicted=float(p[m].mean()), actual=f,
                        ci=[max(0., float(mid - half)), min(1., float(mid + half))]))
    return out


def evaluate(p, y, cluster, baselines):
    """Brier score mod sammenligninger. Usikkerhed ved gentagen udtrækning af hele kampe."""
    p, y = np.asarray(p, float), np.asarray(y, float)
    ids, inv = np.unique(np.asarray(cluster), return_inverse=True)
    boots = np.random.default_rng(1).multinomial(len(ids), np.full(len(ids), 1 / len(ids)), 1000)
    count, brier = np.bincount(inv), (p - y) ** 2
    bins = calibration(p, y)
    res = dict(n=len(y), matches=len(ids), hit_rate=float(y.mean()), mean_p=float(p.mean()), brier=float(brier.mean()),
               logloss=float(logloss(p, y).mean()), bins=bins, baselines={},
               ece=sum(b["n"] * abs(b["predicted"] - b["actual"]) for b in bins) / max(sum(b["n"] for b in bins), 1))
    for name, q in baselines.items():
        q = np.asarray(q, float)
        ok = ~np.isnan(q)
        if ok.sum() < 50:
            continue
        other = (q - y) ** 2
        d = np.bincount(inv, np.where(ok, other - brier, 0), len(ids))
        c = np.bincount(inv, ok, len(ids))
        ci = np.quantile(boots @ d / (boots @ c), (.025, .975))
        res["baselines"][name] = dict(brier=float(other[ok].mean()), model=float(brier[ok].mean()), n=int(ok.sum()),
                                      gain=float(1 - brier[ok].mean() / other[ok].mean()), ci=[float(x) for x in ci])
    return res


def confidence(n, width, warnings, few, many):
    if n < few or width > .3 or warnings:
        return "lav"
    return "høj" if n >= many and width <= .15 else "middel"
