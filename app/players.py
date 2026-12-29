"""NFL-spillermarkeder. Kun spillerens kampe i DEN AKTUELLE SÆSON driver estimatet.

    forventet volumen  = forsøg/løb/targets pr. kamp, nyeste kampe vægter mest,
                         trukket mod det normale for positionen ved samme spilletid (snaps)
    effektivitet       = yards, greb eller touchdowns pr. volumen, trukket mod positionen
    modstander         = hvad forsvaret tillader positionen i forhold til ligaen
    kampforløb         = markedets forventede holdpoint og favoritværdighed mod holdets normale
    fordeling          = negativ binomial med varians (1+a)*middel + b*middel^2

Beregningen er vektoriseret: samme kode bruges til én vurdering, backtest og usikkerhed.
"""
import json
from bisect import bisect_left
from dataclasses import asdict, dataclass, replace

import numpy as np

from .stats import Unavailable, nb_tail

G = 22  # flest kampe pr. sæson inkl. slutspil


@dataclass(frozen=True)
class Market:
    label: str
    stat: str
    volume: tuple
    positions: tuple
    min_volume: float
    unit: str

    @property
    def counts_volume(self):
        return self.volume == (self.stat,)


ANY, REC = ("RB", "WR", "TE"), ("RB", "WR", "TE")
MARKETS = {
    "passing_yards": Market("Passing yards", "passing_yards", ("attempts",), ("QB",), 15, "yards"),
    "passing_tds": Market("Passing touchdowns", "passing_tds", ("attempts",), ("QB",), 15, "touchdowns"),
    "attempts": Market("Passing attempts", "attempts", ("attempts",), ("QB",), 15, "forsøg"),
    "rushing_yards": Market("Rushing yards", "rushing_yards", ("carries",), ("RB", "QB"), 4, "yards"),
    "carries": Market("Rushing attempts", "carries", ("carries",), ("RB", "QB"), 4, "løb"),
    "receiving_yards": Market("Receiving yards", "receiving_yards", ("targets",), REC, 3, "yards"),
    "receptions": Market("Receptions", "receptions", ("targets",), REC, 3, "greb"),
    "targets": Market("Targets", "targets", ("targets",), REC, 3, "targets"),
    "tds": Market("Touchdowns (løb + greb)", "tds", ("carries", "targets"), ANY, 4, "touchdowns"),
}


@dataclass(frozen=True)
class Params:
    half_life: float = 6     # kampe
    k_vol: float = 1         # styrken af positionens normale volumen, i kampe
    k_eff: float = 60        # do. for effektivitet, i forsøg/løb/targets
    k_opp: float = 8         # do. for modstander, i kampe
    script: float = .25      # hvor meget forventede holdpoint slår igennem
    spread: float = 0        # hvor meget favoritværdighed slår igennem (pr. 7 point)
    a: float = 0
    b: float = .1


GRID = dict(half_life=(3, 6, 12, 40), k_vol=(.5, 1, 2, 4), k_eff=(20, 60, 150, 400), k_opp=(4, 8, 16, 40),
            script=(0, .25, .5, .8), spread=(-.06, -.03, 0, .03, .06, .1), b=(0, .03, .06, .1, .16, .25, .4))
GRID_A = {"yards": (0, 3, 6, 10, 15, 22, 30, 45), "": (0, .15, .3, .6)}


class Data:
    """Alle spillerkampe i hukommelsen med opslag, der kun ser bagud i samme sæson."""

    def __init__(self, con):
        self.rows = [dict(r) for r in con.execute("SELECT * FROM player_games ORDER BY date, match_id")]
        self.matches = {}
        self.team_lines = {}
        for m in con.execute("SELECT * FROM matches WHERE sport='nfl' ORDER BY date"):
            m = dict(m)
            x = json.loads(m["extra"])
            m["extra"] = x
            self.matches[m["id"]] = m
            s, t = x.get("spread_line"), x.get("total_line")
            for team, sign in ((m["home"], 1), (m["away"], -1)):
                line = (t / 2 + sign * s / 2, sign * s) if s is not None and t is not None else None
                m.setdefault("lines", {})[team] = line
                if line:
                    self.team_lines.setdefault((m["season"], team), []).append((m["date"], *line))
        self.by_player = {}
        for r in self.rows:
            self.by_player.setdefault((r["season"], r["player_id"]), []).append(r)
        self._market = {}

    def market(self, key):
        if key in self._market:
            return self._market[key]
        mk = MARKETS[key]
        pos, defence = {}, {}
        for r in self.rows:
            if r["pos"] not in mk.positions:
                continue
            v = sum(r[c] for c in mk.volume)
            pos.setdefault((r["season"], r["pos"]), []).append((r["date"], v, r[mk.stat], r["snap"] or 0))
            d = defence.setdefault((r["season"], r["pos"]), {})
            d[r["match_id"], r["opponent"], r["date"]] = d.get((r["match_id"], r["opponent"], r["date"]), 0) + r[mk.stat]
        out = dict(pos={}, defence={}, league={})
        for k, rs in pos.items():
            out["pos"][k] = ([r[0] for r in rs], np.vstack([[0, 0, 0], np.cumsum([r[1:] for r in rs], axis=0)]))
        for (season, p), d in defence.items():
            items = sorted((date, opp, y) for (_, opp, date), y in d.items())
            out["league"][season, p] = ([i[0] for i in items], np.concatenate([[0], np.cumsum([i[2] for i in items])]))
            for date, opp, y in items:
                out["defence"].setdefault((season, p, opp), []).append((date, y))
        self._market[key] = out
        return out

    def features(self, key, targets):
        """targets: (player_id, season, date, team, modstander, position, linje=(holdpoint, spread) eller None)"""
        mk, D, n = MARKETS[key], self.market(key), len(targets)
        F = {k: np.zeros((n, G)) for k in ("v", "y", "s", "m", "oy", "om")}
        F |= {k: np.zeros(n) for k in ("pos_per_snap", "pos_eff", "league_allowed", "rel_points", "rel_spread", "snapless")}
        for i, (pid, season, date, team, opp, pos, line) in enumerate(targets):
            past = [r for r in self.by_player.get((season, pid), []) if r["date"] < date][-G:]
            for j, r in enumerate(reversed(past)):
                F["v"][i, j], F["y"][i, j] = sum(r[c] for c in mk.volume), r[mk.stat]
                F["s"][i, j], F["m"][i, j] = r["snap"] or 0, 1
            dates, cum = D["pos"].get((season, pos), ([], np.zeros((1, 3))))
            v, y, s = cum[bisect_left(dates, date)]
            F["pos_per_snap"][i] = v / s if s else np.nan
            F["pos_eff"][i] = y / v if v else np.nan
            dates, cum = D["league"].get((season, pos), ([], [0]))
            k = bisect_left(dates, date)
            F["league_allowed"][i] = cum[k] / k if k else np.nan
            conc = [y for d, y in D["defence"].get((season, pos, opp), []) if d < date][-G:]
            F["oy"][i, :len(conc)], F["om"][i, :len(conc)] = conc[::-1], 1
            own = [x[1:] for x in self.team_lines.get((season, team), []) if x[0] < date]
            if line and own:
                pts, spr = np.mean(own, axis=0)
                F["rel_points"][i], F["rel_spread"][i] = np.log(line[0] / pts), (line[1] - spr) / 7
        return F


def predict(F, key, p: Params, noise=None, snap=None):
    """Returnerer middelværdi og delelementer. noise: tilfældige kampvægte til usikkerhed."""
    age = np.arange(G)
    w = .5 ** (age / p.half_life) * F["m"]
    ow = .5 ** (age / (2 * p.half_life)) * F["om"]
    if noise is not None:
        w, ow = w * noise[0], ow * noise[1]
    ws = w.sum(1)
    share = (w * F["s"]).sum(1) / np.maximum(ws, 1e-9)
    normal = F["pos_per_snap"] * share
    vol = ((w * F["v"]).sum(1) + p.k_vol * normal) / (ws + p.k_vol)
    if snap is not None:
        vol = vol * snap / np.maximum(share, .05)
    if MARKETS[key].counts_volume:
        eff = np.ones_like(vol)
    else:
        eff = ((w * F["y"]).sum(1) + p.k_eff * F["pos_eff"]) / ((w * F["v"]).sum(1) + p.k_eff)
    league = np.maximum(F["league_allowed"], 1e-9)
    opp = ((ow * F["oy"]).sum(1) + p.k_opp * league) / (ow.sum(1) + p.k_opp) / league
    script = np.exp(p.script * F["rel_points"] + p.spread * F["rel_spread"])
    return dict(mean=np.maximum(vol * eff * opp * script, 1e-3), vol=vol, eff=eff, opp=opp, script=script, share=share,
                normal=normal)


def estimate(data: Data, key, player_id, match, team, pos, line, params: Params, snap=None):
    mk = MARKETS[key]
    if pos not in mk.positions:
        raise Unavailable(f"{mk.label} beregnes ikke for positionen {pos}")
    opp = match["away"] if team == match["home"] else match["home"]
    ln = data.matches[match["id"]]["lines"].get(team)
    F = data.features(key, [(player_id, match["season"], match["date"], team, opp, pos, ln)])
    n = int(F["m"].sum())
    if n < 2:
        raise Unavailable(f"Spilleren har kun {n} kamp(e) i denne sæson")
    if not np.isfinite(F["pos_per_snap"][0]) or F["om"].sum() < 3:
        raise Unavailable("For få spillede kampe i sæsonen til at beregne et sammenligningsgrundlag")
    r = predict(F, key, params, snap=snap)
    mu = float(r["mean"][0])
    p = float(nb_tail(mu, params.a, params.b, line)[()])
    rng = np.random.default_rng(7)  # Bayesiansk bootstrap: hvor meget afhænger svaret af enkelte kampe?
    reps = 1000
    many = {k: np.repeat(v, reps, 0) for k, v in F.items()}
    sims = predict(many, key, params, (rng.exponential(1, (reps, G)), rng.exponential(1, (reps, G))), snap)["mean"]
    lo, hi = np.quantile(nb_tail(sims, params.a, params.b, line), (.1, .9))
    f = {k: float(v[0]) for k, v in r.items()}
    dk = lambda x, d=1: f"{x:.{d}f}".replace(".", ",")
    rel = lambda x, base: x / base - 1 if base > 0 else None
    vol_label = {"attempts": "Kasteforsøg", "carries": "Løb", "targets": "Targets"}.get(mk.volume[0], "")
    if len(mk.volume) > 1:
        vol_label = "Løb + targets"
    factors = [dict(name=f"{vol_label} pr. kamp", value=dk(f["vol"]), effect=rel(f["vol"], f["normal"]),
                    note=f"mod {dk(f['normal'])} for {pos} med samme spilletid")]
    if not mk.counts_volume:
        base = float(F["pos_eff"][0])
        per = "chance" if len(mk.volume) > 1 else {"attempts": "forsøg", "carries": "løb", "targets": "target"}[mk.volume[0]]
        factors.append(dict(name=f"{mk.unit.capitalize()} pr. {per}",
                            value=dk(f["eff"], 2), effect=rel(f["eff"], base), note=f"mod {dk(base, 2)} for {pos}"))
    factors += [dict(name="Modstanderens forsvar", value=opp, effect=f["opp"] - 1,
                     note=f"mod {pos}, {int(F['om'].sum())} kampe i sæsonen"),
                dict(name="Forventet kampforløb", value=f"{dk(ln[0])} holdpoint" if ln else "ikke tilgængelig",
                     effect=f["script"] - 1, note="ud fra markedets point- og handicaplinje"),
                dict(name="Andel af snaps", value=f"{(snap if snap is not None else f['share']) * 100:.0f} %", effect=None,
                     note="angivet af dig" if snap is not None else "vægtet mod nyeste kampe")]
    recent = F["s"][0, :3][F["m"][0, :3] > 0]
    warnings = []
    if n < 5:
        warnings.append(f"Lille datagrundlag: kun {n} kampe i sæsonen.")
    if snap is None and len(recent) and recent.min() < .6 * max(recent.max(), .01):
        warnings.append("Usikker spilletid: andelen af snaps har svinget meget i de seneste tre kampe.")
    if (F["v"][0].sum() / n) < mk.min_volume:
        warnings.append("Spilleren bruges sjældnere, end modellen er testet på.")
    return dict(p=p, lo=min(float(lo), p), hi=max(float(hi), p), mean=mu, n=n, factors=factors, warnings=warnings)


# ---------- Backtest ----------
def backtest_targets(data, key, seasons):
    mk, out = MARKETS[key], []
    for (season, pid), games in data.by_player.items():
        if season not in seasons:
            continue
        for i, r in enumerate(games):
            past = games[max(0, i - G):i]
            if i < 3 or r["pos"] not in mk.positions or not data.matches[r["match_id"]]["round"] >= 4:
                continue
            if sum(sum(g[c] for c in mk.volume) for g in past) / len(past) >= mk.min_volume:
                out.append(r)
    return out


def arrays(data, key, rows):
    mk = MARKETS[key]
    F = data.features(key, [(r["player_id"], r["season"], r["date"], r["team"], r["opponent"], r["pos"],
                             data.matches[r["match_id"]]["lines"].get(r["team"])) for r in rows])
    avg = F["y"].sum(1) / F["m"].sum(1)
    # Testgrænser lægges omkring spillerens sæsongennemsnit, som er kendt før kampen.
    lines = [np.full(len(rows), .5)] if key == "tds" else [np.floor(avg * f) + .5 for f in (.75, 1, 1.25)]
    return F, avg, lines, np.array([r[mk.stat] for r in rows])


def tune(data, key, seasons):
    F, _, lines, y = arrays(data, key, backtest_targets(data, key, seasons))

    def score(p):
        from .stats import logloss
        mu = predict(F, key, p)["mean"]
        return float(np.mean([logloss(nb_tail(mu, p.a, p.b, ln), y > ln).mean() for ln in lines]))
    yards = MARKETS[key].unit == "yards"
    best = Params(a=10 if yards else 0)
    s = score(best)
    grid = {"a": GRID_A["yards" if yards else ""], **GRID}
    if MARKETS[key].counts_volume:
        grid.pop("k_eff")
    for _ in range(3):
        before = s
        for name, values in grid.items():
            for v in values:
                c = replace(best, **{name: v})
                if c != best and (sc := score(c)) < s - 1e-7:
                    best, s = c, sc
        if before - s < 1e-5:
            break
    return best


def backtest(data, key, tune_seasons, test_seasons):
    from .stats import evaluate
    p = tune(data, key, tune_seasons)
    rows = backtest_targets(data, key, test_seasons)
    F, avg, lines, y = arrays(data, key, rows)
    mu = predict(F, key, p)["mean"]
    n = F["m"].sum(1)
    P, Y, own, simple = [], [], [], []
    for ln in lines:
        P.append(nb_tail(mu, p.a, p.b, ln))
        Y.append(y > ln)
        own.append((((F["y"] > ln[:, None]) * F["m"]).sum(1) + 1) / (n + 2))
        simple.append(nb_tail(avg, p.a, p.b, ln))
    cat = np.concatenate
    rep = evaluate(cat(P), cat(Y), [r["match_id"] for r in rows] * len(lines),
                   {"spillerens hyppighed": cat(own), "sæsongennemsnit": cat(simple)})
    rep.update(label=MARKETS[key].label, players=len(rows), start=min(r["date"] for r in rows),
               end=max(r["date"] for r in rows), group="NFL, spillere")
    return asdict(p), rep

