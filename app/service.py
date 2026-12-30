"""Forretningslogik mellem database, modeller og API. Appen vurderer kun kommende kampe."""
import json
import math
import unicodedata
from datetime import date, datetime, timedelta, timezone

import numpy as np

from . import cycling, db, market as odds_only, nba, players, props, scorers, teams
from .stats import Unavailable, american, confidence, careful, devig

_cache = {}
LEAGUE_SOURCES = {"NFL": ["nflverse"], "NBA": ["wikipedia"], "Superliga": ["wikipedia"], "A-League": ["wikipedia"],
                  "Premier League": ["openligadb", "openfootball", "wikipedia"], "Bundesliga": ["openligadb", "openfootball"],
                  "LaLiga": ["wikipedia", "openfootball"], "Serie A": ["wikipedia", "openfootball"], "WorldTour": ["wikidata"]} | {k: ["propline"] for k in odds_only.LEAGUES}  # de sidste har ingen model, kun odds
SOURCE_NAME = {"nflverse": "nflverse", "openfootball": "openfootball", "openligadb": "OpenLigaDB", "wikipedia": "Wikipedia", "wikidata": "Wikidata", "propline": "PropLine"}
BOOKS = {"danskespil": "Oddset (Danske Spil)", "bet25": "Bet25", "unibet": "Unibet (international)"}
# Bruges kun til at beregne markedets chance. Pinnacle skal altid være med, da den har lav margin og tåler store indsatser.
MARKET = ("pinnacle", "matchbook", "betfair_ex", "sxbet", "novig", "betonlineag", "draftkings", "fanduel", "bovada", "heritage", "dafabet", "sbobet")
NEED = {"vinder": {"home", "away"}, "total": {"over", "under"}, "hjemme": {"over", "under"}, "ude": {"over", "under"}, "handicap": {"home", "away"}, "maal": {"over"}, "kort": {"over"}, "assist": {"over"}}


def needed(m, market):
    if market in nba.MARKETS or market in players.MARKETS:
        return {"over", "under"}
    kind = market.split(":")[-1]
    return NEED[kind] | {"draw"} if kind == "vinder" and m["sport"] == "fodbold" else NEED[kind]


def fair_books(con, m):
    """{(emne, marked, grænse): {bookmaker: {udfald: chance uden margin}}} for bookmakerne i MARKET."""
    raw, out = {}, {}
    for r in con.execute("SELECT * FROM prices WHERE match_id=?", (m["id"],)):
        if r["book"] in MARKET:
            raw.setdefault((r["subject"], r["market"], r["line"]), {}).setdefault(r["book"], {})[r["selection"]] = r["odds"]
    for key, books in raw.items():
        out[key] = {b: dict(zip(o, careful(list(o.values())))) for b, o in books.items()
                    if set(o) == needed(m, key[1]) and len(o) > 1 and .985 < sum(1 / x for x in o.values()) < 1.1}  # større margin: for lidt omsætning
    return out


def market_chances(con, m):
    """{(emne, marked, grænse): ({udfald: chance}, antal bookmakere)}. Chancen er den laveste af Pinnacles og de øvriges median."""
    out = {}
    for key, fair in fair_books(con, m).items():
        sharp = fair.pop("pinnacle", None)
        if not sharp or len(fair) < 2:
            continue
        chance = {s: min(p, float(np.median([f[s] for f in fair.values()]))) for s, p in sharp.items()}
        if sum(chance.values()) > .9:  # ellers er de for uenige til at sige noget
            out[key] = chance, len(fair) + 1
    return out
SELECTIONS = {"home": "Hjemme", "draw": "Uafgjort", "away": "Ude", "over": "Over", "under": "Under"}


class NotFound(Exception):
    pass


def today():
    return date.today().isoformat()


def fold(s):
    return "".join(c for c in unicodedata.normalize("NFKD", s.lower()) if not unicodedata.combining(c))


def row(m):
    m = dict(m)
    m["extra"] = json.loads(m["extra"])
    return m


def stamp(con):
    return str(db.DB_PATH), tuple(map(tuple, con.execute("SELECT id, last_updated FROM sources ORDER BY id"))), \
        con.execute("SELECT MAX(created_at), COUNT(*) FROM backtests").fetchone()[:], today()


def cached(con, name, make):
    s, hit = stamp(con), _cache.get(name)
    if hit is None or hit[0] != s:
        hit = _cache[name] = (s, make())
    return hit[1]


def player_data(con):
    return cached(con, "players", lambda: players.Data(con))


def goal_data(con):
    return cached(con, "scorers", lambda: scorers.Data(con))


def params(con, key, cls):
    r = con.execute("SELECT params FROM backtests WHERE id=?", (key,)).fetchone()
    if r:
        return cls(**json.loads(r[0]))
    if cls in (players.Params, scorers.Params, cycling.Params):
        raise Unavailable("Modellen er ikke kalibreret endnu. Kør: python -m app.cli backtest")
    return cls()


# ---------- Kampe ----------
def upcoming(con, sport=None, league=None, date_from=None, date_to=None):
    start = max(date_from or "", today())
    out = []
    for m in con.execute("SELECT * FROM matches WHERE home_goals IS NULL AND date>=? AND date<=? "
                         "AND (? IS NULL OR sport=?) AND (? IS NULL OR league=?) ORDER BY date, kickoff_utc, home",
                         (start, date_to or "9999", sport, sport, league, league)):
        started = m["kickoff_utc"] and m["kickoff_utc"][:16] <= db.now()[:16]
        if "undated" not in m["extra"] and not started:
            out.append({k: v for k, v in dict(m).items() if k != "extra"})
    return out


def get_match(con, mid):
    m = con.execute("SELECT * FROM matches WHERE id=?", (mid,)).fetchone()
    if not m:
        raise NotFound("Kampen findes ikke")
    return row(m)


def season_games(con, league, season, before):
    return [row(m) for m in con.execute(
        "SELECT * FROM matches WHERE league=? AND season=? AND date<? ORDER BY date, id",
        (league, season, before))]


def previous(season):
    y = int(season[:4]) - 1
    return str(y) if "-" not in season else f"{y}-{(y + 1) % 100:02d}"


def summary(games, team):
    s = dict(n=0, v=0, u=0, t=0, gf=0, ga=0)
    for m in games:
        i = 0 if m["home"] == team else 1
        a, b = (m["home_goals"], m["away_goals"])[::-1 if i else 1]
        s["n"] += 1
        s["v" if a > b else "t" if a < b else "u"] += 1
        s["gf"] += a
        s["ga"] += b
    return s


def team_form(con, team, league, season, before):
    mine = [m for m in season_games(con, league, season, before) if team in (m["home"], m["away"])]
    played = [m for m in reversed(mine) if m["home_goals"] is not None]
    prev = previous(season)
    last = [m for m in season_games(con, league, prev, "9999")
            if team in (m["home"], m["away"]) and m["home_goals"] is not None]
    rest = (date.fromisoformat(before) - date.fromisoformat(mine[-1]["date"])).days if mine else None
    undated = sum("undated" in m["extra"] for m in played)  # uden dato kan de seneste kampe og hviledage ikke afgøres
    recent = [] if undated else played
    return dict(team=team, season=season, previous=prev, last5=summary(recent[:5], team), last10=summary(recent[:10], team),
                current=summary(played, team), home=summary([m for m in played if m["home"] == team], team),
                away=summary([m for m in played if m["away"] == team], team), last_season=summary(last, team),
                rest_days=None if undated else rest, undated=undated, missing=len(mine) - len(played), latest=played[0]["date"] if played else None)


# ---------- Holdmarkeder ----------
def team_context(con, m):
    before = min(m["date"], today()) if m["home_goals"] is None else m["date"]
    games = season_games(con, m["league"], m["season"], before)
    return [g for g in games if g["home_goals"] is not None], sum(g["home_goals"] is None for g in games)


def market_name(m, market):
    kind = market.split(":")[1]
    return {"vinder": "Sejr, uafgjort, nederlag", "total": "Antal mål i kampen", "handicap": f"Handicap på {m['home']}", "hjemme": f"{m['home']}: antal mål", "ude": f"{m['away']}: antal mål"}[kind]


def team_markets(con, m):
    """Markeder med data nok, inkl. markedets egen linje og odds, når kilden har dem."""
    if m["league"] in odds_only.LEAGUES:
        got = odds_only.lines(con, m["id"])
        out = [dict(key=k, label=market_name(m, k), line=odds_only.main(got[k]), selections=[s for s in SELECTIONS if s in next(iter(got[k].values()))], odds=None)
               for k in ("goals:vinder", "goals:total", "goals:handicap", "goals:hjemme", "goals:ude") if k in got]
        return out, [] if out else ["Der er ikke odds nok på kampen endnu. Appen har ingen model for denne liga og bruger kun bookmakernes odds"]
    games, missing = team_context(con, m)
    nfl, x, out, reasons = m["sport"] in ("nfl", "nba"), m["extra"], [], []  # sport med point i stedet for mål
    for stat in (["points"] if nfl else ["goals"]):
        try:
            teams.check(games, stat, m["home"], m["away"], m["date"], missing)
        except Unavailable as e:
            reasons.append(str(e))
            continue
        R = teams.Ratings(games, stat, params(con, f"hold:{m['sport']}:{stat}:total", teams.Params))
        mh, ma = R.expected(m["home"], m["away"])
        half = lambda v: math.floor(v) + .5
        name = teams.STAT_LABEL[stat]
        if stat in ("goals", "points"):
            o = [american(x.get("home_moneyline")), american(x.get("away_moneyline"))] if nfl else x.get("odds", {}).get("1x2")
            out.append(dict(key=f"{stat}:vinder", label="Vinder" if nfl else "Sejr, uafgjort, nederlag", line=None,
                            selections=["home", "away"] if nfl else ["home", "draw", "away"],
                            odds=o if o and all(o) else None))
        t = x.get("total_line") if nfl else 2.5 if stat == "goals" else half(mh + ma)
        o = [american(x.get("over_odds")), american(x.get("under_odds"))] if nfl else \
            x.get("odds", {}).get("total_2.5") if stat == "goals" else None
        out.append(dict(key=f"{stat}:total", label=f"Antal {name} i kampen", line=t if t is not None else half(mh + ma),
                        selections=["over", "under"], odds=o if o and all(o) else None))
        if stat in ("goals", "points"):
            s = x.get("spread_line")
            o = [american(x.get("home_spread_odds")), american(x.get("away_spread_odds"))]
            out.append(dict(key=f"{stat}:handicap", label=f"Handicap på {m['home']}",
                            line=-s if s is not None else -(math.floor(mh - ma) + .5), selections=["home", "away"],
                            odds=o if s is not None and all(o) else None))
        for side, team, mu in (("hjemme", m["home"], mh), ("ude", m["away"], ma)):
            out.append(dict(key=f"{stat}:{side}", label=f"{team}: antal {name}", line=half(mu),
                            selections=["over", "under"], odds=None))
    return out, reasons


_draws = {}


def draws(R, games, stat, prm, m, noise):
    """Bootstrap-svarene for en kamp. De er ens for alle kampens markeder og genbruges derfor."""
    key = stat, repr(prm), m["home"], m["away"], tuple((g["id"], g["home_goals"], g["away_goals"]) for g in games)
    if key not in _draws:
        if len(_draws) > 20:
            _draws.clear()
        _draws[key] = list(R.bootstrap(games, stat, prm, m["home"], m["away"], noise))
    return _draws[key]


def market_estimate(con, m, key, line):
    """Bookmakernes chance i ligaer uden model."""
    got = odds_only.lines(con, m["id"]).get(key, {})
    if key.endswith(":vinder"):
        line = None
    if line not in got:
        known = ", ".join(f"{x:g}".replace(".", ",") for x in got if x is not None)
        raise Unavailable(f"Appen har ingen model for {m['league']} og kan kun vurdere bookmakernes egne grænser{f' ({known})' if known else ''}")
    rows, dk = got[line], lambda v: f"{v * 100:.1f} %".replace(".", ",")
    names, books = option_names(m, key.split(":")[1], line), next(iter(rows.values()))["books"]
    order = [s for s in SELECTIONS if s in rows]
    return dict(subject="hold", label=f"{m['home']} – {m['away']}", title=market_name(m, key), mean=None, mean_label="Chancen er bookmakernes, ikke appens egen model", sample=books,
                sample_label=f"{books} bookmakere", warnings=["Gælder kun de 90 minutter, ikke forlænget spilletid."] if odds_only.LEAGUES[m["league"]][1] else [], line=line,
                factors=[dict(name=names[s], value=dk(rows[s]["p"]), effect=None, note=f"laveste og højeste: {dk(rows[s]['lo'])} til {dk(rows[s]['hi'])}") for s in order],
                options=[dict(selection=s, label=names[s], p=rows[s]["p"], lo=rows[s]["lo"], hi=rows[s]["hi"]) for s in order],
                missing=["holdenes form", "skader", "opstilling"], few=odds_only.LEAST, many=6)


def option_names(m, market, line):
    labels = {"home": m["home"], "away": m["away"], "draw": "Uafgjort", "over": "Over", "under": "Under"}
    if market == "handicap":
        fmt = lambda v: f"{v:+g}".replace(".", ",").replace("-", "−")
        labels |= {"home": f"{m['home']} {fmt(line)}", "away": f"{m['away']} {fmt(-line)}"}
    return labels


def team_estimate(con, m, key, line):
    if m["league"] in odds_only.LEAGUES:
        return market_estimate(con, m, key, line)
    stat, market = key.split(":")
    if stat != ("goals" if m["sport"] == "fodbold" else "points") or \
            market not in ("vinder", "total", "handicap", "hjemme", "ude"):
        raise ValueError("Ukendt marked")
    if market == "vinder":
        line = None
    elif line is None or line * 2 != round(line * 2) or abs(line) > 400:
        raise ValueError("Grænsen skal være et helt eller halvt tal")
    games, missing = team_context(con, m)
    n = teams.check(games, stat, m["home"], m["away"], m["date"], missing)
    prm = params(con, f"hold:{m['sport']}:{stat}:total", teams.Params)
    R = teams.Ratings(games, stat, prm)
    mh, ma = R.expected(m["home"], m["away"])
    probs = teams.probabilities(stat, mh, ma, R.over, prm, market, line)
    noise = np.random.default_rng(7).exponential(1, (200, len(games)))  # Bayesiansk bootstrap over sæsonens kampe
    sims = [list(teams.probabilities(stat, float(x), float(y), R.over, prm, market, line).values())
            for x, y in draws(R, games, stat, prm, m, noise)]
    lo, hi = np.quantile(np.array(sims), (.1, .9), axis=0)
    h, a, dk = R.names[m["home"]], R.names[m["away"]], lambda v: f"{v:.1f}".replace(".", ",")
    name = teams.STAT_LABEL[stat]
    factors = [dict(name=f"{t}: angreb", value=f"{dk(R.avg * R.att[i])} {name}", effect=float(R.att[i] - 1),
                    note="mod et gennemsnitligt hold") for t, i in ((m["home"], h), (m["away"], a))]
    factors += [dict(name=f"{t}: tilladte {name}", value=dk(R.avg * R.dfn[i]), effect=float(R.dfn[i] - 1),
                     note="lavere er bedre forsvar") for t, i in ((m["home"], h), (m["away"], a))]
    factors.append(dict(name="Hjemmefordel", value=f"{dk(R.avg * R.hf)} mod {dk(R.avg * R.af)}", effect=float(R.hf - 1),
                        note="ligaens hjemme- og udehold i sæsonen"))
    warnings = [f"Lille datagrundlag: kun {n} kampe for det ene hold."] if n < 8 else []
    if m["sport"] == "nba":
        warnings.append("Skader og hvile til stamspillere indgår ikke. Det betyder meget i NBA, så tjek holdenes nyheder.")
    if m["sport"] == "nfl":
        for side in ("home", "away"):
            new = m["extra"].get(f"{side}_qb_name")
            past = [g["extra"].get("home_qb_name" if g["home"] == m[side] else "away_qb_name") for g in games if m[side] in (g["home"], g["away"])]
            if new and any(past) and past.count(new) < len(past) / 2:
                warnings.append(f"{new} ventes at starte som quarterback for {m[side]}, men har kun startet {past.count(new)} af holdets {len(past)} kampe. "
                                "Modellen kender ikke forskellen på holdets quarterbacks.")
    undated = sum("undated" in g["extra"] for g in games)
    if undated:
        warnings.append(f"{undated} resultater i ligaen har ingen kendt dato, så de seneste kampe kan ikke vægtes præcist.")
    if missing:
        warnings.append(f"Kilden mangler {missing} spillede kampe i ligaen.")
    labels = option_names(m, market, line)
    title = {"vinder": "Vinder", "total": f"Antal {name} i kampen", "handicap": "Handicap",
             "hjemme": f"{m['home']}: antal {name}", "ude": f"{m['away']}: antal {name}"}[market]
    return dict(subject="hold", label=f"{m['home']} – {m['away']}", title=title, mean=[float(mh), float(ma)],
                mean_label=f"Forventede {name}: {m['home']} {dk(mh)}, {m['away']} {dk(ma)}", sample=n,
                sample_label=f"{n} kampe pr. hold i sæsonen (det hold med færrest)", factors=factors, warnings=warnings,
                options=[dict(selection=s, label=labels[s], p=p, lo=min(float(l), p), hi=max(float(u), p))
                         for (s, p), l, u in zip(probs.items(), lo, hi)], line=line,
                missing=["skader", "karantæner", "opstilling", "vejr", "rejseafstand"], few=8, many=14)


# ---------- Spillermarkeder ----------
def injury(con, pid, season, week):
    r = con.execute("SELECT * FROM injuries WHERE player_id=? AND season=? AND week<=? ORDER BY week DESC LIMIT 1",
                    (pid, season, week)).fetchone()
    return dict(r) if r and r["week"] >= week - 1 else None


def availability(p, inj, week):
    """(kan spille, kort tekst). Skadesrapporten for ugen kommer først 1-3 dage før kampen."""
    if p["status"] not in ("ACT", "INA"):
        return False, "Ikke i den aktive trup"
    this = inj and inj["week"] == week
    if this and inj["status"] == "Out":
        return False, f"Ude ({inj['injury'] or 'skade'})"
    if this and inj["status"]:
        return True, f"{'Tvivlsom' if inj['status'] == 'Questionable' else 'Meget tvivlsom'} ({inj['injury'] or 'skade'})"
    if this and inj["injury"]:
        return True, f"På træningsrapporten ({inj['injury']})"
    if inj and inj["status"] == "Out":
        return True, f"Var ude i uge {inj['week']} ({inj['injury'] or 'skade'}). Ny status er ikke offentliggjort"
    if p["status"] == "INA":
        return True, "Var ikke med i seneste trup"
    return True, "" if inj is None or this else ""


def squad(con, m):
    """Spillere med rolle i sæsonen, på deres nuværende hold, sorteret efter spilletid."""
    data, out = player_data(con), []
    for p in con.execute("SELECT * FROM players WHERE team IN (?,?)", (m["home"], m["away"])):
        p = dict(p)
        games = [g for g in data.by_player.get((m["season"], p["player_id"]), []) if g["date"] < m["date"]]
        if len(games) < 2 or (date.fromisoformat(m["date"]) - date.fromisoformat(games[-1]["date"])).days > 60:
            continue
        inj = injury(con, p["player_id"], m["season"], m["round"])
        ok, note = availability(p, inj, m["round"])
        markets = {}
        for key, mk in players.MARKETS.items():
            if p["pos"] in mk.positions and sum(sum(g[c] for c in mk.volume) for g in games) / len(games) >= mk.min_volume:
                markets[key] = None
        if markets:
            snaps = [g["snap"] or 0 for g in games[-3:]]
            out.append(dict(player_id=p["player_id"], name=p["name"], team=p["team"], pos=p["pos"], available=ok,
                            note=note, snap=sum(snaps) / len(snaps), games=len(games), markets=markets))
    for key in players.MARKETS:
        sel = [p for p in out if key in p["markets"]]
        if sel:
            F = data.features(key, [(p["player_id"], m["season"], m["date"], p["team"],
                                     m["away"] if p["team"] == m["home"] else m["home"], p["pos"],
                                     data.matches[m["id"]]["lines"].get(p["team"])) for p in sel])
            for p, mean in zip(sel, players.predict(F, key, params(con, f"spiller:{key}", players.Params))["mean"]):
                p["markets"][key] = round(float(mean), 2)
    order = {"QB": 0, "RB": 1, "WR": 2, "TE": 3}
    return sorted(out, key=lambda p: (p["team"] != m["home"], not p["available"], order[p["pos"]], -p["snap"], p["name"]))


def player_estimate(con, m, pid, key, line, snap=None):
    if key not in players.MARKETS or m["sport"] != "nfl":
        raise ValueError("Ukendt marked")
    if line is None or line < 0 or line % 1 != .5 or line > 700:
        raise ValueError("Grænsen skal ende på ,5")
    p = con.execute("SELECT * FROM players WHERE player_id=?", (pid,)).fetchone()
    if not p or p["team"] not in (m["home"], m["away"]):
        raise Unavailable("Spilleren er ikke på et af kampens hold")
    ok, note = availability(p, injury(con, pid, m["season"], m["round"]), m["round"])
    if not ok:
        raise Unavailable(f"{p['name']}: {note.lower()}")
    mk = players.MARKETS[key]
    e = players.estimate(player_data(con), key, pid, m, p["team"], p["pos"], line,
                         params(con, f"spiller:{key}", players.Params), snap)
    warnings = ([note + "."] if note else []) + e["warnings"]
    dk = f"{e['mean']:.1f}".replace(".", ",")
    return dict(subject=pid, label=p["name"], title=mk.label, mean=e["mean"], mean_label=f"Forventet: {dk} {mk.unit}",
                sample=e["n"], sample_label=f"{e['n']} kampe i sæsonen", factors=e["factors"], warnings=warnings, line=line,
                options=[dict(selection="over", label="Over", p=e["p"], lo=e["lo"], hi=e["hi"]),
                         dict(selection="under", label="Under", p=1 - e["p"], lo=1 - e["hi"], hi=1 - e["lo"])],
                missing=["vejr", "rejseafstand", "bekræftet opstilling"], few=5, many=10)


# ---------- Målscorere i fodbold ----------
def goal_context(con, m):
    games, missing = team_context(con, m)
    teams.check(games, "goals", m["home"], m["away"], m["date"], missing)
    prm = params(con, "hold:fodbold:goals:total", teams.Params)
    return games, prm, teams.Ratings(games, "goals", prm), params(con, f"spiller:{scorers.MARKET}", scorers.Params)


def goal_games(data, m, games, team):
    """Holdets målscorerkampe, begrænset til de samme kampe som holdmodellen (ikke dagens)."""
    used = {g["id"] for g in games}
    return [g for g in data.games.get((m["league"], m["season"], team), []) if g["id"] in used]


def goal_squad(con, m):
    """(spillere, grunde til at et hold mangler)."""
    data, out, reasons = goal_data(con), [], []
    try:
        used, _, R, prm = goal_context(con, m)
    except Unavailable as e:
        return [], [str(e)]
    for team, mu in zip((m["home"], m["away"]), R.expected(m["home"], m["away"])):
        games = goal_games(data, m, used, team)
        try:
            known = scorers.usable(games)
        except Unavailable as e:
            reasons.append(f"{team}: {e}")
            continue
        share = scorers.shares(games, prm)
        for name in (n for n in scorers.squad(data, m["league"], m["season"], team) if n in share):
            r = scorers.rate(mu, float(share[name][0]), prm)
            out.append(dict(player_id=scorers.player_id(m["league"], team, name), name=name, team=team, pos="", available=True, note="",
                            games=known, goals=sum(g["by"].get(name, 0) for g in games), scored=sum(name in g["by"] for g in games),
                            last=max(g["date"] for g in games if name in g["by"]), p=float(scorers.chance(r, 0)),
                            markets={scorers.MARKET: float(r)}))
    return sorted(out, key=lambda p: (p["team"] != m["home"], -p["p"], p["name"])), reasons


def goal_estimate(con, m, pid, key, line):
    if key != scorers.MARKET:
        raise ValueError("Ukendt marked")
    if line is None or line < 0 or line % 1 != .5 or line > 9:
        raise ValueError("Grænsen skal være 0,5, 1,5, 2,5 osv.")
    data, (_, league, team, name) = goal_data(con), pid.split("|", 3)
    if league != m["league"] or team not in (m["home"], m["away"]) or name not in scorers.squad(data, league, m["season"], team):
        raise Unavailable("Spilleren har ikke scoret for et af kampens hold i denne sæson")
    games, tprm, R, prm = goal_context(con, m)
    mine = goal_games(data, m, games, team)
    if name not in scorers.shares(mine, prm):
        raise Unavailable("Spillerens første mål er fra i dag og tæller først med i morgen")
    known, side = scorers.usable(mine), int(team == m["away"])
    mu, share = R.expected(m["home"], m["away"])[side], float(scorers.shares(mine, prm)[name][0])
    noise = np.random.default_rng(7).exponential(1, (200, len(games)))
    col = {g["id"]: i for i, g in enumerate(games)}
    mus = np.array([float(x[side]) for x in draws(R, games, "goals", tprm, m, noise)])
    rates = scorers.rate(mus, scorers.shares(mine, prm, noise[:, [col[g["id"]] for g in mine]])[name], prm)
    r = float(scorers.rate(mu, share, prm))
    p = float(scorers.chance(r, line))
    lo, hi = (float(x) for x in np.quantile(scorers.chance(rates, line), (.1, .9)))
    lo, hi = min(lo, p), max(hi, p)
    goals, dk = sum(g["by"].get(name, 0) for g in mine), lambda v, d=1: f"{v:.{d}f}".replace(".", ",")
    total = sum(g["n"] for g in mine if g["known"])
    last5 = mine[-5:]
    factors = [dict(name=f"{team}: forventede mål", value=dk(mu), effect=float(mu / R.avg - 1), note="mod et gennemsnitligt hold i ligaen"),
               dict(name="Andel af holdets mål", value=f"{goals} af {total}", effect=None, note="mål med kendt målscorer i sæsonen"),
               dict(name="Andel brugt i modellen", value=f"{dk(share * 100, 0)} %", effect=None, note="trukket mod en typisk målscorer; nye kampe vejer mest"),
               dict(name="Seneste 5 kampe", value=f"{sum(g['by'].get(name, 0) for g in last5)} mål", effect=None, note="holdets kampe, også dem spilleren ikke var med i")]
    warnings = [f"Lille datagrundlag: kun {known} kampe."] if known < 8 else []
    unknown = sum(not g["known"] for g in mine)
    if unknown > .1 * len(mine):
        warnings.append(f"Målscorerne mangler i {unknown} af holdets kampe.")
    return dict(subject=pid, label=name, title=scorers.LABEL, mean=r, mean_label=f"Forventet: {dk(r, 2)} mål", sample=known,
                sample_label=f"{known} af holdets kampe i sæsonen", factors=factors, warnings=warnings, line=line,
                options=[dict(selection="over", label="Over", p=p, lo=lo, hi=hi), dict(selection="under", label="Under", p=1 - p, lo=1 - hi, hi=1 - lo)],
                missing=["om spilleren er med i kampen", "skader", "karantæner", "klubskifte", "hvem der skyder straffespark"],
                few=8, many=1000)  # uden opstillinger er konfidensen aldrig høj


def prop_rows(con, mid):
    return [dict(r) for r in con.execute("SELECT * FROM props WHERE match_id=? ORDER BY p DESC, name", (mid,))]


def add_props(con, m, squad):
    """Læg kort og assists til kampens målscorere. Spillere uden mål kommer med for sig selv."""
    by = {p["player_id"]: p for p in squad}
    for r in prop_rows(con, m["id"]):
        p = by.get(r["subject"])
        if not p:
            p = by[r["subject"]] = dict(player_id=r["subject"], name=r["name"], team=r["team"], pos="", available=True, note="", markets={})
        p["markets"][r["market"]] = r["p"]
        p.setdefault("props", {})[r["market"]] = {k: r[k] for k in ("p", "games", "hits", "minutes", "recent")}
    return list(by.values())


def props_missing(m):
    if m["league"] == "Superliga":
        return "Kort og assists er ikke tilgængelige i Superligaen. Ingen gratis kilde med klare vilkår dækker den"
    return "Kort og assists er ikke tilgængelige for denne kamp. Enten er kampen over 14 dage væk, eller også mangler kilden for mange af holdenes kampe"


def prop_estimate(con, m, pid, key, line):
    if line != .5:
        raise ValueError("Grænsen skal være 0,5")
    r = con.execute("SELECT * FROM props WHERE match_id=? AND subject=? AND market=?", (m["id"], pid, key)).fetchone()
    if not r:
        raise Unavailable(props_missing(m))
    dk, pp, card = lambda v, d=2: f"{v:.{d}f}".replace(".", ","), r["p"], key == "kort"
    yes, no = ("Får kort", "Får ikke kort") if card else ("Laver assist", "Laver ikke assist")
    what = "kort" if card else "assists"
    factors = [dict(name=f"Kampe med {'kort' if card else 'assist'}", value=f"{r['hits']} af {r['games']}", effect=None, note="kampe i ligaen i denne sæson, hvor spilleren var på banen"),
               dict(name=f"{what.capitalize()} pr. 90 minutter i modellen", value=dk(r["rate"]), effect=r["rate"] / r["base"] - 1 if r["base"] else None, note=f"mod {dk(r['base'])} for positionen. Spillerens egne tal er trukket mod det gennemsnit"),
               dict(name="Forventet spilletid", value=f"{r['minutes']:.0f} min.", effect=None, note="når spilleren er på banen, ud fra de seneste 8 kampe"),
               dict(name="Modstander", value="", effect=r["opp"], note=f"{what}, som ligaens hold får mod dette hold"),
               dict(name="Hjemme eller ude", value="hjemme" if r["team"] == m["home"] else "ude", effect=r["side"], note="gennemsnit i ligaen")]
    warnings = [f"Spilleren var kun med i {r['recent']} af holdets seneste {props.LAST} kampe."] if r["recent"] < 3 else []
    return dict(subject=pid, label=r["name"], title=props.MARKETS[key][1], mean=pp, mean_label=f"Chancen gælder kun, hvis spilleren kommer på banen", sample=r["games"],
                sample_label=f"{r['games']} kampe på banen i sæsonen", factors=factors, warnings=warnings, line=line,
                options=[dict(selection="over", label=yes, p=pp, lo=r["lo"], hi=r["hi"]), dict(selection="under", label=no, p=1 - pp, lo=1 - r["hi"], hi=1 - r["lo"])],
                missing=["om spilleren er med i kampen", "dommeren" if card else "hvem der tager hjørnespark og frispark", "skader", "karantæner"], few=8, many=1000)


def goal_page(con, pid):
    _, league, team, name = pid.split("|", 3)
    data = goal_data(con)
    season = max((s for l, s, t in data.games if (l, t) == (league, team)), default=None)
    games = data.games.get((league, season, team), [])
    nxt = next((m for m in upcoming(con, league=league) if team in (m["home"], m["away"])), None)
    extra = [dict(r) | dict(label=props.MARKETS[r["market"]][1]) for r in con.execute("SELECT * FROM props WHERE match_id=? AND subject=? ORDER BY market DESC", (nxt["id"], pid))] if nxt else []
    if not any(name in g["by"] for g in games) and not con.execute("SELECT 1 FROM props WHERE subject=? LIMIT 1", (pid,)).fetchone():
        raise NotFound("Spilleren findes ikke")
    return dict(kind="fodbold", player=dict(player_id=pid, name=name, team=team), league=league, season=season, next=nxt, props=extra,
                sources=LEAGUE_SOURCES[league] + (["propline"] if extra else []), games=[{k: g[k] for k in ("id", "date", "opponent", "home", "n", "known")} |
                                                       dict(goals=g["by"].get(name, 0) if g["known"] else None) for g in games])


# ---------- Cykling ----------
def race_data(con):
    return cached(con, "races", lambda: cycling.Data(con))


def race_prediction(con, rid):
    def make():
        data = race_data(con)
        race = data.by_id[rid]
        cycling.check(data, race)
        prm = params(con, "cykling:vinder:dag", cycling.Params)
        riders, p, band, x, n = cycling.predict(data, race, prm, 100)
        lift = np.exp((x - x.mean(0)) * np.array(getattr(prm, race["kind"])))
        return {r: dict(p=p[i], lo=np.minimum(band[0][i], p[i]), hi=np.maximum(band[1][i], p[i]), lift=lift[i], n=int(n[i]))
                for i, r in enumerate(riders)}
    return cached(con, f"race:{rid}", make)


def race_detail(con, m):
    data = race_data(con)
    race = data.by_id[m["id"]]
    is_open, reason, riders = m["home_goals"] is None and m["date"] >= today(), None, []
    name = lambda r: data.names.get(r, r)
    if is_open:
        try:
            riders = [dict(id=f"cy|{r}", name=name(r), races=e["n"], p=[float(v) for v in e["p"]])
                      for r, e in race_prediction(con, m["id"]).items()]
            riders.sort(key=lambda r: (-r["p"][0], -r["p"][2], r["name"]))
        except Unavailable as e:
            reason = str(e)
    top = lambda r: [dict(id=f"cy|{k}", name=name(k), rank=v) for k, v in sorted(r["field"].items(), key=lambda x: x[1] or 999) if v and v <= 10]
    past = [r for r in data.races if r["series"] == race["series"] and r["done"] and r["start"] < race["start"]]
    return dict(kind="cykling", match={k: v for k, v in m.items() if k != "extra"}, end=race["end"], race_kind=cycling.KINDS[race["kind"]],
                open=is_open, reason=reason, riders=riders, field=len(race["field"]), result=top(race) if race["done"] else [],
                previous=[dict(id=r["id"], season=r["season"], top=top(r)) for r in reversed(past)], sources=LEAGUE_SOURCES["WorldTour"],
                markets={k: v[0] for k, v in cycling.MARKETS.items()})


def race_estimate(con, m, subject, market):
    if market not in cycling.MARKETS:
        raise ValueError("Ukendt marked")
    data, rider = race_data(con), subject.removeprefix("cy|")
    e = race_prediction(con, m["id"]).get(rider)
    if not e:
        raise Unavailable("Rytteren står ikke på startlisten")
    j, race = list(cycling.MARKETS).index(market), data.by_id[m["id"]]
    title = cycling.MARKETS[market][0]
    p, lo, hi = (float(e[k][j]) for k in ("p", "lo", "hi"))
    times = lambda v: f"{v:.1f}×".replace(".", ",")
    factors = [dict(name=n, value=times(float(v)), effect=None, note="mod feltets gennemsnit") for n, v in zip(cycling.NAMES, e["lift"])]
    old = [(r["season"], r["field"].get(rider)) for r in data.races if r["series"] == race["series"] and r["done"]
           and r["start"] < race["start"] and rider in r["field"]]
    if old:
        factors.append(dict(name="Tidligere udgaver", value=", ".join(f"{s}: {'nr. ' + str(k) if k else 'udgik'}" for s, k in old), effect=None,
                            note="rytterens egne placeringer i løbet"))
    warnings = [f"Rytteren har kun {e['n']} WorldTour-løb i databasen."] if e["n"] < 5 else []
    if m["date"] == today():
        warnings.append("Løbet starter i dag og kan være begyndt.")
    return dict(subject=subject, label=data.names.get(rider, rider), title=title, mean=p, sample=e["n"], line=None, warnings=warnings,
                mean_label=f"Vinder {e['p'][0]:.1%}, top 3 {e['p'][1]:.1%}, top 10 {e['p'][2]:.1%}".replace(".", ",").replace("%", " %"),
                sample_label=f"{e['n']} WorldTour-løb de seneste 400 dage", factors=factors,
                options=[dict(selection="ja", label="Ja", p=p, lo=lo, hi=hi), dict(selection="nej", label="Nej", p=1 - p, lo=1 - hi, hi=1 - lo)],
                missing=["rutens profil", "holdets taktik og kaptajn", "skader og sygdom", "vejr", "løb uden for WorldTour"], few=5, many=15)


def rider_page(con, pid):
    data, rider = race_data(con), pid.removeprefix("cy|")
    mine = [r for r in data.races if rider in r["field"]]
    if not mine:
        raise NotFound("Rytteren findes ikke")
    done = [r for r in mine if r["done"]]
    line = lambda label, rs: dict(label=label, n=len(rs), wins=sum(r["field"][rider] == 1 for r in rs),
                                  top3=sum((r["field"][rider] or 999) <= 3 for r in rs), top10=sum((r["field"][rider] or 999) <= 10 for r in rs))
    seasons = sorted({r["season"] for r in done}, reverse=True)
    return dict(kind="cykling", player=dict(player_id=pid, name=data.names.get(rider, rider)), sources=LEAGUE_SOURCES["WorldTour"],
                summary=[line("Seneste 5 løb", done[-5:]), line("Seneste 10 løb", done[-10:])] + [line(f"Sæson {s}", [r for r in done if r["season"] == s]) for s in seasons]
                + [line(v, [r for r in done if r["kind"] == k]) for k, v in cycling.KINDS.items()],
                next=[dict(id=r["id"], name=r["name"], date=r["start"]) for r in mine if not r["done"] and r["start"] >= today()],
                results=[dict(id=r["id"], name=r["name"], date=r["start"], kind=cycling.KINDS[r["kind"]], rank=r["field"][rider], field=len(r["field"]))
                         for r in reversed(done)])


# ---------- Fælles vurdering ----------
def estimate(con, match_id, subject, market, line=None, odds=None, snap=None):
    m = get_match(con, match_id)
    if m["home_goals"] is not None or (m["kickoff_utc"] and m["kickoff_utc"][:16] <= db.now()[:16]) or m["date"] < today():
        raise Unavailable("Kampen er begyndt eller spillet. Appen vurderer kun kommende kampe")
    if (m["sport"] == "cykling") != subject.startswith("cy|"):
        raise ValueError("Ukendt marked")
    e = race_estimate(con, m, subject, market) if m["sport"] == "cykling" else team_estimate(con, m, market, line) if subject == "hold" else nba.estimate(con, m, subject, market, line) if subject.startswith("nb|") and m["sport"] == "nba" else (prop_estimate if market in props.MARKETS else goal_estimate)(con, m, subject, market, line) \
        if subject.startswith("fb|") and m["sport"] == "fodbold" else player_estimate(con, m, subject, market, line, snap)
    few, many = e.pop("few"), e.pop("many")
    width = max(o["hi"] - o["lo"] for o in e["options"])
    e.update(match={k: v for k, v in m.items() if k != "extra"}, market=market, source=", ".join(SOURCE_NAME[s] for s in (["propline"] if market in props.MARKETS or market in nba.MARKETS else LEAGUE_SOURCES[m["league"]])),
             confidence=confidence(e["sample"], width, e["warnings"], few, many), margin=None)
    if m["sport"] == "cykling" and odds and odds[0] and not any(odds[1:]):
        # Bookmakere giver kun odds på "ja". Uden den anden side kan marginen ikke fjernes.
        if odds[0] <= 1:
            raise ValueError("Odds skal være over 1")
        e["options"][0].update(odds=odds[0], ev=e["options"][0]["p"] * odds[0] - 1)
        return e
    if odds and any(odds):
        if len(odds) != len(e["options"]) or not all(odds):
            raise ValueError("Indtast odds for alle udfald, så marginen kan fjernes")
        e["margin"], fair = devig(odds)
        for o, price, f in zip(e["options"], odds, fair):
            o.update(odds=price, fair=f, diff=o["p"] - f, ev=o["p"] * price - 1)
    return e


def match_detail(con, mid):
    m = get_match(con, mid)
    if m["sport"] == "cykling":
        return race_detail(con, m)
    if m["league"] in odds_only.LEAGUES:
        is_open = m["home_goals"] is None and m["date"] >= today()
        ms, reasons = team_markets(con, m) if is_open else ([], [])
        return dict(match={k: v for k, v in m.items() if k != "extra"}, only=True, open=is_open, sources=["propline"], team_markets=ms, reasons=reasons, players=[], player_markets={}, form=[], info={}, h2h=[])
    out = dict(match={k: v for k, v in m.items() if k != "extra"}, sources=LEAGUE_SOURCES[m["league"]],
               form=[team_form(con, t, m["league"], m["season"], m["date"]) for t in (m["home"], m["away"])])
    if m["sport"] == "nfl":
        for f, r in zip(out["form"], ("home_rest", "away_rest")):
            f["rest_days"] = m["extra"].get(r)
    out["info"] = {k: m["extra"].get(k) for k in ("stadium", "roof")}
    out["h2h"] = [dict(r) for r in con.execute(
        "SELECT date,home,away,home_goals,away_goals,season FROM matches WHERE ((home=? AND away=?) OR (home=? AND away=?)) "
        "AND home_goals IS NOT NULL AND date<? GROUP BY date ORDER BY date DESC LIMIT 6",
        (m["home"], m["away"], m["away"], m["home"], m["date"]))]
    out["open"] = m["home_goals"] is None and m["date"] >= today()
    out["team_markets"], out["reasons"], out["players"] = [], [], []
    if out["open"]:
        out["team_markets"], out["reasons"] = team_markets(con, m)
        if m["sport"] == "nfl":
            out["players"] = squad(con, m)
            out["injury_report"] = con.execute("SELECT 1 FROM injuries WHERE season=? AND week=? LIMIT 1",
                                               (m["season"], m["round"])).fetchone() is not None
        if m["sport"] == "nba":
            out["players"] = nba.squad(con, m["id"])
            out["sources"] = out["sources"] + ["propline"] * bool(out["players"])
        if m["sport"] == "fodbold":
            out["players"], out["player_reasons"] = goal_squad(con, m)
            out["players"] = add_props(con, m, out["players"])
            has = any(p.get("props") for p in out["players"])
            out["props_reason"] = None if has else props_missing(m)
            out["sources"] = out["sources"] + ["propline"] * has
    out["player_markets"] = {k: v.label for k, v in players.MARKETS.items()} | {scorers.MARKET: scorers.LABEL} | {k: v[1] for k, v in props.MARKETS.items()} | {k: v[0] for k, v in nba.MARKETS.items()}
    return out


# ---------- Gemte vurderinger ----------
def store(con, e, selection, kind, verb="INSERT"):
    o = next((o for o in e["options"] if o["selection"] == selection), None)
    if not o:
        raise ValueError("Ukendt valg")
    text = e["title"] + ": " + o["label"]
    if e["line"] is not None and selection in ("over", "under") and e["market"] not in props.MARKETS:
        text += f" {e['line']:g}".replace(".", ",")
    return con.execute(
        f"{verb} INTO predictions(created_at,kind,match_id,subject,label,market,line,selection,p,lo,hi,sample,confidence,"
        "odds,fair,detail) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (db.now(), kind, e["match"]["id"], e["subject"], e["label"], e["market"], e["line"], selection, o["p"], o["lo"],
         o["hi"], e["sample"], e["confidence"], o.get("odds"), o.get("fair"), json.dumps(dict(text=text)))).lastrowid


def outcome(con, r, m):
    """(status, faktisk værdi) eller None, hvis data ikke er kommet endnu."""
    if r["subject"].startswith("cy|"):
        got = con.execute("SELECT rank FROM race_riders WHERE race_id=? AND rider_id=?", (m["id"], r["subject"][3:])).fetchone()
        if not got:
            return "annulleret", "startede ikke"
        hit = bool(got["rank"] and got["rank"] <= cycling.MARKETS[r["market"]][1])
        return ("ramt" if hit == (r["selection"] == "ja") else "ikke ramt"), f"nr. {got['rank']}" if got["rank"] else "udgik"
    if r["market"] in nba.MARKETS:
        return nba.outcome(con, r, m)
    if r["market"] in props.MARKETS:
        got = con.execute("SELECT * FROM props WHERE match_id=? AND subject=? AND market=?", (m["id"], r["subject"], r["market"])).fetchone()
        if not got or not got["done"]:  # tallene kommer som regel inden for et døgn; efter tre uger gør de det ikke
            return ("annulleret", "tal mangler hos kilden") if m["date"] < (date.today() - timedelta(21)).isoformat() else None
        if got["value"] is None:
            return "annulleret", "kom ikke på banen"
        v = got["value"]
        return ("ramt" if (v > r["line"]) == (r["selection"] == "over") else "ikke ramt"), ("fik kort" if v else "intet kort") if r["market"] == "kort" else f"{v} assist{'s' if v != 1 else ''}"
    if r["subject"].startswith("fb|"):
        _, _, team, name = r["subject"].split("|", 3)
        got = con.execute("SELECT name, goals FROM scorers WHERE match_id=? AND team=?", (m["id"], team)).fetchall()
        if sum(g["goals"] for g in got) != (m["home_goals"] if team == m["home"] else m["away_goals"]):
            return None  # målscorerne er ikke skrevet ind endnu
        v = sum(g["goals"] for g in got if g["name"] and (scorers.same(g["name"], name) or scorers.same(name, g["name"])))
        return ("ramt" if (v > r["line"]) == (r["selection"] == "over") else "ikke ramt"), f"{v} mål"
    if r["subject"] != "hold":
        if not con.execute("SELECT 1 FROM player_games WHERE match_id=? LIMIT 1", (m["id"],)).fetchone():
            return None
        g = con.execute("SELECT * FROM player_games WHERE match_id=? AND player_id=?", (m["id"], r["subject"])).fetchone()
        if not g:
            return "annulleret", "spillede ikke"
        v = g[players.MARKETS[r["market"]].stat]
        diff = v - r["line"]
        shown = f"{v:g}"
    else:
        stat, market = r["market"].split(":")
        v = teams.value(m, stat)
        if v is None:
            return None
        h, a = v
        shown = f"{h:g}-{a:g}"
        if market == "vinder":
            won = "home" if h > a else "away" if a > h else "draw"
            if won == "draw" and m["sport"] != "fodbold":
                return "annulleret", shown
            return ("ramt" if won == r["selection"] else "ikke ramt"), shown
        diff = {"total": h + a, "hjemme": h, "ude": a, "handicap": h - a}[market] + (r["line"] if market == "handicap" else -r["line"])
    if diff == 0:
        return "annulleret", shown
    return ("ramt" if (diff > 0) == (r["selection"] in ("over", "home")) else "ikke ramt"), shown


def settle(con):
    """Sammenhold ventende vurderinger med faktiske udfald. Kaldes efter hver opdatering."""
    n = 0
    for r in con.execute("SELECT p.* FROM predictions p JOIN matches m ON m.id=p.match_id WHERE p.status='afventer' "
                         "AND m.home_goals IS NOT NULL").fetchall():
        res = outcome(con, r, get_match(con, r["match_id"]))
        if res:
            con.execute("UPDATE predictions SET status=?, actual=?, settled_at=? WHERE id=?", (*res, db.now(), r["id"]))
            n += 1
    late = (date.today() - timedelta(odds_only.GIVE_UP)).isoformat()  # udsat, aflyst eller uden stilling efter 90 minutter
    for t in ("predictions", "tips"):
        con.execute(f"UPDATE {t} SET status='annulleret', actual='resultat mangler hos kilden' WHERE status='afventer' AND match_id IN (SELECT id FROM matches WHERE source='propline' AND home_goals IS NULL AND date<?)", (late,))
    for r in con.execute("SELECT u.rowid AS id, u.* FROM unit_log u JOIN matches m ON m.id=u.match_id WHERE u.status='afventer' "
                         "AND m.home_goals IS NOT NULL").fetchall():
        res = outcome(con, r, get_match(con, r["match_id"]))
        if res:
            con.execute("UPDATE unit_log SET status=? WHERE rowid=?", (res[0], r["id"]))
    for r in con.execute("SELECT t.rowid AS id, t.* FROM tips t JOIN matches m ON m.id=t.match_id WHERE t.status='afventer' "
                         "AND m.home_goals IS NOT NULL").fetchall():
        res = outcome(con, r, get_match(con, r["match_id"]))
        if res:
            con.execute("UPDATE tips SET status=?, actual=? WHERE rowid=?", (*res, r["id"]))
    return n


def snapshot(con, days=7):
    """Gem modellens egne vurderinger af ugens kampe, så de senere kan holdes op mod facit."""
    end, n = (date.today() + timedelta(days)).isoformat(), 0
    for u in upcoming(con, date_to=end):
        if u["league"] in odds_only.LEAGUES:  # ingen model at kontrollere
            continue
        m, jobs = get_match(con, u["id"]), []
        # Uden kendt starttid (NBA) gemmes kun kampe fra i morgen, så intet gemmes efter kampstart.
        if m["kickoff_utc"][:16] <= db.now()[:16] if m["kickoff_utc"] else m["date"] <= today():
            continue
        if m["sport"] == "cykling":
            for p in race_detail(con, m)["riders"][:15]:
                for k in cycling.MARKETS:
                    store(con, estimate(con, m["id"], p["id"], k), "ja", "auto", "INSERT OR REPLACE")
                    n += 1
            continue
        for t in team_markets(con, m)[0]:
            if t["key"].split(":")[1] in ("vinder", "total"):
                jobs.append(("hold", t["key"], t["line"], t["odds"], t["selections"][0]))
        if m["sport"] == "nfl":
            for p in squad(con, m):
                if p["available"]:
                    jobs += [(p["player_id"], k, .5 if k == "tds" else math.floor(v) + .5, None, "over")
                             for k, v in p["markets"].items()]
        if m["sport"] == "fodbold":
            jobs += [(p["player_id"], scorers.MARKET, .5, None, "over") for p in goal_squad(con, m)[0] if p["goals"] > 1]
            for k in props.MARKETS:  # de fem mest sandsynlige på hvert hold er nok til at kontrollere modellen
                for t in (m["home"], m["away"]):
                    jobs += [(r["subject"], k, .5, None, "over") for r in [r for r in prop_rows(con, m["id"]) if r["market"] == k and r["team"] == t][:5]]
        for subject, market, line, odds, sel in jobs:
            try:
                store(con, estimate(con, m["id"], subject, market, line, odds), sel, "auto", "INSERT OR REPLACE")
                n += 1
            except Unavailable:
                pass
    return n


RANK_DAYS = 14


def priced(con, m):
    """{(emne, marked): {grænse: {bookmaker: {udfald: odds}}}} for en kamp. Kun komplette markeder, så marginen kan fjernes."""
    out = {}
    only = m["league"] in odds_only.LEAGUES
    names = {p["name"]: p["player_id"] for p in goal_squad(con, m)[0]} if m["sport"] == "fodbold" and not only else {}
    rows = con.execute("SELECT * FROM prices WHERE match_id=?", (m["id"],)).fetchall()
    known = prop_rows(con, m["id"]) if any(r["market"] in props.MARKETS for r in rows) else []
    booked = {k: {p["name"]: p["subject"] for p in known if p["market"] == k} for k in props.MARKETS}
    for r in rows:
        subject = r["subject"]
        if r["book"] not in BOOKS:
            continue
        if subject.startswith("navn|"):
            pool = booked.get(r["market"], names)
            hits = [pid for n, pid in pool.items() if scorers.fold(n) == scorers.fold(subject[5:])] or [pid for n, pid in pool.items() if scorers.same(subject[5:], n) or scorers.same(n, subject[5:])]
            if len(hits) != 1:
                continue
            subject = hits[0]
        out.setdefault((subject, r["market"]), {}).setdefault(r["line"], {}).setdefault(r["book"], {})[r["selection"]] = r["odds"]
    for key, lines in list(out.items()):
        kept = {}
        for line, books in lines.items():
            books = {b: o for b, o in books.items() if set(o) == needed(m, key[1]) and (len(o) == 1 or sum(1 / x for x in o.values()) > .98)}
            chance = [dict(zip(o, devig(list(o.values()))[1])) for o in books.values() if len(o) > 1]
            if len(chance) > 1 and max(max(c[s] for c in chance) - min(c[s] for c in chance) for s in chance[0]) > .12:
                continue  # så uenige er bookmakere ikke; et af tallene hører til et andet marked
            if books:
                kept[line] = books
        out[key] = kept
    return {k: v for k, v in out.items() if v}


def main_line(lines, default):
    """Bookmakernes grænse: helst appens egen, ellers den flest har, og derefter den med mest lige odds."""
    if default in lines:
        return default
    # Halve grænser først: ved hele kan indsatsen gå retur, og så siger procenten mindre.
    return min(lines, key=lambda x: (x is not None and x % 1 == 0, -len(lines[x]), min(abs(1 / list(o.values())[0] - 1 / list(o.values())[-1]) for o in lines[x].values()), abs(x or 0)))


def prices(con):
    """Bookmakernes odds til netop de udfald, der står på toplisten."""
    items, shown, market_items = [], {}, []
    for r in con.execute("SELECT DISTINCT match_id, subject, market, line FROM outcomes WHERE match_id IN (SELECT match_id FROM prices)"):
        shown.setdefault(r["match_id"], []).append((r["subject"], r["market"], r["line"]))
    for mid, rows in shown.items():
        m = get_match(con, mid)
        offers, sure = priced(con, m), market_chances(con, m)
        for subject, market, line in rows:
            if (subject, market, line) in sure:
                chance, n = sure[subject, market, line]
                market_items += [[mid, subject, market, line, s, round(p, 5), n] for s, p in chance.items()]
            for book, odds in sorted(offers.get((subject, market), {}).get(line, {}).items()):
                fair = devig(list(odds.values()))[1] if len(odds) > 1 else [None]
                items += [[mid, subject, market, line, sel, BOOKS.get(book, book), o, f and round(f, 5)] for (sel, o), f in zip(odds.items(), fair)]
    seen = con.execute("SELECT MAX(seen) FROM prices").fetchone()[0]
    return dict(updated=seen, items=items, market=market_items)


def wording(m, e, o):
    """Udfaldet i almindeligt sprog, så det kan stå alene i toplisten."""
    kind, sel, unit = e["market"].split(":")[-1], o["selection"], "mål" if m["sport"] == "fodbold" else "point"
    line = "" if e["line"] is None else f"{e['line']:g}".replace(".", ",")
    side = {"over": "over", "under": "under"}.get(sel)
    if e["subject"] == "hold":
        if kind == "vinder":
            return "Uafgjort" if sel == "draw" else f"{m[sel]} vinder"
        if kind == "handicap":
            return f"{o['label']} (handicap)"
        return f"{side.capitalize()} {line} {unit} i kampen" if kind == "total" else f"{m['home' if kind == 'hjemme' else 'away']}: {side} {line} {unit}"
    if m["sport"] == "cykling":
        verb, rest = cycling.MARKETS[e["market"]][0].split(" ", 1)
        return f"{e['label']} {verb.lower()} {'' if sel == 'ja' else 'ikke '}{rest}"
    if e["market"] == scorers.MARKET:
        return f"{e['label']} scorer" + ("" if sel == "over" else " ikke")
    if e["market"] in props.MARKETS:
        return f"{e['label']} {o['label'][0].lower() + o['label'][1:]}"
    title = e["title"]
    return f"{e['label']}: {side} {line} {title[0].lower() + title[1:]}"


def rank(con, days=RANK_DAYS):
    """Beregn samtlige udfald i de kommende kampe til toplisten."""
    rows = []
    for u in upcoming(con, date_to=(date.today() + timedelta(days)).isoformat()):
        m = get_match(con, u["id"])
        if m["sport"] == "cykling":
            jobs = [(r["id"], k, None, None) for r in race_detail(con, m)["riders"] for k in cycling.MARKETS]
        else:
            jobs = [("hold", t["key"], t["line"], t["odds"]) for t in team_markets(con, m)[0]]
        if m["sport"] == "nfl":
            jobs += [(p["player_id"], k, .5 if k == "tds" else math.floor(v) + .5, None) for p in squad(con, m) if p["available"]
                     for k, v in p["markets"].items()]
        if m["sport"] == "nba":
            jobs += [(r["subject"], r["market"], r["line"], None) for r in nba.offered(con, m["id"])]
        if m["sport"] == "fodbold" and m["league"] not in odds_only.LEAGUES:
            jobs += [(p["player_id"], scorers.MARKET, .5, None) for p in goal_squad(con, m)[0]]
        offers, sure, extra = priced(con, m), market_chances(con, m), []
        # Kort og assists: spillere med i mindst 3 af holdets seneste 5 kampe og alle med odds.
        jobs += [(r["subject"], r["market"], .5, None) for r in prop_rows(con, m["id"]) if r["recent"] >= 3 or (r["subject"], r["market"]) in offers]
        for (subject, market), lines in offers.items():  # andre grænser kommer kun med, når der er værdi
            for line, books in lines.items():
                chance, n = sure.get((subject, market, line), ({}, 0))
                if any(units(max(o[s] for o in books.values()), p, n) for s, p in chance.items()):
                    extra.append((subject, market, line, None))
        jobs, done = [(s, k, main_line(offers[s, k], ln), o if main_line(offers[s, k], ln) == ln else None) if (s, k) in offers else (s, k, ln, o) for s, k, ln, o in jobs], set()
        for subject, market, line, odds in jobs + extra:
            if (subject, market, line) in done:
                continue
            done.add((subject, market, line))
            try:
                e = estimate(con, m["id"], subject, market, line, odds)
            except Unavailable:
                continue
            rows += [(today(), m["id"], subject, market, line, o["selection"], wording(m, e, o), round(o["p"], 5), round(o["lo"], 5),
                      round(o["hi"], 5), e["confidence"], o.get("odds"), o.get("fair")) for o in e["options"] if market not in props.MARKETS or o["selection"] == "over"]  # ingen tilbyder "får ikke kort"
    con.execute("DELETE FROM outcomes")
    con.executemany("INSERT INTO outcomes VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    return len(rows)


def outcomes(con):
    """Toplisten fra høj til lav. Kampe, der er begyndt siden beregningen, er udeladt."""
    ms = {m["id"]: {k: m[k] for k in ("id", "sport", "league", "date", "kickoff_utc", "home", "away")} for m in upcoming(con)}
    rows = [r for r in con.execute("SELECT * FROM outcomes ORDER BY p DESC, text, match_id, line") if r["match_id"] in ms]
    return dict(day=rows[0]["day"] if rows else None, days=RANK_DAYS, matches={r["match_id"]: ms[r["match_id"]] for r in rows},
                items=[[r[k] for k in ("match_id", "subject", "market", "line", "selection", "text", "p", "lo", "hi", "confidence", "odds", "fair")] for r in rows])


def units(odds, chance, books):
    """0 (intet spil) uden kendt værdi, ellers 1-5 units: en halv Kelly-indsats, hvor 1 unit er 1 % af spillebeløbet. Samme regler som units() i app.js.
    Chancen er markedets. Modellen tæller ikke med, fordi den ikke har slået bookmakerne i test."""
    if not odds or not chance:
        return 0
    value = chance * odds - 1
    if value < .01 or value > .15:  # over 15 % er næsten altid en fejl eller et forældet odds
        return 0
    return max(1, min(5 if books >= 6 else 4 if books >= 4 else 3, math.floor(50 * value / max(odds - 1, .5) + .5)))


TIP = 1  # fra så mange units er et udfald et forslag


def log_close(con, now=None):
    """Gem Pinnacles aktuelle chance for de forslag, der ikke er begyndt. Den sidste før kampstart bliver stående som slutodds."""
    now = now or db.now()
    seen = con.execute("SELECT MAX(seen) FROM prices").fetchone()[0]
    n, cache = 0, {}
    for t in con.execute("SELECT t.rowid id, t.*, COALESCE(s.start, m.kickoff_utc, t.start) begins FROM tips t JOIN matches m ON m.id=t.match_id LEFT JOIN starts s ON s.match_id=t.match_id WHERE t.status='afventer'").fetchall():
        if not t["begins"] or t["begins"][:16] <= now[:16]:
            continue
        con.execute("UPDATE tips SET start=? WHERE rowid=?", (t["begins"], t["id"]))
        if t["match_id"] not in cache:
            cache[t["match_id"]] = fair_books(con, get_match(con, t["match_id"]))
        p = cache[t["match_id"]].get((t["subject"], t["market"], t["line"]), {}).get("pinnacle", {}).get(t["selection"])
        if p and seen:
            con.execute("UPDATE tips SET close_p=?, close_at=? WHERE rowid=?", (round(p, 4), seen, t["id"]))
            n += 1
    return n


CLOSE = 3  # højst så mange timer før kampstart må målingen være taget for at tælle som slutodds


def close_value(r, now=None):
    """Forslagets værdi målt med slutodds. None, hvis kampen ikke er begyndt, eller Pinnacle ikke havde grænsen til sidst."""
    if not r["close_p"] or not r["start"] or r["start"][:16] > (now or db.now())[:16]:
        return None
    gap = datetime.fromisoformat(r["start"].replace("Z", "+00:00")) - datetime.fromisoformat(r["close_at"])
    return r["odds"] * r["close_p"] - 1 if gap <= timedelta(hours=CLOSE) else None


def agrees(r):
    """Så modellen også værdi til forslagets odds? None uden model eller for forslag fra før, det blev gemt."""
    return None if r["model_p"] is None else r["model_p"] * r["odds"] > 1


def close_sum(rows, now=None):
    """Kræver ikke resultater. Sikkerheden regnes pr. kamp, for flere forslag i samme kamp følges ad."""
    now, games = now or db.now(), {}
    begun = [r for r in rows if r["start"] and r["start"][:16] <= now[:16]]
    for r in begun:
        v = close_value(r, now)
        if v is not None:
            games.setdefault(r["match_id"], []).append(v)
    values, means = [v for g in games.values() for v in g], [float(np.mean(g)) for g in games.values()]
    sure = len(means) >= 30
    wide = 1.96 * float(np.std(means, ddof=1)) / math.sqrt(len(means)) if sure else 0
    return dict(begun=len(begun), n=len(values), games=len(games), mean=sum(values) / len(values) if values else None,
                beat=sum(v > 0 for v in values) / len(values) if values else None,
                lo=float(np.mean(means)) - wide if sure else None, hi=float(np.mean(means)) + wide if sure else None)


def log_units(con):
    """Gem units før kampstart, så de kan holdes op mod facit. Odds gemmes ikke, kun den nødvendige træfsikkerhed i trin på 5 pp.
    Undtagelsen er de få udfald med mindst TIP units: de er appens forslag og låses med odds og units, første gang de opstår.
    Spillerodds findes kun på "ja", så markedets chance er ukendt. De bedste ifølge modellen gemmes for sig (metode 'spiller') som kontrol."""
    books, seen = {}, prices(con)
    if not seen["updated"] or datetime.now(timezone.utc) - datetime.fromisoformat(seen["updated"]) > timedelta(1):
        return 0
    starts = dict(con.execute("SELECT match_id, start FROM starts").fetchall())  # nogle kilder mangler starttid
    for *key, book, odds, _ in seen["items"]:
        books.setdefault(tuple(key), []).append((odds, book))
    sure = {tuple(key): (p, n) for *key, p, n in seen["market"]}
    ms = {m["id"]: m for m in upcoming(con)}
    only = {i for i, m in ms.items() if m["league"] in odds_only.LEAGUES}
    rows, tips = [], []
    for r in con.execute("SELECT * FROM outcomes"):
        m, key = ms.get(r["match_id"]), tuple(r[k] for k in ("match_id", "subject", "market", "line", "selection"))
        # Uden kendt starttid gemmes kun kampe fra i morgen, så intet gemmes efter kampstart.
        begins = m and (starts.get(m["id"]) or m["kickoff_utc"])
        if key not in books or not m or (begins[:16] <= db.now()[:16] if begins else m["date"] <= today()):
            continue
        con.execute("UPDATE tips SET last_odds=? WHERE match_id=? AND subject=? AND market=? AND line IS ? AND selection=? AND status='afventer'", (max(books[key])[0], *key))
        if key not in sure:
            odds, book = max(books[key])
            if r["subject"] != "hold" and 0 < r["p"] * odds - 1 <= .15:  # samme grænser som fanen Spillere
                tips.append((db.now(), *key, r["text"], 1, round(r["p"], 4), odds, book, odds, "spiller", None, r["p"] * odds))
            continue
        (odds, book), (chance, count) = max(books[key]), sure[key]
        n = units(odds, chance, count)
        if n >= TIP:
            own = None if r["match_id"] in only or r["subject"].startswith("nb|") else round(r["p"], 4)  # uden model er r["p"] bookmakernes chance
            tips.append((db.now(), *key, r["text"], n, round(chance, 4), odds, book, odds, "marked", own, chance * odds))
        rows.append((*key, n, round(chance, 3), max(.05, round(20 / odds) / 20), "marked"))
    con.executemany("DELETE FROM unit_log WHERE status='afventer' AND match_id=?", {(r[0],) for r in rows})
    con.executemany("INSERT INTO unit_log(match_id,subject,market,line,selection,units,p,need,method) VALUES(?,?,?,?,?,?,?,?,?)", rows)
    # Kun ét forslag pr. marked i en kamp. Det første står fast, også hvis units eller odds ændrer sig.
    con.executemany("INSERT OR IGNORE INTO tips(created_at,match_id,subject,market,line,selection,text,units,p,odds,book,last_odds,method,model_p) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", [t[:-1] for t in sorted(tips, key=lambda t: (-t[7], -t[-1]))])
    log_close(con)
    return len(rows)


def tip_sum(rows):
    """Indsats og resultat i units. Annullerede spil giver indsatsen retur og tæller ikke med."""
    done = [r for r in rows if r["status"] in ("ramt", "ikke ramt")]
    won = sum(r["status"] == "ramt" for r in done)
    return dict(saved=len(rows), settled=len(done), hits=won, staked=sum(r["units"] for r in done),
                profit=sum(r["units"] * (r["odds"] - 1 if r["status"] == "ramt" else -1) for r in done),
                need=sum(1 / r["odds"] for r in done) / len(done) if done else None)


def history(con):
    """Appens egne forslag med resultat, nyeste kamp først."""
    items = [dict(r) for r in con.execute("SELECT t.*, m.home, m.away, m.date, m.kickoff_utc, m.league, m.sport FROM tips t JOIN matches m ON m.id=t.match_id "
                                          "ORDER BY m.date DESC, m.kickoff_utc DESC, t.units DESC, t.text")]
    kinds = {"vinder": "Vinder", "total": "Samlet antal mål eller point", "handicap": "Handicap", "hjemme": "Et holds mål eller point", "ude": "Et holds mål eller point"}
    players, items = [r for r in items if r["method"] == "spiller"], [r for r in items if r["method"] != "spiller"]
    by_units = lambda r: f"{r['units']} unit{'s' if r['units'] > 1 else ''}"
    split = lambda f: [dict(name=k, **tip_sum([r for r in items if f(r) == k])) for k in sorted({f(r) for r in items}, reverse=f is by_units)]
    for r in items:
        r["close"] = close_value(r)
        r["agree"] = agrees(r)
    shown, items = items, [r for r in items if r["method"] == "marked"]
    old = [r for r in shown if r["method"] != "marked"]
    return dict(least=TIP, items=shown, players=tip_sum(players), total=tip_sum(items), old=len(old), close=[dict(name=k, **close_sum(v)) for k, v in (("Forslag med units", items), ("Heraf: modellen enig", [r for r in items if r["agree"]]), ("Heraf: modellen uenig", [r for r in items if r["agree"] is False]), ("Spillerodds uden units", players), ("Gammel metode", old)) if v or v is items], groups=([dict(title="Metode", rows=[
        dict(name="Ny: mod markedet", **tip_sum(items)), dict(name="Gammel: modellen", **tip_sum(old))])] if old else []) + [
        dict(title="Units", rows=split(by_units)), dict(title="Sport", rows=split(lambda r: dict(fodbold="Fodbold", nba="NBA", nfl="NFL").get(r["sport"], r["sport"]))), dict(title="Liga", rows=split(lambda r: r["league"])),
        dict(title="Type spil", rows=split(lambda r: kinds.get(r["market"].split(":")[-1], "Spillere")))])


def unit_record(con):
    """Har 5 units klaret sig bedre end 1? Træfsikkerhed mod den, der skal til for at gå i nul."""
    return [dict(r) for r in con.execute(
        "SELECT units, COUNT(*) saved, SUM(status IN ('ramt','ikke ramt')) settled, AVG(CASE WHEN status='ramt' THEN 1.0 WHEN status='ikke ramt' THEN 0.0 END) hit_rate, "
        "AVG(CASE WHEN status IN ('ramt','ikke ramt') THEN p END) mean_p, AVG(CASE WHEN status IN ('ramt','ikke ramt') THEN need END) need "
        "FROM unit_log WHERE method='marked' GROUP BY units ORDER BY units DESC")]


def track_record(con):
    out = {}
    for r in con.execute("SELECT subject, market, p, status FROM predictions WHERE kind='auto'"):
        g = out.setdefault("Hold" if r["subject"] == "hold" else "Cykelryttere" if r["subject"].startswith("cy|") else {"kort": "Kort i fodbold", "assist": "Assists i fodbold"}.get(r["market"], "Målscorere i fodbold") if r["subject"].startswith("fb|") else "NFL-spillere", dict(saved=0, settled=0, _b=0, _p=0, hits=0))
        g["saved"] += 1
        if r["status"] in ("ramt", "ikke ramt"):
            y = r["status"] == "ramt"
            g["settled"] += 1
            g["hits"] += y
            g["_p"] += r["p"]
            g["_b"] += (r["p"] - y) ** 2
    return [dict(group=k, saved=g["saved"], settled=g["settled"], brier=g["_b"] / g["settled"] if g["settled"] else None,
                 mean_p=g["_p"] / g["settled"] if g["settled"] else None,
                 hit_rate=g["hits"] / g["settled"] if g["settled"] else None) for k, g in out.items()]


def my_bets(bets):
    """Brugerens egne spil i kroner. Annullerede giver indsatsen retur og tæller ikke med."""
    def total(rows):
        done = [r for r in rows if r["status"] in ("ramt", "ikke ramt")]
        return dict(saved=len(rows), settled=len(done), hits=sum(r["status"] == "ramt" for r in done), staked=sum(r["stake"] for r in done),
                    profit=sum(r["stake"] * (r["odds"] - 1 if r["status"] == "ramt" else -1) for r in done),
                    need=sum(1 / r["odds"] for r in done) / len(done) if done else None, open=sum(r["stake"] for r in rows if r["status"] == "afventer"),
                    waiting=sum(r["status"] == "afventer" for r in rows))
    split = lambda f: [dict(name=k, **total([r for r in bets if f(r) == k])) for k in sorted({f(r) for r in bets})]
    sport = dict(fodbold="Fodbold", nba="NBA", nfl="NFL", cykling="Cykling")
    return dict(total=total(bets), groups=[
        dict(title="Appens units, da du spillede", rows=split(lambda r: "Ukendt" if r["units"] is None else f"{r['units']} unit{'s' if r['units'] > 1 else ''}" if r["units"] else "Intet spil")),
        dict(title="Sport", rows=split(lambda r: sport.get(r["sport"], r["sport"]))), dict(title="Bookmaker", rows=split(lambda r: r["book"] or "Ikke angivet"))] if bets else [])


def my_list(con):
    items = [dict(r) | dict(text=json.loads(r["detail"])["text"]) for r in con.execute(
        "SELECT p.*, m.home, m.away, m.date, m.kickoff_utc, m.sport, m.league FROM predictions p JOIN matches m ON m.id=p.match_id WHERE p.kind='bruger' "
        "ORDER BY p.id DESC")]
    done = [i for i in items if i["status"] in ("ramt", "ikke ramt") and i["stake"] is None]
    return dict(items=items, bets=my_bets([i for i in items if i["stake"] is not None]), settled=len(done),
                brier=sum((i["p"] - (i["status"] == "ramt")) ** 2 for i in done) / len(done) if done else None)


# ---------- Hold, spiller, søgning, status ----------
def team_page(con, name, league):
    if league in odds_only.LEAGUES:
        raise NotFound("Appen har kun odds for denne liga og ingen holdsider")
    r = con.execute("SELECT MAX(season) s FROM matches WHERE league=? AND (home=? OR away=?)", (league, name, name)).fetchone()
    if not r["s"]:
        raise NotFound("Holdet findes ikke")
    season = r["s"]
    games = [m for m in season_games(con, league, season, "9999") if name in (m["home"], m["away"])]
    strip = lambda m: {k: v for k, v in m.items() if k != "extra"}
    ps = [dict(p) for p in con.execute(
        f"SELECT g.player_id, p.name, p.pos, COUNT(*) games, AVG(snap) snap, {','.join(f'AVG({s}) {s}' for s in db.STATS)} "
        "FROM player_games g JOIN players p USING(player_id) WHERE g.season=? AND p.team=? GROUP BY g.player_id "
        "ORDER BY snap DESC", (season, name))] if league == "NFL" else []
    return dict(team=name, league=league, season=season, sources=LEAGUE_SOURCES[league], players=ps,
                form=team_form(con, name, league, season, (date.today() + timedelta(1)).isoformat()),
                upcoming=[strip(m) for m in games if m["home_goals"] is None and m["date"] >= today() and "undated" not in m["extra"]][:5],
                results=[strip(m) for m in reversed(games) if m["home_goals"] is not None])


def player_page(con, pid):
    if pid.startswith("nb|"):
        raise NotFound("Appen har ingen sider om NBA-spillere endnu")
    if pid.startswith("cy|"):
        return rider_page(con, pid)
    if pid.count("|") >= 3:
        return goal_page(con, pid)
    p = con.execute("SELECT * FROM players WHERE player_id=?", (pid,)).fetchone()
    games = [dict(r) | dict(home=r["mhome"] == r["team"]) for r in con.execute(
        "SELECT g.*, m.home mhome, m.round FROM player_games g JOIN matches m ON m.id=g.match_id WHERE player_id=? "
        "ORDER BY g.date", (pid,))]
    if not p or not games:
        raise NotFound("Spilleren findes ikke")
    season = con.execute("SELECT MAX(season) FROM player_games").fetchone()[0]
    now = [g for g in games if g["season"] == season]
    prev = [g for g in games if g["season"] == previous(season)]

    def avg(gs):
        return dict(n=len(gs), snap=sum(g["snap"] or 0 for g in gs) / len(gs) if gs else None,
                    **{s: sum(g[s] for g in gs) / len(gs) if gs else None for s in db.STATS})
    markets = {k: mk.label for k, mk in players.MARKETS.items() if p["pos"] in mk.positions}
    main = {"QB": "passing_yards", "RB": "rushing_yards"}.get(p["pos"], "receiving_yards")
    nxt = con.execute("SELECT id, date, home, away, round FROM matches WHERE league='NFL' AND home_goals IS NULL AND date>=? "
                      "AND ? IN (home, away) ORDER BY date LIMIT 1", (today(), p["team"])).fetchone()
    inj = injury(con, pid, season, nxt["round"]) if nxt else None
    return dict(player=dict(p), season=season, previous=previous(season), games=now, markets=markets, main=main,
                next=dict(nxt) if nxt else None, note=availability(p, inj, nxt["round"])[1] if nxt else "",
                summary=[("Seneste 5", avg(now[-5:])), ("Seneste 10", avg(now[-10:])), (f"Sæson {season}", avg(now)),
                         ("Hjemme", avg([g for g in now if g["home"]])), ("Ude", avg([g for g in now if not g["home"]])),
                         (f"Sæson {previous(season)}", avg(prev))])


def search(con, q):
    q = fold(q.strip())
    if len(q) < 2:
        return []
    out = [dict(kind="hold", key=f"{r[1]}|{r[0]}", label=r[0], sub=r[1]) for r in con.execute(
        "SELECT DISTINCT home, league FROM matches WHERE date>=? AND sport<>'cykling' AND source<>'propline' ORDER BY home",
        ((date.today() - timedelta(200)).isoformat(),)) if q in fold(r[0])]
    out += [dict(kind="spiller", key=r[0], label=r[1], sub=f"{r[2]}, {r[3]}") for r in con.execute(
        "SELECT p.player_id, p.name, p.pos, p.team FROM players p JOIN player_games g USING(player_id) WHERE p.team IS NOT NULL "
        "GROUP BY p.player_id ORDER BY COUNT(*) DESC") if q in fold(r[1])]
    data = goal_data(con)
    newest = {l: max(s for x, s, _ in data.games if x == l) for l in {k[0] for k in data.games}}
    found = [(sum(g["by"].get(n, 0) for g in gs), n, t, l) for (l, s, t), gs in data.games.items() if s == newest[l]
             for n in {n for g in gs for n in g["by"]} if q in fold(n) or scorers.fold(q) in scorers.fold(n)]
    out += [dict(kind="spiller", key=scorers.player_id(l, t, n), label=n, sub=f"{t}, {l}") for _, n, t, l in sorted(found, reverse=True)[:8]]
    shown = {o["key"] for o in out}
    out += [dict(kind="spiller", key=r["subject"], label=r["name"], sub=f"{r['team']}, {r['subject'].split('|')[1]}") for r in con.execute("SELECT subject, name, team, MAX(games) FROM props GROUP BY subject ORDER BY 4 DESC, name")
            if r["subject"] not in shown and (q in fold(r["name"]) or scorers.fold(q) in scorers.fold(r["name"]))][:8]
    out = out[:14]
    out += [dict(kind="kamp", key=m["id"], label=f"{m['home']} – {m['away']}", sub=m["league"]) for m in upcoming(con, sport="fodbold") if m["league"] in odds_only.LEAGUES and (q in fold(m["home"]) or q in fold(m["away"]))][:4]
    out += [dict(kind="kamp", key=m["id"], label=m["home"], sub=f"WorldTour, {m['season']}") for m in upcoming(con, sport="cykling") if q in fold(m["home"])][:4]
    races = race_data(con)
    starts = {}
    for r in races.races:
        for i in r["field"]:
            starts[i] = starts.get(i, 0) + 1
    hits = sorted((i for i in starts if scorers.fold(q) in scorers.fold(races.names.get(i, ""))), key=lambda i: (-starts[i], races.names[i]))
    return out + [dict(kind="spiller", key=f"cy|{i}", label=races.names[i], sub="Cykelrytter, WorldTour") for i in hits[:6]]


def status(con):
    out = []
    for s in con.execute("SELECT id,name,url,terms,description,last_checked,last_updated,status FROM sources"):
        if s["id"] not in SOURCE_NAME:
            continue
        out.append(dict(s))
    cover = [dict(r) | dict(sources=LEAGUE_SOURCES[r["league"]]) for r in con.execute(
        "SELECT league, season, COUNT(home_goals) played, MAX(CASE WHEN home_goals IS NOT NULL THEN date END) latest, "
        "SUM(home_goals IS NULL AND date<?) missing, SUM(extra LIKE '%undated%' AND home_goals IS NOT NULL) undated FROM matches m "
        "WHERE source<>'propline' AND season=(SELECT MAX(season) FROM matches WHERE league=m.league AND (sport<>'cykling' OR home_goals IS NOT NULL)) GROUP BY league ORDER BY league", (today(),))]
    for c in cover:
        c["stale"] = c["missing"] > teams.max_missing(c["played"])
        gs = [g for (l, s, _), v in goal_data(con).games.items() if (l, s) == (c["league"], c["season"]) for g in v]
        c["scorers"] = scorers.coverage(gs) if gs else None
    return dict(sources=out, coverage=cover, checks=checks(con), now=db.now())


def checks(con, now=None):
    """Appens eget eftersyn. ok=False betyder, at brugeren bør gøre noget; korte udfald klarer appen selv."""
    now = now or datetime.now(timezone.utc)
    ago = lambda days: (now.date() - timedelta(days)).isoformat()
    out = []
    bad = [r["name"] for r in con.execute("SELECT * FROM sources") if r["id"] in SOURCE_NAME and r["status"] != "ok"
           and (not r["last_ok"] or now - datetime.fromisoformat(r["last_ok"]) > timedelta(1))]
    out.append(dict(id="kilder", ok=not bad, title="Kilder", text=f"Fejl i over et døgn: {', '.join(bad)}. Få koden rettet." if bad
                    else "Alle kilder kan hentes."))
    late, gone = [], []
    for r in con.execute("SELECT league, MAX(date) last, SUM(date>=?) ahead FROM matches WHERE source<>'propline' GROUP BY league ORDER BY league", (now.date().isoformat(),)):
        season = "season=(SELECT MAX(season) FROM matches WHERE league=? AND home_goals IS NOT NULL)"
        played, missing = con.execute(f"SELECT COUNT(home_goals), SUM(home_goals IS NULL AND date<?) FROM matches WHERE league=? AND {season}",
                                      (ago(5), r["league"], r["league"])).fetchone()
        if (missing or 0) > teams.max_missing(played):
            late.append(r["league"])
        if not r["ahead"] and r["last"] < ago(150):  # længere end nogen af ligaernes pauser uden program
            gone.append(r["league"])
    out.append(dict(id="resultater", ok=not late, title="Resultater", text=f"Resultater mangler efter fem dage: {', '.join(late)}." if late
                    else "Ingen liga er mere end fem dage bagud."))
    out.append(dict(id="saeson", ok=not gone, title="Ny sæson", text=f"Den nye sæson er ikke fundet: {', '.join(gone)}. Få koden tilpasset." if gone
                    else "Alle ligaer er i gang eller i normal pause."))
    record = [g for g in track_record(con) if g["settled"]]
    off = [g for g in record if g["settled"] >= 200 and abs(g["mean_p"] - g["hit_rate"]) > .07]
    pc = lambda v: f"{v * 100:.0f} %"
    out.append(dict(id="model", ok=not off, title="Modellens træfsikkerhed", text="; ".join(
        f"{g['group']}: ventede {pc(g['mean_p'])}, ramte {pc(g['hit_rate'])}" for g in off) + ". Stol mindre på disse vurderinger." if off
        else f"{sum(g['settled'] for g in record)} vurderinger er afgjort. Der kræves mindst 200 i en gruppe, før den bedømmes."
        if not any(g["settled"] >= 200 for g in record) else "Vurderingerne passer med udfaldene indtil nu."))
    return out


def update_due(con, source, now=None):
    """Dagligt, men hver 3. time i dagene omkring kampe i kildens sport. Appen opdateres cirka hver time."""
    now = now or datetime.now(timezone.utc)
    r = con.execute("SELECT last_checked, status FROM sources WHERE id=?", (source,)).fetchone()
    if not r or not r[0]:
        return True
    if source == "propline":  # oddsene ligger ikke i den offentliggjorte database, så de hentes ved hver opdatering
        return now - datetime.fromisoformat(r[0]) >= timedelta(minutes=5)
    d = now.date()
    leagues = [k for k, v in LEAGUE_SOURCES.items() if source in v]
    near = con.execute(f"SELECT 1 FROM matches WHERE league IN ({','.join('?' * len(leagues))}) AND date BETWEEN ? AND ? LIMIT 1",
                       (*leagues, (d - timedelta(1)).isoformat(), (d + timedelta(5 if source == "wikidata" else 1)).isoformat())).fetchone()
    return now - datetime.fromisoformat(r[0]) >= timedelta(
        hours=.5 if (r[1] or "").startswith("fejl") else 2.8 if near else 24)  # lidt under 3, så små forsinkelser ikke koster en hel time
