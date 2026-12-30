"""PropLine: aktuelle odds fra Danske Spil (Oddset), Unibet og, når de leveres, Bet25. Superligaen er ikke med hos PropLine. Kræver en gratis nøgle i miljøvariablen PROPLINE_KEY.

Vilkårene tillader, at enkelte odds vises i appen, men ikke at de udgives som datasæt. Derfor gemmes kun de nyeste
odds, og publish.py fjerner dem fra den database, som kan hentes.
"""
import os
from datetime import date, datetime, timedelta, timezone

from .. import db, market, nba
from ..service import BOOKS, MARKET, needed
from ..stats import american
from .base import Source
from .names import resolve

MAX_AGE = 45  # minutter. Gamle odds kan ligne værdi, som ikke findes mere
CORE = 150     # så mange kald skal være tilbage i dag, før de ekstra ligaer hentes
API = "https://api.prop-line.com/v1/sports/"
SPORTS = {"Premier League": "soccer_epl", "LaLiga": "soccer_la_liga", "Serie A": "soccer_serie_a", "Bundesliga": "soccer_bundesliga", "A-League": "soccer_a_league", "NBA": "basketball_nba", "NFL": "football_nfl"}
NFL = dict(ARI="Arizona Cardinals", ATL="Atlanta Falcons", BAL="Baltimore Ravens", BUF="Buffalo Bills", CAR="Carolina Panthers", CHI="Chicago Bears",
           CIN="Cincinnati Bengals", CLE="Cleveland Browns", DAL="Dallas Cowboys", DEN="Denver Broncos", DET="Detroit Lions", GB="Green Bay Packers",
           HOU="Houston Texans", IND="Indianapolis Colts", JAX="Jacksonville Jaguars", KC="Kansas City Chiefs", LA="Los Angeles Rams", LAC="Los Angeles Chargers",
           LV="Las Vegas Raiders", MIA="Miami Dolphins", MIN="Minnesota Vikings", NE="New England Patriots", NO="New Orleans Saints", NYG="New York Giants",
           NYJ="New York Jets", PHI="Philadelphia Eagles", PIT="Pittsburgh Steelers", SEA="Seattle Seahawks", SF="San Francisco 49ers", TB="Tampa Bay Buccaneers",
           TEN="Tennessee Titans", WAS="Washington Commanders")
SHORT = {"Inter": "FC Internazionale Milano", "Inter Milan": "FC Internazionale Milano", "Bayern Munich": "FC Bayern München", "FC Cologne": "1. FC Köln", "Cologne": "1. FC Köln", "1. FC Cologne": "1. FC Köln",
         "Deportivo": "RC Deportivo La Coruña", "Deportivo La Coruna": "RC Deportivo La Coruña"}


# Spillermarkeder med over og under. NFL vurderes af appens model, NBA af de andre bookmakere.
PLAYER = {"NBA": {v[1]: k for k, v in nba.MARKETS.items()},
          "NFL": dict(player_pass_yds="passing_yards", player_pass_tds="passing_tds", player_pass_attempts="attempts", player_rush_yds="rushing_yards",
                      player_rush_attempts="carries", player_reception_yds="receiving_yards", player_receptions="receptions")}


def team(name, league, known):
    if league == "NFL":
        return next((k for k, v in NFL.items() if v == name), None)
    return SHORT[name] if SHORT.get(name) in known else resolve(name, known)


def parse(event, league, known=()):
    """[(emne, marked, grænse, udfald, bookmaker, odds)]. Alt, der ikke entydigt er et af appens markeder, springes over."""
    stat, sides, out = "goals" if league not in ("NBA", "NFL") else "points", {event["home_team"]: "home", event["away_team"]: "away", "Draw": "draw"}, []
    for b in event.get("bookmakers", []):
        for mk in sorted(b["markets"], key=lambda x: x.get("line_type") != "main") if b["key"] in BOOKS or b["key"] in MARKET else []:
            if mk.get("period") or mk.get("suspended_at") or old(b, mk):
                continue
            total = "total"
            if mk.get("team"):  # holdets egne mål eller point, ikke kampens
                whose = sides.get(mk["team"]) or next((s for s, k in (("home", "home_team"), ("away", "away_team")) if known and team(mk["team"], league, known) == team(event[k], league, known)), None)
                if mk["key"] != "totals" or whose not in ("home", "away"):
                    continue
                total = "hjemme" if whose == "home" else "ude"
            for o in mk["outcomes"]:
                name, who, line, price = o["name"], o.get("description"), o.get("point"), o.get("price")
                if not price or abs(price) < 100:
                    continue
                odds, side = round(american(price), 2), o.get("side") or sides.get(name)
                if odds <= 1:
                    continue
                if mk["key"] == "h2h" and side:
                    out.append(("hold", f"{stat}:vinder", None, side, b["key"], odds))
                elif mk["key"] == "totals" and line is not None and not who and name in ("Over", "Under"):
                    out.append(("hold", f"{stat}:{total}", line, name.lower(), b["key"], odds))
                elif mk["key"] == "spreads" and line is not None and side in ("home", "away"):
                    out.append(("hold", f"{stat}:handicap", line if side == "home" else -line + 0., side, b["key"], odds))
                elif mk["key"] in PLAYER.get(league, {}) and who and name in ("Over", "Under") and line is not None and line % 1 == .5:
                    out.append((f"sp|{o.get('player_id') or ''}|{who}", PLAYER[league][mk["key"]], line, name.lower(), b["key"], odds))
                elif mk["key"] == "anytime_goal_scorer" and stat == "goals" and name not in ("No", "Under") and line in (None, .5):
                    player = who if name in ("Yes", "Over") else name
                    if player and side is None:
                        out.append((f"navn|{player}", "maal", .5, "over", b["key"], odds))
                elif mk["key"] in ("player_cards", "player_assists") and stat == "goals" and b["key"] in BOOKS and name not in ("No", "Under") and line in (None, .5):
                    player = who if name in ("Yes", "Over") or name.startswith("1+") else name
                    if player and side is None and not name.startswith("2+"):
                        out.append((f"navn|{player}", "kort" if mk["key"] == "player_cards" else "assist", .5, "over", b["key"], odds))
    first = {}  # samme udfald to gange: hovedmarkedet står først og gælder
    for r in out:
        first.setdefault(r[:5], r)
    return [r for r in first.values() if r[2] is None or r[2] * 2 == round(r[2] * 2)]  # kvarte asiatiske grænser kan modellen ikke vurdere


def athletes(rows, squad=None):
    """Saml bookmakernes stavemåder til én spiller. squad: {spiller-id: navn} for NFL-kampens hold; ellers bruges kildens id.
    Kun grænser, som en af brugerens bookmakere har, beholdes. Returnerer (rækker, {emne: navn}, navne uden match)."""
    ids, names, strange = {}, {}, set()
    for r in rows:
        if r[0].startswith("sp|"):
            _, pid, who = r[0].split("|", 2)
            if pid:
                ids.setdefault(nba.key(who), pid)
                if r[4] in BOOKS or pid not in names:
                    names[pid] = who
    by = {}
    for pid, name in (squad or {}).items():
        by.setdefault(nba.key(name), []).append(pid)

    def subject(raw):
        _, pid, who = raw.split("|", 2)
        k = nba.key(who)
        if squad is None:
            pid = pid or ids.get(k) or k
            names.setdefault(pid, who)
            return f"nb|{pid}"
        hits = by.get(k) or [p for x, ps in by.items() if x.split()[-1:] == k.split()[-1:] and x[:1] == k[:1] for p in ps]
        if len(hits) == 1:
            return hits[0]
    out = {}
    for r in rows:
        s = subject(r[0]) if r[0].startswith("sp|") else r[0]
        if not s and r[4] in BOOKS:
            strange.add(r[0].split("|", 2)[2])
        if s:
            out.setdefault((s, *r[1:5]), (s, *r[1:]))
    own = {r[:3] for r in out.values() if r[4] in BOOKS}
    player = lambda r: r[1] in PLAYER["NFL"].values() or r[1] in nba.MARKETS
    return [r for r in out.values() if not player(r) or r[:3] in own], {f"nb|{k}": v for k, v in names.items()}, strange


def old(b, mk):
    seen = mk.get("last_update") or b.get("last_update")
    return bool(seen) and datetime.now(timezone.utc) - datetime.fromisoformat(seen) > timedelta(minutes=MAX_AGE)


def match_of(event, league, known, upcoming):
    home, away = (team(event[k], league, known) for k in ("home_team", "away_team"))
    slack = 1 if league in ("NBA", "NFL") else 4  # fodboldhold mødes kun én gang på hver bane i perioden, og datoen kan være foreløbig
    day = datetime.fromisoformat(event["commence_time"]).date()
    hits = [m for m in upcoming if (m["home"], m["away"]) == (home, away) and abs((date.fromisoformat(m["date"]) - day).days) <= slack]
    return hits[0]["id"] if len(hits) == 1 else None


class PropLine(Source):
    def update(self, client, log=print):
        head, rows, missing, failed, names, strange, starts, r = {"X-API-Key": os.environ["PROPLINE_KEY"]}, [], [], [], {}, set(), {}, None
        end = (date.today() + timedelta(16)).isoformat()
        for league, sport in SPORTS.items():
            with db.connect() as con:
                upcoming = [dict(m) for m in con.execute("SELECT id, home, away, date, season FROM matches WHERE league=? AND home_goals IS NULL AND date BETWEEN ? AND ?",
                                                         (league, (date.today() - timedelta(1)).isoformat(), end))]
                known = {t for m in con.execute("SELECT home, away FROM matches WHERE league=? AND season=(SELECT MAX(season) FROM matches WHERE league=?)",
                                                (league, league)) for t in m}
            if not upcoming:
                continue
            r = client.get(f"{API}{sport}/odds", headers=head, params=dict(markets="h2h,totals,spreads" + ("," + ",".join(PLAYER[league]) if league in PLAYER else ",anytime_goal_scorer,player_cards,player_assists"),
                                                                        bookmakers=",".join([*BOOKS, *MARKET])))
            if r.status_code in (401, 403, 429):
                raise RuntimeError(f"PropLine afviste nøglen eller kvoten er brugt (HTTP {r.status_code})")
            if r.status_code != 200:
                failed.append(f"{league} (HTTP {r.status_code})")
                continue
            for e in r.json():
                if e.get("live") or e.get("is_outright") or not e.get("away_team"):
                    continue
                got = parse(e, league, known)
                if not got or datetime.fromisoformat(e["commence_time"]).date().isoformat() > end:
                    continue
                mid = match_of(e, league, known, upcoming)
                if mid:
                    starts[mid] = datetime.fromisoformat(e["commence_time"]).astimezone(timezone.utc).isoformat(timespec="seconds")
                    if league in PLAYER:
                        with db.connect() as con:
                            squad = {p["player_id"]: p["name"] for p in con.execute("SELECT p.player_id, p.name FROM players p JOIN matches m ON p.team IN (m.home, m.away) WHERE m.id=?", (mid,))} if league == "NFL" else None
                        got, who, odd = athletes(got, squad)
                        names |= who
                        strange |= odd
                    rows += [(mid, *x) for x in got]
                else:
                    missing.append(f"{e['home_team']} – {e['away_team']}")
        left, extra = int(r.headers.get("x-daily-remaining", 10 ** 6)) if r is not None else 10 ** 6, {}
        for league, (sport, _) in market.LEAGUES.items():  # kun til odds: kampen oprettes, når en af brugerens bookmakere har den
            if left < CORE:
                log(f"[propline] kun {left} kald tilbage i dag, så {league} og resten af de ekstra ligaer venter")
                break
            r = client.get(f"{API}{sport}/odds", headers=head, params=dict(markets="h2h,totals,spreads", bookmakers=",".join([*BOOKS, *MARKET])))
            left = int(r.headers.get("x-daily-remaining", left))
            if r.status_code != 200:
                failed.append(f"{league} (HTTP {r.status_code})")
                continue
            for e in r.json():
                if e.get("live") or e.get("is_outright") or not e.get("away_team") or not date.today() <= market.begins(e).date() <= date.fromisoformat(end):
                    continue
                got = parse(e, league)
                if any(x[4] in BOOKS for x in got):
                    with db.connect() as con:
                        mid = market.match(con, league, e)
                    starts[mid] = market.begins(e).isoformat(timespec="seconds")
                    extra[league] = extra.get(league, 0) + 1
                    rows += [(mid, *x) for x in got]
        if failed and not rows:
            raise RuntimeError(f"Ingen odds hentet: {', '.join(failed)}")
        with db.connect() as con:
            con.execute("DELETE FROM prices")
            con.executemany("INSERT OR REPLACE INTO prices VALUES(?,?,?,?,?,?,?,?)", [(*r, db.now()) for r in rows])
            con.execute("DELETE FROM starts")
            con.executemany("INSERT INTO starts VALUES(?,?)", starts.items())
            n = nba.refresh(con, names, BOOKS, MARKET)
            k = market.refresh(con, BOOKS, MARKET, needed)
        log(f"[propline] spillerodds: NFL {len({(r[0], r[1]) for r in rows if r[2] in PLAYER['NFL'].values()})} spillere, uden match: {sorted(strange) or 'ingen'}; NBA {len({(r[0], r[1]) for r in rows if r[2] in nba.MARKETS})} spillere, {n} grænser vurderet")
        log(f"[propline] ekstra ligaer: {extra or 'ingen kampe'}, {k} grænser vurderet. Kald tilbage i dag: {left}")
        log(f"[propline] {len(rows)} odds i {len({r[0] for r in rows})} kampe. Uden match: {missing or 'ingen'}. Fejlede: {failed or 'ingen'}")
        return bool(rows)


SOURCE = PropLine("propline", "PropLine", "https://prop-line.com", "Vilkår: enkelte odds og beregninger på kampstatistik må vises på hjemmesider, men data må ikke udgives som datasæt. Ikke open source. Gratis plan. "
                  "PropLine indsamler selv oddsene fra bookmakerne.", "Odds fra Oddset (Danske Spil) og Unibet (international udgave) før kampstart. Markedets chance er beregnet ud fra Pinnacle og op til 11 andre bookmakere og børser. Superligaen er ikke med. Desuden kampprogram, odds og resultater for 13 fodboldligaer og turneringer, som appen ikke har en model for. Desuden spillerodds til fodbold, NBA og NFL og facit til de NBA-spillere, appen vurderer, samt kort, assists og spilletid pr. spiller i de fem andre fodboldligaer, som PropLine samler fra ESPN; appen viser kun beregninger på dem")
