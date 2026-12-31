"""TESTDATA: alle hold, spillere og tal her er opdigtede og bruges kun i automatiske test."""
import json
import gzip
import sqlite3
import zipfile
import math
import random
import shutil
import subprocess
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
import numpy as np
import pytest

from app import alarm, cycling, db, players, publish, web, scorers, service, teams
from app.sources import base, names, nflverse, openfootball, openligadb, wikidata, wikipedia
from app.stats import Unavailable, american, devig, nb_pmf, nb_tail

TEAMS = [f"TEST {c}" for c in "ABCDEFGH"]
SEASON = str(nflverse.current_season(date.today()))


# ---------- Beregninger ----------
def test_distribution():
    rng = np.random.default_rng(0)
    mu, a, b = 60., 10., .1
    size = mu / (a + b * mu)
    x = rng.negative_binomial(size, size / (size + mu), 300_000)
    assert x.var() == pytest.approx((1 + a) * mu + b * mu ** 2, rel=.02)
    for line in (30.5, 65.5, 120.5):
        assert nb_tail(mu, a, b, line) == pytest.approx((x > line).mean(), abs=.004)
    assert nb_tail(1.3, 0, 0, 1.5) == pytest.approx(1 - math.exp(-1.3) * 2.3, abs=1e-5)
    assert nb_pmf(1.3, 0, 30).sum() == pytest.approx(1)


def test_odds():
    margin, fair = devig([2.0, 1.8])
    assert margin == pytest.approx(1 / 2 + 1 / 1.8 - 1) and sum(fair) == pytest.approx(1)
    assert american(-166) == pytest.approx(1.602, abs=.001) and american(140) == pytest.approx(2.4)
    with pytest.raises(ValueError):
        devig([1, 2])


def test_team_probabilities():
    prm = teams.Params()
    p = teams.probabilities("goals", 1.5, 1.1, 0, prm, "vinder", None)
    assert sum(p.values()) == pytest.approx(1, abs=1e-6)
    level = teams.probabilities("goals", 1.5, 1.1, 0, prm, "handicap", 0)  # uafgjort = pengene tilbage
    assert level["home"] == pytest.approx(p["home"] / (p["home"] + p["away"]))
    half = teams.probabilities("goals", 1.5, 1.1, 0, prm, "handicap", -.5)
    assert half["home"] == pytest.approx(p["home"], abs=1e-6)
    lam = 2.6
    assert teams.probabilities("goals", 1.5, 1.1, 0, prm, "total", 2.5)["under"] == pytest.approx(
        math.exp(-lam) * (1 + lam + lam ** 2 / 2), abs=1e-4)
    assert teams.probabilities("points", 24, 21, 0, prm, "handicap", -3)["home"] == pytest.approx(.5)


def test_ratings_find_strong_team():
    rnd, games = random.Random(1), []
    for r in range(14):
        o = TEAMS[:]
        rnd.shuffle(o)
        for h, a in zip(o[::2], o[1::2]):
            g = lambda t: 3 if t == "TEST A" else 1
            games.append(dict(home=h, away=a, home_goals=g(h), away_goals=g(a), extra={}, date=f"2026-01-{r + 1:02d}"))
    R = teams.Ratings(games, "goals", teams.Params())
    assert R.att[R.names["TEST A"]] == max(R.att) and R.expected("TEST A", "TEST B")[0] > 2


# ---------- Kilder ----------
def test_openfootball():
    base = dict(round="Matchday 3", team1="Arsenal FC", team2="Hull City AFC", time="15:00")
    rows = list(openfootball.parse({"matches": [
        dict(base, date="2026-09-05", score=[0, 0]), dict(base, date="2026-12-05"),
        dict(base, date="2026-09-05", score={"ft": [2, 1]})]}, "2026-27", "Premier League", "Europe/London"))
    assert [r[10:12] for r in rows] == [(0, 0), (None, None), (2, 1)]
    assert rows[0][6].startswith("2026-09-05T14:00") and rows[1][6].startswith("2026-12-05T15:00")
    assert rows[0][8:10] == ("Arsenal", "Hull City")


def test_nfl_merge_counts_zero_games():
    zero = {k: "0" for k in db.STATS if k != "tds"} | dict(rushing_tds="0", receiving_tds="0")
    stats = [zero | dict(position="WR", game_id="g1", player_id="p1", team="A", opponent_team="B", season="2026",
                         targets="7", receiving_yards="80", receiving_tds="1")]
    snaps = [dict(position="WR", pfr_player_id=x, offense_snaps=n, offense_pct=".8", game_id=g, team="A", opponent="B",
                  season="2026") for x, g, n in (("x1", "g1", "50"), ("x1", "g2", "40"), ("x2", "g1", "0"))]
    out = {(r[0], r[3]): r for r in nflverse.merge_player_games(stats, snaps, {"x1": "p1", "x2": "p2"},
                                                                {"g1": "2026-10-01", "g2": "2026-10-08"})}
    assert set(out) == {("g1", "p1"), ("g2", "p1")}  # g2: på banen uden targets tæller som 0
    assert out["g1", "p1"][-1] == 1 and out["g2", "p1"][-1] == 0


# ---------- App med testdata ----------
def seed(con):
    rnd, now = random.Random(3), date.today()
    line = json.dumps(dict(spread_line=3, total_line=44.5, home_moneyline=-160, away_moneyline=140))
    for r in range(11):
        d = now - timedelta(7 * (10 - r) - 3)  # sidste runde ligger tre dage ude i fremtiden
        order = TEAMS[:]
        rnd.shuffle(order)
        for h, a in zip(order[::2], order[1::2]):
            mid, done = f"n{r}-{h[-1]}{a[-1]}", d < now
            kick = datetime(d.year, d.month, d.day, 18, tzinfo=timezone.utc).isoformat(timespec="minutes")
            con.execute(db.UPSERT_MATCH, (mid, "nflverse", "nfl", "NFL", SEASON, d.isoformat(), kick, r + 1, h, a,
                                          rnd.randint(10, 35) if done else None, rnd.randint(7, 30) if done else None, line))
            if not done:
                continue
            for t, o in ((h, a), (a, h)):
                for n, (pos, c, tg) in enumerate((("RB", 14, 3), ("WR", 0, 8))):
                    v = dict(carries=c + (rnd.randint(-4, 4) if c else 0), targets=tg + rnd.randint(-2, 2))
                    v |= dict(rushing_yards=v["carries"] * 4, receptions=v["targets"] - 1, receiving_yards=v["targets"] * 8)
                    con.execute(f"INSERT INTO player_games VALUES({','.join('?' * (8 + len(db.STATS)))})",
                                (mid, SEASON, d.isoformat(), f"{t}-{pos}", t, o, pos, .7, *(v.get(s, 0) for s in db.STATS)))
    for t in TEAMS:
        for pos in ("RB", "WR"):
            con.execute("INSERT INTO players VALUES(?,?,?,?,?,?)", (f"{t}-{pos}", f"{t} {pos}", pos, t, "ACT", 10))
    prm = json.dumps(dict(a=10, b=.1))
    for k in players.MARKETS:
        con.execute("INSERT INTO backtests VALUES(?,?,?,?)", (f"spiller:{k}", "2020", prm, json.dumps(dict(
            label=k, group="TESTDATA", baselines={}, bins=[], brier=.2, ece=0, n=1, start="2020-01-01", end="2020-01-01"))))


@pytest.fixture
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setenv("SPORT_NO_UPDATE", "1")
    from app.main import app
    with TestClient(app) as c:
        with db.connect() as con:
            seed(con)
        yield c


def next_match(c):
    return c.get("/api/matches").json()[0]


def test_future_match_flow(client):
    m = next_match(client)
    d = client.get("/api/match", params={"id": m["id"]}).json()
    assert {t["key"] for t in d["team_markets"]} >= {"points:vinder", "points:total", "points:handicap"} and d["players"]
    body = dict(match_id=m["id"], subject=f"{m['home']}-RB", market="rushing_yards", line=45.5, odds=[1.9, 1.9])
    e = client.post("/api/estimate", json=body).json()
    o = e["options"][0]
    assert 0 <= o["lo"] <= o["p"] <= o["hi"] <= 1 and o["fair"] == pytest.approx(.5) and o["ev"] == pytest.approx(o["p"] * 1.9 - 1)
    low = client.post("/api/estimate", json=body | dict(snap=.2)).json()
    assert low["options"][0]["p"] < o["p"]
    assert client.post("/api/list", json=body | dict(selection="over")).status_code == 200
    for t in d["team_markets"]:
        r = client.post("/api/estimate", json=dict(match_id=m["id"], subject="hold", market=t["key"], line=t["line"], odds=t["odds"])).json()
        assert sum(x["p"] for x in r["options"]) == pytest.approx(1, abs=1e-6)
    assert client.get("/api/list").json()["items"][0]["status"] == "afventer"
    for bad in (dict(line=45), dict(line=None), dict(market="findes-ikke"), dict(odds=[1.9, None])):
        assert client.post("/api/estimate", json=body | bad).status_code == 422
    # Kampen spilles: vurderingen afgøres først, når spillerdata er kommet.
    with db.connect() as con:
        con.execute("UPDATE matches SET home_goals=20, away_goals=10 WHERE id=?", (m["id"],))
        assert service.settle(con) == 0
        con.execute("INSERT INTO player_games(match_id,season,date,player_id,team,opponent,pos,rushing_yards) VALUES(?,?,?,?,?,?,?,?)",
                    (m["id"], SEASON, m["date"], body["subject"], m["home"], m["away"], "RB", 80))
        assert service.settle(con) == 1
    assert client.get("/api/list").json()["items"][0]["status"] == "ramt"
    assert "unavailable" in client.post("/api/estimate", json=body).json()


def test_estimate_ignores_later_games(client):
    with db.connect() as con:
        D = players.Data(con)
        r = [g for g in D.by_player[SEASON, "TEST A-RB"]][6]
        target = [(r["player_id"], SEASON, r["date"], r["team"], r["opponent"], "RB", (23., 3.))]
        before = players.predict(D.features("rushing_yards", target), "rushing_yards", players.Params())["mean"][0]
        con.execute("UPDATE player_games SET rushing_yards=999, carries=50 WHERE date>=?", (r["date"],))
        after = players.predict(players.Data(con).features("rushing_yards", target), "rushing_yards", players.Params())["mean"][0]
    assert before == after


def test_injured_player_is_not_estimated(client):
    m = next_match(client)
    pid = f"{m['home']}-RB"
    with db.connect() as con:
        con.execute("INSERT INTO injuries VALUES(?,?,?,?,?,?)", (pid, SEASON, m["round"], "Knee", "Out", ""))
    body = dict(match_id=m["id"], subject=pid, market="rushing_yards", line=45.5)
    assert "ude" in client.post("/api/estimate", json=body).json()["unavailable"]
    assert not next(p for p in client.get("/api/match", params={"id": m["id"]}).json()["players"] if p["player_id"] == pid)["available"]


def test_snapshot_and_settlement_rules(client):
    with db.connect() as con:
        assert service.snapshot(con) > 0
        n = con.execute("SELECT COUNT(*) FROM predictions").fetchone()[0]
        service.snapshot(con)
        assert con.execute("SELECT COUNT(*) FROM predictions").fetchone()[0] == n  # erstatter, dublerer ikke
        m = service.get_match(con, next_match(client)["id"]) | dict(home_goals=24, away_goals=21)
        case = lambda market, line, sel: service.outcome(con, dict(subject="hold", market=market, line=line, selection=sel), m)[0]
        assert case("points:handicap", -3, "home") == "annulleret"
        assert case("points:handicap", -3.5, "away") == "ramt"
        assert case("points:total", 44.5, "under") == "ikke ramt"
        assert case("points:vinder", None, "home") == "ramt"


def test_ranking_has_every_outcome_and_agrees_with_the_match_page(client):
    with db.connect() as con:
        seed_league(con, "Superliga", 14, 12, date.today() - timedelta(7 * 12))
        seed_races(con)
        race = service.upcoming(con, sport="cykling")[0]
        n = service.rank(con, 30)
        assert n == service.rank(con, 30)  # erstatter, dublerer ikke
        d = service.outcomes(con)
        assert len(d["items"]) == n
        ps = [i[6] for i in d["items"]]
        assert ps == sorted(ps, reverse=True) and all(0 <= i[7] <= i[6] <= i[8] <= 1 for i in d["items"])
        assert {m["sport"] for m in d["matches"].values()} == {"nfl", "fodbold", "cykling"}
        groups = {}
        for mid, subject, market, line, sel, text, p, *_ in d["items"]:
            assert text and "None" not in text
            assert (mid, subject, market, line) not in groups or sel not in groups[mid, subject, market, line]
            groups.setdefault((mid, subject, market, line), {})[sel] = p
        for (mid, subject, market, line), got in groups.items():
            assert sum(got.values()) == pytest.approx(1, abs=1e-4)
            if mid != race["id"] or subject == "cy|R1":
                e = service.estimate(con, mid, subject, market, line)
                assert got == {o["selection"]: round(o["p"], 5) for o in e["options"]}
        # Alle hold, spillere og ryttere på kampens side er med.
        for mid, m in d["matches"].items():
            page = service.match_detail(con, mid)
            want = {r["id"] for r in page["riders"]} if m["sport"] == "cykling" else {"hold"} | {q["player_id"] for q in page["players"] if q.get("available", True)}
            assert want == {k[1] for k in groups if k[0] == mid}
        # Bookmakerens odds er med, præcis hvor kilden har dem, og sammenligningen er den samme som på kampens side.
        priced = {(i[0], i[2], i[4]): (i[6], i[10], i[11]) for i in d["items"] if i[1] == "hold" and i[10]}
        want = {}
        for mid, m in d["matches"].items():
            for t in service.team_markets(con, service.get_match(con, mid))[0] if m["sport"] != "cykling" else []:
                if t["odds"]:
                    for o in service.estimate(con, mid, "hold", t["key"], t["line"], t["odds"])["options"]:
                        want[mid, t["key"], o["selection"]] = (round(o["p"], 5), o["odds"], o["fair"])
        assert priced and priced == want and all(i[10] is None and i[11] is None for i in d["items"] if i[1] != "hold")
        texts = {i[5] for i in d["items"]}
        assert "Uafgjort" in texts and any(x.endswith(" vinder") for x in texts) and any("ikke" in x for x in texts)
        # En kamp, der er gået i gang, forsvinder fra listen.
        gone = next(mid for mid, m in d["matches"].items() if m["sport"] == "nfl")
        con.execute("UPDATE matches SET home_goals=1, away_goals=0 WHERE id=?", (gone,))
        assert gone not in service.outcomes(con)["matches"]


def seed_league(con, league, rounds, played, start, seed_=5):
    rnd = random.Random(seed_)
    for r in range(rounds):
        d, o = start + timedelta(7 * r), TEAMS[:]
        rnd.shuffle(o)
        for h, a in zip(o[::2], o[1::2]):
            res = (rnd.randint(0, 3), rnd.randint(0, 2)) if r < played else (None, None)
            con.execute(db.UPSERT_MATCH, (f"t{r}{h}{a}", "openligadb", "fodbold", league, "2099-00", d.isoformat(),
                                          f"{d}T23:59+00:00", r + 1, h, a, *res, "{}"))


def test_football_flow(client):
    with db.connect() as con:
        seed_league(con, "Premier League", 10, 9, date.today() - timedelta(7 * 9 - 2))
    m = client.get("/api/matches", params={"sport": "fodbold"}).json()[0]
    d = client.get("/api/match", params={"id": m["id"]}).json()
    assert {t["key"] for t in d["team_markets"]} == {f"goals:{k}" for k in ("vinder", "total", "handicap", "hjemme", "ude")}
    assert d["form"][0]["last5"]["n"] == 5 and d["sources"][0] == "openligadb"
    e = client.post("/api/estimate", json=dict(match_id=m["id"], subject="hold", market="goals:vinder", odds=[2.1, 3.4, 3.6])).json()
    assert len(e["options"]) == 3 and e["margin"] > 0
    assert client.post("/api/import", json={"text": "x"}).status_code == 404  # ingen manuel upload


def test_goalscorer_flow(client):
    with db.connect() as con:
        seed_league(con, "Premier League", 10, 9, date.today() - timedelta(7 * 9 - 2))
        for m in con.execute("SELECT * FROM matches WHERE league='Premier League' AND home_goals IS NOT NULL").fetchall():
            for t, n in ((m["home"], m["home_goals"]), (m["away"], m["away_goals"])):
                db.save_scorers(con, m["id"], t, {f"Test Spids{t[-1]}": n - 1, "": 1} if n > 1 else {f"Spids{t[-1]}": n} if n else {}, 1)
        con.execute("INSERT INTO backtests VALUES('spiller:maal','2020','{}','{}')")
        con.execute("DELETE FROM scorers WHERE team='TEST H'")            # uden målscorere: ingen vurdering
        for m in service.upcoming(con, league="Premier League"):
            ps, reasons = service.goal_squad(con, m)
            assert {p["team"] for p in ps} == {m["home"], m["away"]} - {"TEST H"} and len(reasons) == ("TEST H" in (m["home"], m["away"]))
            for p in ps:                                                  # kort og langt navn er samme spiller
                e = service.estimate(con, m["id"], p["player_id"], "maal", .5)
                o, two = e["options"][0], service.estimate(con, m["id"], p["player_id"], "maal", 1.5)["options"][0]
                assert p["name"] == f"Test Spids{p['team'][-1]}" and 0 < o["lo"] <= o["p"] <= o["hi"] < 1 and two["p"] < o["p"] == pytest.approx(p["p"])
                assert service.player_page(con, p["player_id"])["games"]
        with pytest.raises(ValueError):
            service.estimate(con, m["id"], p["player_id"], "maal", 1)
        # En kamp, der er spillet i dag, må hverken vælte vurderingen eller tælle halvt med.
        con.execute(db.UPSERT_MATCH, ("idag", "openligadb", "fodbold", "Premier League", "2099-00", service.today(), None, 9,
                                      m["home"], "TEST X", 2, 0, "{}"))
        db.save_scorers(con, "idag", m["home"], {"Helt Ny": 2}, 1)
        service._cache.clear()
        again = service.goal_squad(con, m)[0]
        assert "Helt Ny" not in {x["name"] for x in again}
        assert service.estimate(con, m["id"], p["player_id"], "maal", .5)["options"][0]["p"] == pytest.approx(p["p"])
        con.execute("DELETE FROM matches WHERE id='idag'")
        service._cache.clear()
        # Afgøres først, når kampens målscorere er kendt. Selvmål tæller ikke for spilleren.
        side = "home" if p["team"] == m["home"] else "away"
        con.execute(f"UPDATE matches SET home_goals=1, away_goals=1, {side}_goals=2 WHERE id=?", (m["id"],))
        r, m2 = dict(subject=p["player_id"], market="maal", line=.5, selection="over"), service.get_match(con, m["id"])
        assert service.outcome(con, r, m2) is None
        db.save_scorers(con, m["id"], p["team"], {"": 1, f"T. Spids{p['team'][-1]}": 1}, 1)
        assert service.outcome(con, r, m2) == ("ramt", "1 mål")
        db.save_scorers(con, m["id"], p["team"], {"": 1, "Anden Mand": 1}, 1)
        assert service.outcome(con, r, m2) == ("ikke ramt", "0 mål")


def test_goalscorer_text():
    g = wikipedia.goalscorers
    assert g("\n*[[Kai Havertz|Havertz]] {{goal|28||80}}, {{yel|84}}\n*[[Martín (footballer, born 2001)|Martín]] {{yel|3}}") == {"Kai Havertz": 2}
    assert g("[[A Meling|Meling]] {{goal|1|[[Own goal|o.g.]]}}<Br>[[B Beck|Beck]] {{goal|16|pen.}} {{goal|45+4|[[C C|C]]}}") == {"": 1, "B Beck": 2}
    assert g("\n* [[D D|D]] {{goal|}}") == {"D D": 1} and g("\n* {{goal}}") is None and g("") == {}
    assert scorers.canonical(["Haaland", "E. Haaland", "Erling Haaland", "Silva", "Bernardo Silva", "Thiago Silva"]) == {
        "Haaland": "Erling Haaland", "E. Haaland": "Erling Haaland", "Erling Haaland": "Erling Haaland", "Silva": "Silva",
        "Bernardo Silva": "Bernardo Silva", "Thiago Silva": "Thiago Silva"}


def test_openligadb_scorers():
    goal = lambda a, b, n, own=False: dict(scoreTeam1=a, scoreTeam2=b, goalGetterID=len(n), goalGetterName=n, isOwnGoal=own)
    m = dict(team1=dict(teamName="A"), team2=dict(teamName="B"), matchIsFinished=True)
    out = lambda *g: [x[2] for x in openligadb.scorers([m | dict(goals=list(g))], "2026-27", "Bundesliga", {"A", "B"})]
    assert out(goal(1, 1, "Poulsen, Yussuf"), goal(1, 0, "X", True)) == [{"": 1}, {"Yussuf Poulsen": 1}]
    assert out(goal(2, 0, "Kane")) == []  # hul i listen


# ---------- Cykling ----------
def seed_races(con, upcoming_field=60):
    rnd = random.Random(4)
    for i in range(30):
        d = date.today() - timedelta(10 * (29 - i) - 8)  # det sidste løb ligger otte dage ude i fremtiden
        rid, future = f"cyk-{i}", d >= date.today()
        con.execute("INSERT INTO matches(id,source,sport,league,season,date,home,away,home_goals,away_goals) VALUES(?,?,?,?,?,?,?,'',?,?)",
                    (rid, "wikidata", "cykling", "WorldTour", str(d.year), d.isoformat(), f"TEST Løb {i}", *((None, None) if future else (0, 0))))
        con.execute("INSERT INTO races VALUES(?,?,?,?,?,?,?)", (rid, f"Q{i}", f"TEST {i}", f"s{i % 10}", "dag" if i % 3 else "etape", d.isoformat(), 1))
        order = sorted(range(60), key=lambda r: r * .25 + rnd.gauss(0, 3))  # rytter 0 er stærkest
        con.executemany("INSERT INTO race_riders VALUES(?,?,?,?)", [(rid, f"R{r}", r + 1, None if future or n >= 50 else n + 1)
                                                                 for n, r in enumerate(order) if not future or r < upcoming_field])
    con.executemany("INSERT INTO riders VALUES(?,?)", [(f"R{r}", f"TEST Rytter {r}") for r in range(60)])
    con.execute("INSERT INTO backtests VALUES('cykling:vinder:dag','2020',?,'{}')", (json.dumps(dict(dag=[1, 1, .5, .5], etape=[1, 1, .5, .5], off_dag=.1, off_etape=.1)),))


def test_cycling_model():
    rng, truth, cases = np.random.default_rng(0), np.array([1.5, -.5, .8, 0]), []
    for _ in range(60):
        x = rng.normal(size=(80, 4))
        order = np.argsort(-(x @ truth + rng.gumbel(size=80)))
        rank = np.empty(80, int)
        rank[order] = np.arange(1, 81)
        cases.append((x, list(rank)))
    assert cycling.fit(cases) == pytest.approx(truth, abs=.15)
    s = np.array([1., 0, 0, -1] + [0] * 16)
    p = cycling.simulate(s, 0, sims=40_000)
    assert p[0, 0] == pytest.approx(math.e / np.exp(s).sum(), abs=.01) and p.sum(0) == pytest.approx([1, 3, 10])
    assert (np.diff(p, axis=1) >= 0).all()  # vinder <= top 3 <= top 10
    assert cycling.simulate(s, .3)[0, 2] < p[0, 2]


def test_cycling_flow(client):
    with db.connect() as con:
        seed_races(con)
    m, = client.get("/api/matches", params={"sport": "cykling"}).json()
    d = client.get("/api/match", params={"id": m["id"]}).json()
    assert len(d["riders"]) == 60 and d["riders"][0]["id"] in {f"cy|R{i}" for i in range(6)} and len(d["previous"]) == 2
    assert sum(r["p"][0] for r in d["riders"]) == pytest.approx(1)
    body = dict(match_id=m["id"], subject=d["riders"][0]["id"], market="top3", odds=[2.5, None])
    e = client.post("/api/estimate", json=body).json()
    o = e["options"][0]
    assert 0 <= o["lo"] <= o["p"] <= o["hi"] <= 1 and o["ev"] == pytest.approx(o["p"] * 2.5 - 1) and e["margin"] is None
    assert client.post("/api/list", json=body | dict(selection="ja")).status_code == 200
    for bad in (dict(market="points:vinder"), dict(subject="hold"), dict(odds=[1, None])):
        assert client.post("/api/estimate", json=body | bad).status_code == 422
    assert "unavailable" in client.post("/api/estimate", json=body | dict(subject="cy|R999")).json()
    assert client.get("/api/player", params={"id": "cy|R0"}).json()["next"][0]["id"] == m["id"]
    assert {h["kind"] for h in client.get("/api/search", params={"q": "test rytter 1"}).json()} == {"spiller"}
    with db.connect() as con:
        assert service.snapshot(con) >= 0 and service.status(con)["coverage"]
        race = service.get_match(con, m["id"])
        out = lambda rider, market, sel: service.outcome(con, dict(subject=f"cy|{rider}", market=market, line=None, selection=sel), race)
        con.execute("UPDATE race_riders SET rank=3 WHERE race_id=? AND rider_id='R1'", (m["id"],))
        assert out("R1", "top3", "ja") == ("ramt", "nr. 3") and out("R1", "vinder", "ja")[0] == "ikke ramt"
        assert out("R2", "top10", "nej") == ("ramt", "udgik") and out("R999", "top10", "ja")[0] == "annulleret"


def test_incomplete_startlist_is_refused(client):
    with db.connect() as con:
        seed_races(con, upcoming_field=40)
        m = service.upcoming(con, sport="cykling")[0]
        d = service.race_detail(con, service.get_match(con, m["id"]))
        assert not d["riders"] and "ikke komplet" in d["reason"]


def test_cycling_ignores_later_races(client):
    with db.connect() as con:
        seed_races(con)
        race = lambda D: D.by_id["cyk-20"]
        prm = cycling.Params(dag=(1, 1, 1, 1), etape=(1, 1, 1, 1))
        before = cycling.predict(D := cycling.Data(con), race(D), prm)[1]
        con.execute("UPDATE race_riders SET rank=1 WHERE rider_id='R50' AND race_id IN (SELECT id FROM matches WHERE date>=(SELECT date FROM matches WHERE id='cyk-20'))")
        after = cycling.predict(D := cycling.Data(con), race(D), prm)[1]
    assert (before == after).all()


def test_wikidata():
    table = "\n|-\n! scope=\"row\" |{{flagicon|AUS}} [[2027 Tour Down Under|TDU]]\n|19–24 January<ref>1 May</ref>\n|\n|-\n" \
            "! scope=\"row\" | [[2027 Tour of Flanders (men's race)|Flanders]]\n|4 April\n|\n|-\n! [[2027 Tour de Romandie]]\n|27 April – 2 May\n|"
    rows = wikidata.calendar(table, 2027)
    assert rows == [("2027 Tour Down Under", date(2027, 1, 19), date(2027, 1, 24)), ("2027 Tour of Flanders (men's race)", date(2027, 4, 4), date(2027, 4, 4)),
                    ("2027 Tour de Romandie", date(2027, 4, 27), date(2027, 5, 2))]
    assert wikidata.series(rows[1][0]) == "Tour of Flanders" and wikidata.series("2025 Critérium du Dauphiné") == wikidata.series("2026 Tour Auvergne-Rhône-Alpes")
    q = lambda v: [dict(datavalue=dict(value=v))]
    s = lambda i, **k: dict(mainsnak=dict(datavalue=dict(value=dict(id=i))), qualifiers=k)
    assert wikidata.starters(dict(P710=[s("Q1", P1618=q("11"), P1352=q(dict(amount="+2"))), s("Q2", P1618=q("x")), dict(mainsnak={})])) == [
        ("Q1", 11, 2), ("Q2", None, None)]


def test_provisional_ranks_wait_until_the_race_is_over(client):
    day = date(2026, 7, 26)
    claims = dict(P710=[dict(mainsnak=dict(datavalue=dict(value=dict(id=f"Q{i}"))),
                             qualifiers=dict(P1352=[dict(datavalue=dict(value=dict(amount=f"+{i}")))])) for i in range(1, 61)])
    W = wikidata.Wikidata()
    with db.connect() as con:
        con.execute("INSERT INTO matches(id,source,sport,league,season,date,home,away) VALUES('c','wikidata','cykling','WorldTour','2026','2026-07-04','TEST','')")
        con.execute("INSERT INTO races VALUES('c','Q9','TEST','TEST','etape',?,NULL)", (day.isoformat(),))
        r = dict(id="c", end_date=day.isoformat(), new=5)
        state = lambda: tuple(con.execute("SELECT home_goals, revision, (SELECT COUNT(rank) FROM race_riders) FROM matches JOIN races USING(id) WHERE id='c'").fetchone())
        W.save_race(con, r, claims, day)
        assert state() == (None, -5, 0) and W.mark(r, 5, day + timedelta(1)) != -5  # hentes igen, selv om posten er uændret
        W.save_race(con, r, claims, day + timedelta(1))
        assert state() == (0, 5, 60)


def test_missing_fixture_list_never_gives_duplicates(client):
    season = openfootball.seasons(date.today())[-1]
    game = dict(matchID=1, matchIsFinished=False, matchResults=[], matchDateTime="2026-10-01T20:00:00", matchDateTimeUTC="2026-10-01T18:00:00Z",
                group=dict(groupOrderID=1), team1=dict(teamName="FC TESTBY"), team2=dict(teamName="PRØVE 04"), goals=[])
    web = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=[game])))
    L = openligadb.OpenLigaDB()
    with db.connect() as con:
        con.execute("INSERT INTO sources(id) VALUES('openligadb')")
        n = con.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
    with pytest.raises(RuntimeError, match="venter"):
        L.update(web, lambda *_: 0)
    with db.connect() as con:
        assert con.execute("SELECT COUNT(*) FROM matches").fetchone()[0] == n
        with pytest.raises(ValueError, match="venter"):  # ellers ville siden blive regnet som læst
            wikipedia.Wikipedia().save_goals(con, "", ("LaLiga", "TEST"), "1999-00")
        # En ældre version kan have oprettet dubletten. Så flyttes vurdering og målscorere til den rigtige kamp.
        old, new = (openfootball.football_id("Bundesliga", season, h, "PRØVE 04") for h in ("FC TESTBY", "TESTBY"))
        for i, h in ((old, "FC TESTBY"), (new, "TESTBY")):
            con.execute("INSERT INTO matches(id,source,sport,league,season,date,home,away) VALUES(?,?,'fodbold','Bundesliga',?,'2026-10-01',?,'PRØVE 04')", (i, "x", season, h))
        con.execute("INSERT INTO scorers VALUES(?,'FC TESTBY','TEST A',1,1)", (old,))
        for kind in ("auto", "bruger"):
            con.execute("INSERT INTO predictions(created_at,kind,match_id,subject,label,market,selection,p) VALUES('x',?,?,?,'x','maal','ja',.5)",
                        (kind, old, "fb|Bundesliga|FC TESTBY|TEST A"))
        openfootball.merge_strays(con, "Bundesliga", season, {"TESTBY", "PRØVE 04"})
        assert [r[0] for r in con.execute("SELECT id FROM matches WHERE league='Bundesliga' AND season=? AND away='PRØVE 04'", (season,))] == [new]
        assert {tuple(r) for r in con.execute("SELECT match_id, subject FROM predictions WHERE label='x'")} == {(new, "fb|Bundesliga|TESTBY|TEST A")}
        assert tuple(con.execute("SELECT match_id, team FROM scorers WHERE name='TEST A'").fetchone()) == (new, "TESTBY")


def test_dropped_connection_is_retried(monkeypatch):
    calls, pauses = [], []
    monkeypatch.setattr(base.time, "sleep", pauses.append)

    def answer(request):
        calls.append(1)
        if len(calls) < 3:
            raise httpx.RemoteProtocolError("TEST")
        return httpx.Response(429)
    with base.Client(transport=httpx.MockTransport(answer)) as c:
        assert c.get("https://example.test").status_code == 429
    assert len(calls) == 3 and pauses == [2, 6]


# ---------- Webudgaven ----------
def test_web_answers_match_the_server(client):
    m = next_match(client)
    d = client.get("/api/match", params={"id": m["id"]}).json()
    est = dict(match_id=m["id"], subject="hold", market="points:vinder", odds=[1.9, 1.9])
    client.get("/api/outcomes")  # serveren beregner selv listen første gang
    paths = ["matches?sport=nfl", "outcomes", "status", "backtest", "list", "favorites", "search?q=test", f"match?id={m['id']}",
             f"player?id={d['players'][0]['player_id']}", "match?id=findes-ikke"]
    for p in paths:
        ok, got = web.handle(p)
        want = client.get("/api/" + p)
        assert ok == (want.status_code == 200)
        if ok:
            a, b = json.loads(got), want.json()
            if p == "status":
                a.pop("now"), b.pop("now")
            assert a == b, p
    assert json.loads(web.handle("estimate", "POST", json.dumps(est))[1]) == client.post("/api/estimate", json=est).json()
    for bad in (dict(line=9999), dict(line="x"), dict(market="findes:ikke"), dict(odds=[1, 1])):
        assert not web.handle("estimate", "POST", json.dumps(est | bad))[0]


def test_own_list_survives_a_new_database(client):
    m = next_match(client)
    body = dict(match_id=m["id"], subject="hold", market="points:vinder", selection="home")
    assert web.handle("list", "POST", json.dumps(body))[0]
    web.handle("favorites", "POST", json.dumps(dict(kind="hold", key="NFL|TEST", label="TEST")))
    mine = web.export_mine()
    with db.connect() as con:
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.execute("DELETE FROM predictions WHERE kind='bruger'")
        con.execute("DELETE FROM favorites")
        con.execute("UPDATE matches SET home_goals=30, away_goals=10 WHERE id=?", (m["id"],))
    with db.connect() as con:
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    packed = gzip.compress(db.DB_PATH.read_bytes())
    web.load(packed, mine)
    web.import_mine(mine)  # samme kopi to gange giver ikke dubletter
    got = json.loads(web.handle("list")[1])["items"]
    assert [(i["match_id"], i["status"]) for i in got] == [(m["id"], "ramt")]
    assert json.loads(web.handle("favorites")[1]) == [dict(kind="hold", key="NFL|TEST", label="TEST")]
    for bad in ("", "[]", "{}", '{"app":"sportsanalytikeren","list":[{}],"favorites":[]}', '{"app":"x","list":[],"favorites":[]}'):
        with pytest.raises(ValueError, match="ikke en kopi"):
            web.import_mine(bad)


def test_published_site_has_no_personal_data(client, tmp_path):
    m = next_match(client)
    web.handle("list", "POST", json.dumps(dict(match_id=m["id"], subject="hold", market="points:vinder", selection="home")))
    web.handle("favorites", "POST", json.dumps(dict(kind="hold", key="HEMMELIG", label="HEMMELIG")))
    publish.build(tmp_path / "site", with_runtime=False)
    raw = gzip.decompress((tmp_path / "site/data/sport.db.gz").read_bytes())
    assert b"HEMMELIG" not in raw and b"bruger" not in raw.split(b"kind='bruger'")[0][-20:]
    (tmp_path / "x.db").write_bytes(raw)
    con = sqlite3.connect(tmp_path / "x.db")
    assert con.execute("SELECT COUNT(*) FROM predictions WHERE kind='bruger'").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM matches").fetchone()[0] > 0
    assert "data-web" in (tmp_path / "site/index.html").read_text() and "__RUNTIME__" not in (tmp_path / "site/sw.js").read_text()
    names = zipfile.ZipFile(tmp_path / "site/data/app.zip").namelist()
    assert "app/web.py" in names and not any("sources" in n for n in names)
    (tmp_path / "andet").mkdir()
    (tmp_path / "andet/vigtig.txt").write_text("x")
    with pytest.raises(SystemExit):  # sletter aldrig en fremmed mappe
        publish.build(tmp_path / "andet", with_runtime=False)


def test_restore_only_starts_over_when_nothing_exists(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "ny" / "x.db")
    monkeypatch.setattr(base.time, "sleep", lambda s: None)
    answer = [httpx.Response(404)]
    monkeypatch.setattr(publish, "Client", lambda **k: base.Client(transport=httpx.MockTransport(lambda r: answer[0])))
    publish.restore("https://example.test/")
    assert not db.DB_PATH.exists()
    answer[0] = httpx.Response(503, request=httpx.Request("GET", "https://example.test"))
    with pytest.raises(httpx.HTTPStatusError):
        publish.restore("https://example.test")
    answer[0] = httpx.Response(200, content=gzip.compress(b"base"))
    publish.restore("https://example.test")
    assert db.DB_PATH.read_bytes() == b"base"


def test_upkeep_checks(client):
    now = datetime.now(timezone.utc)
    with db.connect() as con:
        state = lambda **k: {c["id"]: c["ok"] for c in service.checks(con, **k)}
        con.execute("INSERT OR REPLACE INTO sources(id,name,status,last_ok) VALUES('wikidata','Wikidata','ok',?)", (now.isoformat(),))
        con.execute("UPDATE sources SET status='ok', last_ok=?", (now.isoformat(),))
        assert all(state().values())
        con.execute("UPDATE sources SET status='fejl: TEST' WHERE id='wikidata'")
        assert state()["kilder"]  # et kort udfald kræver ingenting
        assert not state(now=now + timedelta(hours=25))["kilder"]
        assert not state(now=now + timedelta(400))["saeson"]
        con.execute("UPDATE matches SET home_goals=NULL WHERE league='NFL' AND date<?", ((now - timedelta(20)).date().isoformat(),))
        assert not state()["resultater"]
        m = con.execute("SELECT id FROM matches LIMIT 1").fetchone()[0]
        con.executemany("INSERT INTO predictions(created_at,kind,match_id,subject,label,market,line,selection,p,status) VALUES('x','auto',?,'hold','x',?,1,'over',.8,?)",
                        [(m, f"t{i}", "ramt" if i % 2 else "ikke ramt") for i in range(220)])
        assert not state()["model"]


def test_old_database_gets_the_new_column(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "x.db")
    db.init()
    with db.connect() as con:
        con.execute("INSERT INTO sources(id,status,last_checked) VALUES('a','ok','2026-01-01'),('b','fejl','2026-01-01')")
        con.execute("ALTER TABLE sources DROP COLUMN last_ok")
    db.init()
    with db.connect() as con:
        assert [r[0] for r in con.execute("SELECT last_ok FROM sources ORDER BY id")] == ["2026-01-01", None]


def test_changed_quarterback_gives_warning(client):
    m = next_match(client)
    with db.connect() as con:
        con.execute("UPDATE matches SET extra=json_set(extra,'$.home_qb_name','A','$.away_qb_name','A') WHERE league='NFL'")
        warn = lambda: [w for w in service.estimate(con, m["id"], "hold", "points:vinder")["warnings"] if "quarterback" in w]
        assert not warn()
        con.execute("UPDATE matches SET extra=json_set(extra,'$.home_qb_name','B') WHERE id=?", (m["id"],))
        assert len(warn()) == 1


def test_old_schedule_never_overwrites_newer_result(client):
    with db.connect() as con:
        row = lambda src, *g: ("k1", src, "fodbold", "Bundesliga", "2099-00", "2099-01-01", None, 1, "TEST A", "TEST B", *g, "{}")
        goals = lambda: con.execute("SELECT home_goals, away_goals FROM matches WHERE id='k1'").fetchone()[:]
        con.execute(db.UPSERT_MATCH, row("openfootball", None, None))
        con.execute(db.UPSERT_MATCH, row("openligadb", 2, 1))
        con.execute(db.UPSERT_MATCH, row("openfootball", None, None))
        assert goals() == (2, 1)


def test_fast_bootstrap_matches_plain_ratings():
    rnd, games = random.Random(2), []
    for r in range(12):
        o = TEAMS[:]
        rnd.shuffle(o)
        games += [dict(home=h, away=a, home_goals=rnd.randint(90, 130), away_goals=rnd.randint(90, 130), extra={}) for h, a in zip(o[::2], o[1::2])]
    noise, prm = np.random.default_rng(1).exponential(1, (5, len(games))), teams.Params()
    fast = teams.Ratings(games, "points", prm).bootstrap(games, "points", prm, "TEST A", "TEST B", noise)
    for w, got in zip(noise, fast):
        assert got == pytest.approx(teams.Ratings(games, "points", prm, w).expected("TEST A", "TEST B"))


def test_names():
    known = ["Real Madrid CF", "Club Atlético de Madrid", "Real Sociedad de Fútbol", "Athletic Club", "Real Betis Balompié"]
    to = names.mapping(["Real Madrid", "Atlético Madrid", "Real Sociedad", "Athletic Bilbao", "Real Betis"], known)
    assert list(to.values()) == known
    with pytest.raises(ValueError):
        names.mapping(["Ukendt Klub"], known)


def test_openligadb():
    m = dict(matchDateTime="2026-12-20T19:30:00", matchDateTimeUTC="2026-12-20T18:30:00Z", group=dict(groupOrderID=14),
             team1=dict(teamName="FC Arsenal"), team2=dict(teamName="FC Liverpool"), matchIsFinished=True, matchResults=[
                 dict(resultTypeID=1, pointsTeam1=9, pointsTeam2=9), dict(resultTypeID=2, pointsTeam1=2, pointsTeam2=1)])
    r, = openligadb.parse([m], "2026-27", "Premier League", {"Arsenal", "Liverpool"})
    assert r[8:12] == ("Arsenal", "Liverpool", 2, 1) and r[6] == "2026-12-20T18:30+00:00"
    r, = openligadb.parse([m | dict(matchIsFinished=False)], "2026-27", "Premier League", {"Arsenal", "Liverpool"})
    assert r[10:12] == (None, None)  # stillingen undervejs må ikke tælle som resultat


def nba_page(team, rows):
    body = "\n".join(f"|- {{{{Game-{w}}}}}\n| 1\n| {d}\n| {opp}\n| {{{{NBA game|id={i}|pf={pf}|pa={pa}}}}}\n| x" for w, d, opp, i, pf, pa in rows)
    return f"== Game log ==\n=== Preseason ===\n|- \n| 1\n| October 5\n| Utah\n| {{{{NBA game|id=0012600028|pf=1|pa=2}}}}\n" \
           f"=== Regular season ===\n{body}\n=== Playoffs ===\n|- \n| 1\n| April 20\n| Utah\n| {{{{NBA game|id=0042600028|pf=1|pa=2}}}}"


def test_wikipedia_nba(client):
    a = wikipedia.nba_games(nba_page("Boston Celtics", [
        ("won", "December 2", "[[2026–27 Utah Jazz season|Utah]]", "", 105, 99),
        ("won", "January 3", "@ L.A. Lakers", "-0022", 90, 110),         # omvendt rækkefølge rettes med sejrsmarkeringen
        ("won", "[[2026 NBA Cup#Group A|December 4]]", "Chicago", "0022", 120, 100),  # pokalkamp i grundspillet
        ("lost", "January 5", "Los Angeles", "0022", 90, 110)]), "Boston Celtics", "2026-27")  # tvetydigt hold springes over
    assert a == {("Boston Celtics", "Utah Jazz", "2026-12-02"): [105, 99],
                 ("Boston Celtics", "Chicago Bulls", "2026-12-04"): [120, 100],
                 ("Los Angeles Lakers", "Boston Celtics", "2027-01-03"): [90, 110]}
    W = wikipedia.Wikipedia()
    save = lambda con, team, day, res: W.save_views(con, "nba", "NBA", "2098-99", team, {
        f"n{day}": (day, None, None, "Boston Celtics", "Utah Jazz", res)})
    with db.connect() as con:
        rows = lambda: [tuple(r) for r in con.execute("SELECT date, home_goals, away_goals FROM matches WHERE season='2098-99'")]
        save(con, "Boston Celtics", "2098-12-02", [105, 99])
        assert rows() == [("2098-12-02", 105, 99)]
        save(con, "Utah Jazz", "2098-12-02", [105, 98])
        assert rows() == [("2098-12-02", None, None)]                    # uenige sider: intet resultat
        save(con, "Utah Jazz", "2098-12-03", [105, 99])                   # datofejl på den ene side
        W.reconcile(con)
        assert rows() == [("2098-12-02", 105, 99)]


def test_wikipedia_both_pages_claim_home(client):
    W = wikipedia.Wikipedia()
    with db.connect() as con:
        for team, opp, extra in (("Boston Celtics", "Utah Jazz", 1), ("Utah Jazz", "Boston Celtics", 0)):
            games = {f"h{team}{i}": (f"2098-11-{i + 1:02d}", None, None, team, "Miami Heat", None) for i in range(extra)}
            games[f"x{team}"] = ("2098-12-02", None, None, team, opp, [105, 99] if extra else [99, 105])
            W.save_views(con, "nba", "NBA", "2098-99", team, games)
        W.reconcile(con)
        r, = con.execute("SELECT home, away, home_goals, away_goals FROM matches WHERE date='2098-12-02'").fetchall()
        assert tuple(r) == ("Utah Jazz", "Boston Celtics", 99, 105)  # Boston har én hjemmekamp for meget


def test_wikipedia_football():
    res, up = wikipedia.matrix("""{{#invoke:sports results|main|update=7 December 2026
|name_ACH=[[AC Horsens|Horsens]] |name_AGF=[[Aarhus Gymnastikforening|AGF]]
|match_ACH_AGF = [[2026–27 X season|2–1]]<ref>9–9</ref>
|match_AGF_ACH =
}}{{#invoke:sports results|main|match_AGF_ACH=5–5}}""")
    assert res == {("Horsens", "AGF"): (2, 1), ("AGF", "Horsens"): None} and up == date(2026, 12, 7)
    box = "{{football box collapsible\n|round = 9\n|date = 18 September 2026\n|time = 20:00 [[Central European Summer Time|CEST]]\n" \
          "|team1 = [[Lyngby Boldklub|Lyngby]]\n|score = 0–4\n|team2 = Silkeborg\n}}"
    b, = wikipedia.boxes(f"\n===Superliga===\n====Matches====\n{box}\n===Danish Cup===\n{box}", "Superliga")  # pokal tæller ikke
    assert (b["home"], b["away"], b["score"], b["round"], b["kickoff"]) == ("Lyngby", "Silkeborg", (0, 4), 9, "2026-09-18T18:00+00:00")


def test_undated_results_hide_recent_form(client):
    with db.connect() as con:
        seed_league(con, "Superliga", 10, 9, date.today() - timedelta(7 * 9 - 2))
        con.execute("UPDATE matches SET extra='{\"undated\": true}' WHERE id=(SELECT id FROM matches WHERE league='Superliga' LIMIT 1)")
        m = service.upcoming(con, league="Superliga")[0]
        f = [x for x in service.match_detail(con, m["id"])["form"]]
        for x in f:
            assert (x["last5"]["n"] == 0 and x["rest_days"] is None) == bool(x["undated"])


def test_stale_football_is_refused():
    games = [dict(home=h, away=a, home_goals=1, away_goals=0, extra={}, date="2026-09-20")
             for _ in range(5) for h, a in zip(TEAMS[::2], TEAMS[1::2])]
    with pytest.raises(Unavailable):
        teams.check(games, "goals", "TEST A", "TEST B", "2026-12-30", 120)


def test_pages_search_and_favorites(client):
    hits = client.get("/api/search", params={"q": "test a"}).json()
    assert {h["kind"] for h in hits} == {"hold", "spiller"}
    p = client.get("/api/player", params={"id": "TEST A-RB"}).json()
    assert p["next"] and p["summary"][0][1]["n"] == 5
    t = client.get("/api/team", params={"name": "TEST A", "league": "NFL"}).json()
    assert t["results"] and t["players"] and t["upcoming"]
    assert client.get("/api/team", params={"name": "findes ikke", "league": "NFL"}).status_code == 404
    fav = dict(kind="hold", key="NFL|TEST A", label="TEST A")
    assert client.post("/api/favorites", json=fav).json()["favorite"] and client.get("/api/favorites").json()
    assert not client.post("/api/favorites", json=fav).json()["favorite"]
    assert client.get("/api/status").json()["coverage"][0]["league"] == "NFL" and client.get("/api/backtest").json()["reports"]


# ---------- Bookmakerodds (opdigtede testdata i PropLines dokumenterede format) ----------
def offer(book, **markets):
    return dict(key=book, title=book, markets=[dict(key=k, outcomes=v) for k, v in markets.items()])


def legs(*rows):
    return [dict(zip(("name", "price", "point", "description"), r)) for r in rows]


def test_bookmaker_odds(client, monkeypatch, tmp_path):
    from app.sources import propline
    monkeypatch.setenv("PROPLINE_KEY", "TESTNØGLE")
    with db.connect() as con:
        seed_league(con, "A-League", 14, 12, date.today() - timedelta(7 * 12) + timedelta(2))
        ms = [m for m in service.upcoming(con, league="A-League")]
        m = service.get_match(con, ms[0]["id"])
        own = {t["key"]: t for t in service.team_markets(con, m)[0]}
    h, a = m["home"], m["away"]
    event = dict(home_team=h, away_team=a, commence_time=f"{m['date']}T17:00:00Z", bookmakers=[
        offer("danskespil", h2h=legs((h, 110), ("Draw", 250), (a, 230)), totals=legs(("Over", -118, 2.5), ("Under", -105, 2.5), ("Over", 150, 3.5), ("Under", -190, 3.5)),
              spreads=legs((h, 120, -8.5), (a, -140, 8.5))),
        *(offer(b, h2h=legs((h, 105), ("Draw", 240), (a, 215))) for b in ("pinnacle", "matchbook", "novig")),
        dict(key="unibet", markets=[dict(key="totals", last_update="2020-01-01T00:00:00Z", outcomes=legs(("Over", 900, 2.5), ("Under", 900, 2.5)))]),
        offer("bet25", h2h=legs((h, 115), ("Draw", 240), (a, 225)), totals=legs(("Over", 100, 2.25), ("Under", -120, 2.25), ("Over", -110, 2.5, h), ("Under", -110, 2.5, h))),
        offer("unibet", h2h=legs((h, 110), ("Draw", 250)), totals=legs(("Over", -115, 2.5))),
        dict(key="danskespil", markets=[dict(key="totals", team=h, outcomes=legs(("Over", 400, 2.5), ("Under", -600, 2.5))), dict(key="totals", team="Et andet hold", outcomes=legs(("Over", 400, 2.5), ("Under", -600, 2.5))),
                                        dict(key="totals", period="h1", outcomes=legs(("Over", 400, 2.5), ("Under", -600, 2.5))), dict(key="totals", line_type="alternate", outcomes=legs(("Over", 300, 2.5), ("Under", -400, 2.5)))]),
        offer("ukendt", h2h=legs((h, 900), ("Draw", 900), (a, 900)))])
    live = event | dict(live=True)
    stranger = event | dict(home_team="Real Ukendt")

    class Fake:
        calls = []

        def get(self, url, headers, params):
            self.calls.append(url)
            assert headers == {"X-API-Key": "TESTNØGLE"} and "TESTNØGLE" not in url + str(params)
            return httpx.Response(200 if "soccer_a_league" in url else 404, json=[event, live, stranger] if "soccer_a_league" in url else [])
    assert propline.SOURCE.update(Fake(), lambda *_: None)
    with db.connect() as con:
        service.rank(con)
        got = {(r[2], r[3], r[4], r[5]): (r[6], r[7]) for r in service.prices(con)["items"]}
        assert {(k[0], k[1]) for k in got} == {("goals:vinder", None), ("goals:total", 2.5), ("goals:handicap", -8.5), ("goals:hjemme", 2.5)}
        assert {r[4]: r[6] for r in service.prices(con)["market"]} == {"home": 3, "draw": 3, "away": 3}
        assert got["goals:hjemme", 2.5, "over", "Oddset (Danske Spil)"][0] == 5
        assert got["goals:total", 2.5, "over", "Oddset (Danske Spil)"] == (1.85, pytest.approx((1 / 1.85) / (1 / 1.85 + 1 / 1.95), abs=1e-4))
        assert {k[3] for k in got} == {"Oddset (Danske Spil)", "Bet25"}  # ufuldstændige og ukendte bookmakere er udeladt
        assert got["goals:handicap", -8.5, "away", "Oddset (Danske Spil)"][0] == 1.71 and own["goals:handicap"]["line"] != -8.5
        rows = [i for i in service.outcomes(con)["items"] if i[0] == m["id"] and i[2] == "goals:handicap"]
        assert {i[3] for i in rows} == {-8.5}  # modellen vurderer bookmakerens egen grænse
    # Oddsene vises, men kan ikke hentes med databasen, og nøglen findes ingen steder.
    publish.build(tmp_path / "site", with_runtime=False)
    assert len(json.loads((tmp_path / "site/data/odds.json").read_text())["items"]) == len(got)
    (tmp_path / "x.db").write_bytes(gzip.decompress((tmp_path / "site/data/sport.db.gz").read_bytes()))
    con = sqlite3.connect(tmp_path / "x.db")
    assert con.execute("SELECT COUNT(*) FROM prices").fetchone()[0] == 0
    con.close()
    assert not any("TESTNØGLE".encode() in f.read_bytes() for f in (tmp_path / "site").rglob("*") if f.is_file())

    class Refused:
        def get(self, *a, **k):
            return httpx.Response(401)
    with pytest.raises(RuntimeError, match="afviste nøglen"):
        propline.SOURCE.update(Refused(), lambda *_: None)
    with db.connect() as con:
        assert con.execute("SELECT COUNT(*) FROM prices").fetchone()[0]  # et afvist opslag sletter ikke de seneste odds


def test_bookmaker_team_names():
    from app.sources import propline
    italy = {"FC Internazionale Milano", "AC Milan", "AS Roma", "SSC Napoli", "SS Lazio", "Juventus", "US Lecce", "Udinese Calcio"}
    spain = {"FC Barcelona", "RCD Espanyol de Barcelona", "Real Madrid CF", "Club Atlético de Madrid", "Athletic Club", "Real Sociedad de Fútbol", "Real Betis Balompié"}
    germany = {"FC Bayern München", "Bayer 04 Leverkusen", "1. FC Köln", "Borussia Dortmund", "Borussia Mönchengladbach", "1. FC Union Berlin"}
    england = {"Manchester City", "Manchester United", "Newcastle United", "Leeds United"}
    for league, known, pairs in (
            ("Serie A", italy, {"Inter": "FC Internazionale Milano", "Inter Milan": "FC Internazionale Milano", "AC Milan": "AC Milan", "Roma": "AS Roma", "Napoli": "SSC Napoli", "Udinese": "Udinese Calcio"}),
            ("LaLiga", spain, {"Barcelona": "FC Barcelona", "Deportivo": None, "Espanyol": "RCD Espanyol de Barcelona", "Atletico Madrid": "Club Atlético de Madrid", "Real Madrid": "Real Madrid CF", "Athletic Bilbao": "Athletic Club", "Real Sociedad": "Real Sociedad de Fútbol", "Real Betis": "Real Betis Balompié"}),
            ("Bundesliga", germany, {"Bayern Munich": "FC Bayern München", "Bayer Leverkusen": "Bayer 04 Leverkusen", "FC Cologne": "1. FC Köln", "1. FC Cologne": "1. FC Köln", "Union Berlin": "1. FC Union Berlin", "Borussia Monchengladbach": "Borussia Mönchengladbach"}),
            ("Premier League", england, {"Manchester United": "Manchester United", "Leeds United": "Leeds United", "United": None}),
            ("NFL", set(), {"San Francisco 49ers": "SF", "Los Angeles Rams": "LA", "Los Angeles Chargers": "LAC", "Ukendt": None})):
        for name, want in pairs.items():
            assert propline.team(name, league, known) == want, name


def test_half_lines_and_propline_status():
    even = {"a": {"over": 1.9, "under": 1.9}}
    assert service.main_line({3.0: even, 2.5: {"a": {"over": 1.5, "under": 2.5}}}, None) == 2.5  # hel grænse kan gå retur
    assert service.main_line({3.0: even}, None) == 3.0
    assert "propline" in service.SOURCE_NAME  # ellers vises kilden og fejl i den ikke


UNIT_CASES = [(2., .5, 9, 0), (2., .504, 9, 0), (2., .52, 9, 2), (2., .53, 9, 3), (2., .54, 9, 4), (2., .56, 9, 5), (2., .56, 5, 4), (2., .56, 3, 3), (2., .6, 9, 0),
              (15., .075, 9, 1), (1.2, .86, 9, 3), (None, .5, 9, 0), (2., None, 0, 0)]


def test_units():
    for odds, chance, books, want in UNIT_CASES:
        assert service.units(odds, chance, books) == want, (odds, chance, books, service.units(odds, chance, books))


def test_market_chance_is_careful(client):
    from app.stats import careful, devig
    assert careful([1.05, 15.])[1] < devig([1.05, 15.])[1][1] and sum(careful([1.9, 1.9])) == pytest.approx(1)
    with db.connect() as con:
        m = service.get_match(con, con.execute("SELECT id FROM matches WHERE sport='nfl' LIMIT 1").fetchone()[0])
        put = lambda book, a, b: con.executemany("INSERT INTO prices VALUES(?,'hold','points:vinder',NULL,?,?,?,?)", [(m["id"], s, book, o, db.now()) for s, o in (("home", a), ("away", b))])
        con.execute("DELETE FROM prices")
        put("draftkings", 1.8, 2.1), put("bovada", 1.8, 2.1), put("danskespil", 2.2, 1.7)
        assert service.market_chances(con, m) == {}  # Pinnacle mangler
        put("pinnacle", 1.9, 1.98)
        chance, n = service.market_chances(con, m)["hold", "points:vinder", None]
        assert n == 3 and chance["home"] == pytest.approx(careful([1.9, 1.98])[0]) and chance["away"] == pytest.approx(careful([1.8, 2.1])[1])  # laveste af de to
        assert set(service.priced(con, m)["hold", "points:vinder"][None]) == {"danskespil"}  # referencerne vises ikke som tilbud
        con.execute("DELETE FROM prices")


@pytest.mark.skipif(not shutil.which("node"), reason="kræver node")
def test_units_same_in_browser():
    code = (Path(__file__).parent.parent / "static" / "app.js").read_text("utf-8")
    fn = code[code.index("const units = "):code.index("const stake = ")]
    grid = [(o, q and q / 100, b) for q in (None, *range(2, 100, 3)) for b in (3, 4, 5, 6, 12) for o in (None, 1.05, 1.2, 1.69, 2.04, 5., 15.)]
    run = subprocess.run(["node", "-e", fn + f"console.log(JSON.stringify({json.dumps(grid)}.map(x => units(...x).n)))"], capture_output=True, text=True, check=True)
    assert json.loads(run.stdout) == [service.units(*g) for g in grid]


def test_unit_log_is_settled_without_storing_odds(client):
    with db.connect() as con:
        assert "odds" not in {r["name"] for r in con.execute("PRAGMA table_info(unit_log)")}
        m = con.execute("SELECT * FROM matches WHERE home_goals IS NOT NULL AND home_goals<>away_goals LIMIT 1").fetchone()
        con.execute("INSERT INTO unit_log(match_id,subject,market,line,selection,units,p,need,method) VALUES(?,'hold',?,NULL,?,3,.6,.55,'marked')",
                    (m["id"], ("goals" if m["sport"] == "fodbold" else "points") + ":vinder", "home" if m["home_goals"] > m["away_goals"] else "away"))
        service.settle(con)
        got = [r for r in service.unit_record(con) if r["units"] == 3][0]
        assert got["settled"] == 1 and got["hit_rate"] == 1
        con.execute("DELETE FROM unit_log")


def test_tips_lock_first_odds_and_count_money(client):
    with db.connect() as con:
        ms = con.execute("SELECT * FROM matches WHERE home_goals IS NOT NULL AND home_goals<>away_goals LIMIT 3").fetchall()
        for m, won, odds in zip(ms, (True, False, True), (2.5, 1.8, 2.0)):
            home = m["home_goals"] > m["away_goals"]
            sel = ("home" if home else "away") if won else ("away" if home else "home")
            stat = "goals" if m["sport"] == "fodbold" else "points"
            con.execute("INSERT INTO tips(created_at,match_id,subject,market,line,selection,text,units,p,odds,book,last_odds,method) VALUES(?,?,'hold',?,NULL,?,'TEST',4,.6,?,'TEST',?,'marked')",
                        (db.now(), m["id"], f"{stat}:vinder", sel, odds, odds))
        service.settle(con)
        h = service.history(con)
        assert (h["total"]["settled"], h["total"]["hits"], h["total"]["staked"]) == (3, 2, 12)
        assert h["total"]["profit"] == pytest.approx(4 * 1.5 - 4 + 4)
        assert [g["title"] for g in h["groups"]] == ["Units", "Sport", "Liga", "Type spil"] and h["groups"][0]["rows"][0]["name"] == "4 units"
        con.execute("DELETE FROM tips")
    assert client.get("/api/history").json()["items"] == []


def test_old_tips_survive_new_method(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "gammel.db")
    con = sqlite3.connect(tmp_path / "gammel.db")
    con.execute("CREATE TABLE tips(created_at TEXT NOT NULL, match_id TEXT NOT NULL, subject TEXT NOT NULL, market TEXT NOT NULL, line REAL, selection TEXT NOT NULL, text TEXT NOT NULL, "
                "units INTEGER NOT NULL, p REAL NOT NULL, odds REAL NOT NULL, book TEXT NOT NULL, last_odds REAL NOT NULL, status TEXT NOT NULL DEFAULT 'afventer', actual TEXT, PRIMARY KEY(match_id, subject, market))")
    con.execute("INSERT INTO tips VALUES('2026','TEST','hold','goals:vinder',NULL,'home','TEST',4,.6,2,'TEST',2,'afventer',NULL)")
    con.commit(), con.close()
    db.init(), db.init()
    with db.connect() as con:
        assert [tuple(r) for r in con.execute("SELECT match_id, units, method FROM tips")] == [("TEST", 4, "model")]


def test_adjust_keeps_average_match():
    prm = teams.Params(margin=1.3, level=.5)
    assert teams.adjust(1.6, 1.2, 1.4, 1.6 / 1.4, 1.2 / 1.4, prm) == (pytest.approx(1.6), pytest.approx(1.2))
    mh, ma = teams.adjust(2.6, .8, 1.4, 1.6 / 1.4, 1.2 / 1.4, prm)
    assert mh + ma == pytest.approx(2.8 + .5 * .6) and mh - ma == pytest.approx(.4 + 1.3 * 1.4)


def test_player_stats_are_collected_once_and_kept_apart(tmp_path, monkeypatch):
    import httpx
    from datetime import date
    from app.sources import spillerdata as sd
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "sport.db")
    monkeypatch.setenv("PROPLINE_KEY", "x")
    monkeypatch.setattr(sd.time, "sleep", lambda s: None)
    calls = []
    stats = [dict(player_name=f"S{i}", player_id=f"espn:{i}", team_abbr="AAA" if i < 11 else "BBB", stat_type=k, stat_value=v)
             for i in range(22) for k, v in dict(yellow_cards=float(i == 3), red_cards=float(i == 4), assists=2. * (i == 5), minutes=90. * (i != 21), started=1.).items()]

    def answer(req):
        calls.append(req.url.path)
        if req.url.path.endswith("/scores"):
            hit = "epl" in req.url.path and req.url.params["date_from"] <= "2026-08-20" <= req.url.params["date_to"]
            return httpx.Response(200, json=[dict(id="1", commence_time="2026-08-20T18:00:00Z", home_team="A", away_team="B", status="final")] if hit else [])
        return httpx.Response(200, json=dict(stats=stats), headers={"x-daily-remaining": "900"})
    c = httpx.Client(transport=httpx.MockTransport(answer))
    assert sd.collect(c, today=date(2026, 9, 1)) == 1 and sd.collect(c, today=date(2026, 9, 1)) == 0
    assert sum(p.endswith("/stats") for p in calls) == 1
    con = sd.connect()
    assert con.execute("SELECT COUNT(*), SUM(cards), SUM(assists) FROM lines").fetchone()[:] == (21, 2, 2)
    con.close()
    assert sd.path().parent != db.DB_PATH.parent  # ligger ikke sammen med den database, som udgives


# ---------- Kort og assists (opdigtede testdata) ----------
@pytest.fixture
def props_db(tmp_path, monkeypatch):
    import random
    from app import props, service
    from app.sources import spillerdata as sd
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "sport.db")
    monkeypatch.setattr(service, "today", lambda: "2026-12-29")
    monkeypatch.setattr(db, "now", lambda: "2026-12-29T12:00:00+00:00")
    db.init()
    rnd, teams_, day = random.Random(1), [f"Hold {chr(65 + i)}" for i in range(16)], date(2026, 8, 15)
    n = 0
    with db.connect() as con, sd.connect() as raw:
        for week in range(16):
            order = teams_[week % 16:] + teams_[:week % 16]
            for a, b in zip(order[::2], order[:0:-2]):
                n += 1
                con.execute("INSERT INTO matches(id,source,sport,league,season,date,round,home,away,home_goals,away_goals) VALUES(?,'t','fodbold','Premier League','2026-27',?,1,?,?,1,0)", (f"m{n}", day.isoformat(), a, b))
                raw.execute("INSERT INTO events VALUES(?,?,?,?,?,1)", (str(n), "Premier League", f"{day}T14:00:00Z", a, b))
                for t in (a, b):
                    for j in range(14):
                        raw.execute("INSERT INTO lines VALUES(?,?,?,?,?,?,?,?,?)", (str(n), t + str(j), f"{t} Spiller{j}", t[-1], "F" if j > 9 else "CD-L", 1, 90 if j < 9 else 40,
                                                                                   int(rnd.random() < (.8 if j == 0 else .1)), int(j == 1 and rnd.random() < .6)))
            day += timedelta(8)
        con.execute("INSERT INTO matches(id,source,sport,league,season,date,round,home,away) VALUES('ny','t','fodbold','Premier League','2026-27','2026-12-30',17,'Hold A','Hold B')")
        con.execute("INSERT INTO scorers VALUES('m1',?,'H. Spiller0',1,0)", (con.execute("SELECT home FROM matches WHERE id='m1'").fetchone()[0],))
        raw.commit()
        con.commit()
        assert sd.assess(con, lambda *a: None, date(2026, 12, 29)) > 40
    raw.close()
    return sd


def test_props_find_the_right_players(props_db):
    from app import service
    with db.connect() as con:
        rows = [dict(r) for r in con.execute("SELECT * FROM props WHERE match_id='ny'")]
        card = {r["name"]: r["p"] for r in rows if r["market"] == "kort"}
        assist = {r["name"]: r["p"] for r in rows if r["market"] == "assist"}
        assert max(card, key=card.get) in ("Hold A Spiller0", "Hold B Spiller0") and card["Hold A Spiller0"] > 2 * card["Hold A Spiller5"]
        assert max(assist, key=assist.get) in ("Hold A Spiller1", "Hold B Spiller1")
        assert all(r["lo"] <= r["p"] <= r["hi"] for r in rows)
        d = service.match_detail(con, "ny")
        who = next(p for p in d["players"] if p["name"] == "Hold A Spiller0")
        assert who["props"]["kort"]["games"] == 16 and "propline" in d["sources"] and d["props_reason"] is None
        e = service.estimate(con, "ny", who["player_id"], "kort", .5)
        assert [o["label"] for o in e["options"]] == ["Får kort", "Får ikke kort"] and e["source"] == "PropLine" and abs(sum(o["p"] for o in e["options"]) - 1) < 1e-9
        assert service.player_page(con, who["player_id"])["props"]
        # Toplisten tager kun "ja", og bookmakerens navn findes.
        con.execute("INSERT INTO prices VALUES('ny','navn|Spiller0','kort',.5,'over','unibet',2.5,?)", (db.now(),))
        con.execute("INSERT INTO prices VALUES('ny','navn|Hold A Spiller0','kort',.5,'over','unibet',2.4,?)", (db.now(),))
        service.rank(con)
        got = con.execute("SELECT text, selection FROM outcomes WHERE market='kort'").fetchall()
        assert "Hold A Spiller0 får kort" in {r["text"] for r in got} and {r["selection"] for r in got} == {"over"}
        assert [i for i in service.prices(con)["items"] if i[2] == "kort"] == [["ny", who["player_id"], "kort", .5, "over", "Unibet (international)", 2.4, None]]


def test_other_spellings_of_a_team_are_joined(props_db):
    events, _ = props_db.load()
    first = next(e for e in events if e["home"] == "Hold C")
    with db.connect() as con:
        out, strange = props_db.rename(con, [first | dict(home="Citys drenge"), first | dict(home="Citys drenge", start="2026-11-01T14:00:00Z")], date(2026, 12, 29))
        assert not strange and {e["home"] for e in out} == {"Hold C"}
        assert props_db.rename(con, [first | dict(home="X", away="Y")], date(2026, 12, 29)) == ([], [("Premier League", "X"), ("Premier League", "Y")])


def test_props_are_settled_and_void_without_playing(props_db):
    from app import service
    with db.connect() as con, props_db.connect() as raw:
        con.execute("UPDATE matches SET home_goals=1, away_goals=1 WHERE id='ny'")
        # Målkilden skriver navnet kortere, men det er samme spiller.
        assert con.execute("SELECT 1 FROM props WHERE subject='fb|Premier League|Hold A|H. Spiller0'").fetchone()
        ask = lambda who, market: service.outcome(con, dict(subject=con.execute("SELECT subject FROM props WHERE match_id='ny' AND name=?", (f"Hold A Spiller{who}",)).fetchone()[0], market=market, line=.5, selection="over"), service.get_match(con, "ny"))
        assert ask(0, "kort") is None  # facit er ikke hentet endnu
        raw.execute("INSERT INTO events VALUES('ny1','Premier League','2026-12-30T14:00:00Z','Hold A','Hold B',1)")
        for j, (c, a) in enumerate([(1, 0), (0, 2), (0, 0)]):
            raw.execute("INSERT INTO lines VALUES('ny1',?,?,'A','',1,90,?,?)", (f"Hold A{j}", f"Hold A Spiller{j}", c, a))
        raw.commit()
        props_db.assess(con, lambda *a: None, date(2026, 12, 31))
        assert ask(0, "kort") == ("ramt", "fik kort") and ask(1, "assist") == ("ramt", "2 assists") and ask(2, "kort") == ("ikke ramt", "intet kort")
        assert ask(3, "kort") == ("annulleret", "kom ikke på banen")
    raw.close()


def test_props_never_use_the_match_itself():
    from app import props
    s = props.Season("cards", {("X", "A"): "A", ("X", "B"): "B"})
    e = dict(id="1", league="X", start="2026-09-01T00:00:00Z", home="A", away="B")
    row = lambda c: [dict(player="p", name="P", abbr="A", pos="F", minutes=90, cards=c)]
    s.add(e, row(0))
    before = s.features("X", "p", "B", True)
    s.add(e, row(1))
    assert s.features("X", "p", "B", True) != before and before[1] == 0
    assert [props.group(x) for x in ("G", "CD-L", "LB", "CM-R", "DM", "AM-R", "F", "SUB", "")] == ["G", "D", "D", "M", "M", "F", "F", "", ""]


def test_propline_card_and_assist_markets():
    from app.sources import propline
    ev = dict(home_team="A", away_team="B", bookmakers=[dict(key="unibet", markets=[
        dict(key="player_cards", outcomes=[dict(name="Yes", description="Ao Tanaka", price=350)]),
        dict(key="player_assists", outcomes=[dict(name="Yes", description="Ao Tanaka", price=600)]),
        dict(key="player_assists", outcomes=[dict(name="2+ Assists", description="Ao Tanaka", price=6000)])])])
    assert propline.parse(ev, "Premier League") == [("navn|Ao Tanaka", "kort", .5, "over", "unibet", 4.5), ("navn|Ao Tanaka", "assist", .5, "over", "unibet", 7.0)]


# ---------- Brugerens egne spil ----------
def test_own_bets_are_settled_in_kroner_and_kept(client):
    m = next_match(client)
    call = lambda path, **b: web.handle(path, "POST", json.dumps(b))
    bet = lambda sel, **kw: dict(match_id=m["id"], subject="hold", market="points:vinder", selection=sel) | dict(stake=40, price=2.1, book="Testbook", units=4) | kw
    assert call("list", **bet("home"))[0]
    assert client.post("/api/list", json=bet("away", stake=10, price=3, book=None, units=None)).status_code == 200
    assert call("list", **bet("away", stake=5, price=3, units=0))[0]
    assert call("list", match_id=m["id"], subject="hold", market="points:vinder", selection="home")[0]  # gemt, men ikke spillet
    for bad in (dict(stake=0), dict(stake=-5), dict(price=1), dict(price=None), dict(stake=True), dict(stake="40")):
        assert not call("list", **bet("home", **bad))[0]
    d = json.loads(web.handle("list")[1])
    assert d["bets"]["total"]["open"] == 55 and d["bets"]["total"]["waiting"] == 3 and len(d["items"]) == 4
    with db.connect() as con:
        con.execute("UPDATE matches SET home_goals=30, away_goals=10 WHERE id=?", (m["id"],))
    web.import_mine(web.export_mine())  # kopien har spillene med og giver ingen dubletter
    d = json.loads(web.handle("list")[1])
    t = d["bets"]["total"]
    assert (t["settled"], t["hits"], t["staked"]) == (3, 1, 55) and t["profit"] == pytest.approx(40 * 1.1 - 15) and d["settled"] == 1
    assert {(r["name"], r["saved"]) for r in d["bets"]["groups"][0]["rows"]} == {("4 units", 1), ("Ukendt", 1), ("Intet spil", 1)}
    # Bookmakeren afgjorde anderledes: indsatsen retur, og siden tilbage til appens eget facit.
    won = next(i for i in d["items"] if i["stake"] == 40)
    assert call("result", id=won["id"], status="annulleret")[0]
    assert json.loads(web.handle("list")[1])["bets"]["total"]["profit"] == -15
    assert client.post("/api/result", json=dict(id=won["id"], status="afventer")).status_code == 200
    assert next(i for i in json.loads(web.handle("list")[1])["items"] if i["id"] == won["id"])["status"] == "ramt"
    assert not call("result", id=won["id"], status="x")[0] and not call("result", id=99999, status="ramt")[0]
    assert "begyndt" in json.loads(call("list", **bet("home"))[1])["unavailable"]


def test_backup_from_before_bets_can_be_loaded(client):
    m = next_match(client)
    web.handle("list", "POST", json.dumps(dict(match_id=m["id"], subject="hold", market="points:vinder", selection="home")))
    old = json.loads(web.export_mine())
    for r in old["list"]:
        for k in ("stake", "book", "units"):
            r.pop(k)
    with db.connect() as con:
        con.execute("DELETE FROM predictions WHERE kind='bruger'")
    web.import_mine(json.dumps(old))
    assert [i["stake"] for i in json.loads(web.handle("list")[1])["items"]] == [None]
    old["list"][0] |= dict(stake=-1, odds=2)
    with pytest.raises(ValueError, match="ikke en kopi"):
        web.import_mine(json.dumps(old))


def test_old_one_unit_rows_are_set_aside_once(client, tmp_path):
    put = lambda con, n: con.execute("INSERT INTO unit_log(match_id,subject,market,line,selection,units,p,need,method) VALUES('TEST','hold','x',NULL,'home',?,.5,.5,'marked')", (n,))
    count = lambda: {r["units"]: r["saved"] for r in service.unit_record(con)}
    with db.connect() as con:
        con.execute("DELETE FROM unit_log")
        con.execute("PRAGMA user_version=0")
        put(con, 1), put(con, 2)
    db.init()
    with db.connect() as con:
        assert count() == {2: 1}
        put(con, 1)
    publish.build(tmp_path / "site", with_runtime=False)  # mærket følger med den udgivne database
    web.load((tmp_path / "site/data/sport.db.gz").read_bytes())
    with db.connect() as con:
        assert count() == {2: 1, 1: 1}
        con.execute("DELETE FROM unit_log")


def test_player_odds_are_tracked_apart_from_suggestions(client, monkeypatch):
    m = next_match(client)
    with db.connect() as con:
        con.execute("DELETE FROM tips")
        con.execute("DELETE FROM outcomes")
        rows = [("a", .5, 2.1), ("b", .5, 1.9), ("c", .5, 3.)]  # +5 %, -5 % og mistænkeligt høj
        for name, p, _ in rows:
            con.execute("INSERT INTO outcomes VALUES('x',?,?,'maal',.5,'over',?,?,.4,.6,'middel',NULL,NULL)", (m["id"], f"fb|TEST|T|{name}", name, p))
        monkeypatch.setattr(service, "prices", lambda con: dict(updated=db.now(), market=[], items=[[m["id"], f"fb|TEST|T|{n}", "maal", .5, "over", "TEST", o, None] for n, _, o in rows]))
        service.log_units(con)
        assert [tuple(r) for r in con.execute("SELECT text, units, odds, method FROM tips")] == [("a", 1, 2.1, "spiller")]
        h = service.history(con)
        assert h["players"]["saved"] == 1 and h["total"]["saved"] == 0 and h["items"] == [] and h["old"] == 0
        con.execute("DELETE FROM tips")
        con.execute("DELETE FROM outcomes")


# ---------- Spillerodds i NBA og NFL ----------
def books_event(home, away, day, market, player, pid, line, prices):
    return dict(id="1", home_team=home, away_team=away, commence_time=f"{day}T23:00:00+00:00", bookmakers=[dict(key=b, markets=[dict(key=market, line_type="main", outcomes=[
        dict(name=n, description=who, player_id=i, point=line, price=o) for n, o in zip(("Over", "Under"), pair)])]) for b, who, i, pair in ((b, player if b != "unibet" else player + " Jr.", pid if b != "bovada" else None, pair) for b, pair in prices.items())])


def test_player_lines_are_joined_across_books():
    from app.sources import propline
    e = books_event("Denver Nuggets", "Phoenix Suns", "2027-01-02", "player_points", "Tést P. Spiller", "nba:7", 24.5, dict(pinnacle=(-110, -120), draftkings=(-112, -108), bovada=(-110, -110), unibet=(105, -130)))
    rows, names, _ = propline.athletes(propline.parse(e, "NBA"))
    assert {r[0] for r in rows} == {"nb|nba:7"} and len(rows) == 8 and names["nb|nba:7"] == "Tést P. Spiller Jr."
    e["bookmakers"] = [b for b in e["bookmakers"] if b["key"] != "unibet"]
    assert propline.athletes(propline.parse(e, "NBA"))[0] == []  # ingen af brugerens bookmakere har grænsen
    e = books_event("Buffalo Bills", "Miami Dolphins", "2027-01-02", "player_receptions", "D.J. Prøve", None, 3.5, dict(unibet=(105, -130)))
    rows, _, strange = propline.athletes(propline.parse(e, "NFL"), {"00-1": "DJ Prøve", "00-2": "DJ Anden"})
    assert {r[:3] for r in rows} == {("00-1", "receptions", 3.5)} and not strange
    assert propline.athletes(propline.parse(e, "NFL"), {"00-2": "Xx Yy"})[2] == {"D.J. Prøve Jr."}


def test_nba_player_odds_from_market_to_result(client):
    import httpx
    from datetime import date, timedelta
    from app import nba
    day, sid, body = (date.today() + timedelta(1)).isoformat(), "nb|nba:7", dict(subject="nb|nba:7", market="nba_point", line=24.5)
    with db.connect() as con:
        con.execute("DELETE FROM prices")
        con.execute("INSERT INTO matches(id,source,sport,league,season,date,home,away) VALUES('NBATEST','x','nba','NBA','2026-27',?,'TESTHJEM','TESTUDE')", (day,))
        for b, over, under in (("pinnacle", 1.9, 1.9), ("draftkings", 1.88, 1.92), ("fanduel", 1.92, 1.88), ("unibet", 2.1, 1.7)):
            con.executemany("INSERT INTO prices VALUES('NBATEST',?,'nba_point',24.5,?,?,?,?)", [(sid, s, b, o, db.now()) for s, o in (("over", over), ("under", under))])
        assert nba.refresh(con, {sid: "Test Spiller"}, service.BOOKS, service.MARKET) == 1
        service.rank(con)
        top = {r["selection"]: r for r in con.execute("SELECT * FROM outcomes WHERE match_id='NBATEST' AND subject=?", (sid,))}
        assert top["over"]["p"] == pytest.approx(.5) and top["over"]["text"] == "Test Spiller: over 24,5 point"
        assert [x[:5] for x in service.prices(con)["market"] if x[1] == sid] and service.log_units(con)
        assert con.execute("SELECT units FROM tips WHERE match_id='NBATEST' AND method='marked'").fetchone()[0] >= 1
        d = service.match_detail(con, "NBATEST")
        assert d["players"][0]["markets"] == {"nba_point": 24.5} and "propline" in d["sources"]
        con.execute("DELETE FROM prices")  # som i den offentliggjorte database
    e = json.loads(web.handle("estimate", "POST", json.dumps(dict(match_id="NBATEST", **body)))[1])
    assert e["options"][0]["p"] == pytest.approx(.5) and e["source"] == "PropLine"
    assert "grænser (24,5)" in json.loads(web.handle("estimate", "POST", json.dumps(dict(match_id="NBATEST", **body | dict(line=20.5))))[1])["unavailable"]
    assert web.handle("list", "POST", json.dumps(dict(match_id="NBATEST", selection="over", stake=10, price=2.1, **body)))[0]
    stats = [dict(player_name=n, player_id=i, stat_type=k, stat_value=v) for n, i in [("Test Spiller", "nba:7")] + [(f"S{x}", None) for x in range(20)] for k, v in (("points", 30.), ("minutes", 31.))]

    def answer(req):
        if req.url.path.endswith("/scores"):
            return httpx.Response(200, json=[dict(id="9", status="final", home_team="H", away_team="U", commence_time=f"{day}T23:00:00+00:00")])
        return httpx.Response(200, json=dict(stats=stats))
    with db.connect() as con, httpx.Client(transport=httpx.MockTransport(answer)) as c:
        con.execute("UPDATE matches SET home_goals=100, away_goals=90 WHERE id='NBATEST'")
        name = lambda n, league, known: dict(H="TESTHJEM", U="TESTUDE")[n]
        assert nba.results(con, c, "https://x.test", {}, name, 0, lambda *_: None) == 1
        service.settle(con)
        assert tuple(con.execute("SELECT status, actual FROM predictions WHERE match_id='NBATEST'").fetchone()) == ("ramt", "30")
        assert nba.outcome(con, dict(subject=sid, market="nba_point", line=30.5, selection="over"), dict(id="NBATEST", date=day))[0] == "ikke ramt"
        for t in ("predictions", "tips", "unit_log", "outcomes", "nba_props"):
            con.execute(f"DELETE FROM {t} WHERE match_id='NBATEST'")
        con.execute("DELETE FROM matches WHERE id='NBATEST'")


def test_closing_odds_are_locked_at_kickoff(client):
    from datetime import datetime, timedelta, timezone
    t0 = datetime.now(timezone.utc)
    at = lambda h: (t0 + timedelta(hours=h)).isoformat(timespec="seconds")

    def quote(con, home, seen):
        con.execute("DELETE FROM prices")
        con.executemany("INSERT INTO prices VALUES('SLUT','hold','points:vinder',NULL,?,?,?,?)",
                        [(s, b, o, seen) for b in ("pinnacle", "unibet") for s, o in (("home", home), ("away", 1.95))])
    with db.connect() as con:
        con.execute("INSERT INTO matches(id,source,sport,league,season,date,home,away) VALUES('SLUT','x','nba','NBA','2026-27',?,'TESTHJEM','TESTUDE')", (at(5)[:10],))
        con.execute("INSERT INTO tips(created_at,match_id,subject,market,line,selection,text,units,p,odds,book,last_odds,method) VALUES(?,'SLUT','hold','points:vinder',NULL,'home','TEST',2,.5,2.1,'TEST',2.1,'marked')", (at(0),))
        con.execute("INSERT INTO starts VALUES('SLUT',?)", (at(5),))  # kilden selv mangler starttid
        quote(con, 1.95, at(0))
        assert service.log_close(con, at(0)) == 1
        tip = lambda: con.execute("SELECT * FROM tips WHERE match_id='SLUT'").fetchone()
        assert tip()["close_p"] == pytest.approx(.5) and service.close_value(tip(), at(4)) is None  # ikke begyndt
        assert service.close_value(tip(), at(6)) is None and service.close_sum([tip()], at(6))["begun"] == 1  # 5 timer før start er for gammelt
        quote(con, 1.80, at(4))
        assert service.log_close(con, at(4)) == 1
        locked = tip()["close_p"]
        quote(con, 1.10, at(6))
        assert service.log_close(con, at(6)) == 0 and tip()["close_p"] == locked > .5
        got = service.close_sum([tip()], at(6))
        assert got["n"] == 1 and got["beat"] == 1 and got["mean"] == pytest.approx(2.1 * locked - 1) and got["lo"] is None
        con.execute("DELETE FROM prices WHERE book='pinnacle'")
        assert service.log_close(con, at(4.5)) == 0 and tip()["close_p"] == locked
        many = [dict(tip()) | dict(match_id=str(i), odds=2.1 + i / 1000) for i in range(30)]
        s = service.close_sum(many, at(6))
        assert s["games"] == 30 and s["lo"] < s["mean"] < s["hi"]
        for t in ("tips", "starts", "prices"):
            con.execute(f"DELETE FROM {t} WHERE match_id='SLUT'")
        con.execute("DELETE FROM matches WHERE id='SLUT'")


# ---------- Ligaer kun til odds ----------
def test_odds_only_league_from_market_to_result(client):
    import httpx
    from datetime import datetime, timedelta, timezone
    from app import market
    now = datetime.now(timezone.utc)
    start = now + timedelta(days=2)
    e = dict(id="77", home_team="TESTHJEM", away_team="TESTUDE", commence_time=start.isoformat())
    with db.connect() as con:
        before = len(con.execute("SELECT 1 FROM matches").fetchall())
        mid = market.match(con, "FA Cup", e)
        assert market.match(con, "FA Cup", e | dict(id="78", commence_time=(start + timedelta(days=1)).isoformat())) == mid  # flyttet og nyt id
        market.match(con, "FA Cup", e)
        assert len(con.execute("SELECT 1 FROM matches").fetchall()) == before + 1
        put = lambda b, mk, line, o: con.executemany("INSERT INTO prices VALUES(?,'hold',?,?,?,?,?,?)", [(mid, mk, line, s, b, x, db.now()) for s, x in o.items()])
        con.execute("DELETE FROM prices")
        for b, x in (("pinnacle", 2.0), ("draftkings", 1.98), ("bovada", 2.02), ("unibet", 2.2)):
            put(b, "goals:vinder", None, dict(home=x, draw=3.6, away=4.0))
            put(b, "goals:total", 2.5, dict(over=1.9, under=1.95))
            if b != "unibet":
                put(b, "goals:total", 3.5, dict(over=3.0, under=1.38))  # ingen af brugerens bookmakere
        assert market.refresh(con, service.BOOKS, service.MARKET, service.needed) == 2
        service.rank(con)
        rows = con.execute("SELECT * FROM outcomes WHERE match_id=?", (mid,)).fetchall()
        assert {(r["market"], r["line"]) for r in rows} == {("goals:vinder", None), ("goals:total", 2.5)}
        assert sum(r["p"] for r in rows if r["market"] == "goals:vinder") == pytest.approx(1, abs=1e-3)
        assert service.log_units(con) and con.execute("SELECT selection FROM tips WHERE match_id=? AND method='marked'", (mid,)).fetchone()[0] == "home"
        assert con.execute("SELECT model_p FROM tips WHERE match_id=?", (mid,)).fetchone()[0] is None  # ingen model i ligaen
        d = service.match_detail(con, mid)
        assert d["only"] and [t["key"] for t in d["team_markets"]] == ["goals:vinder", "goals:total"] and d["form"] == []
        assert "FA Cup" not in {c["league"] for c in service.status(con)["coverage"]}
        assert not [r for r in service.search(con, "testhjem") if r["kind"] == "hold"] and service.search(con, "testhjem")[0]["key"] == mid
        assert service.snapshot(con) >= 0 and not con.execute("SELECT 1 FROM predictions WHERE match_id=?", (mid,)).fetchone()
        con.execute("DELETE FROM prices")
    got = json.loads(web.handle("estimate", "POST", json.dumps(dict(match_id=mid, subject="hold", market="goals:total", line=2.5)))[1])
    assert got["source"] == "PropLine" and "90 minutter" in got["warnings"][0]
    assert "(2,5)" in json.loads(web.handle("estimate", "POST", json.dumps(dict(match_id=mid, subject="hold", market="goals:total", line=4.5)))[1])["unavailable"]

    half = lambda h1, h2: [dict(stat_type=f"period_h{i}_{s}", stat_value=v) for i, h in ((1, h1), (2, h2)) for s, v in zip(("home", "away"), h)]

    def answer(req):
        if req.url.path.endswith("/scores"):
            return httpx.Response(200, json=[e | dict(status="final", home_score=2, away_score=1, period="AET")])
        return httpx.Response(200, json=dict(stats=half((0, 1), (1, 0))))
    with db.connect() as con, httpx.Client(transport=httpx.MockTransport(answer)) as c:
        assert market.results(con, c, "https://x.test/", {}, 0, lambda *_: None, now) == 0  # ikke spillet endnu
        assert market.results(con, c, "https://x.test/", {}, 0, lambda *_: None, start + timedelta(hours=3)) == 1
        assert tuple(con.execute("SELECT home_goals, away_goals FROM matches WHERE id=?", (mid,)).fetchone()) == (1, 1)  # sejren i forlænget tid tæller ikke
        service.settle(con)
        assert con.execute("SELECT status FROM tips WHERE match_id=?", (mid,)).fetchone()[0] == "ikke ramt"
        con.execute("UPDATE matches SET home_goals=NULL, away_goals=NULL, date=? WHERE id=?", ((now - timedelta(days=20)).date().isoformat(), mid))
        con.execute("UPDATE tips SET status='afventer' WHERE match_id=?", (mid,))
        service.settle(con)
        assert con.execute("SELECT status FROM tips WHERE match_id=?", (mid,)).fetchone()[0] == "annulleret"
        for t in ("tips", "unit_log", "outcomes", "market_lines"):
            con.execute(f"DELETE FROM {t} WHERE match_id=?", (mid,))
        con.execute("DELETE FROM matches WHERE id=?", (mid,))
    assert market.full_time(dict(home_score=2, away_score=0, period=None), None) == (2, 0) and market.full_time(dict(home_score=2, away_score=1, period="AET"), None) is None
    assert market.full_time(dict(home_score=1, away_score=1), []) is None
    names = open(service.__file__.replace("app/service.py", "static/app.js"), encoding="utf-8").read().split("const ODDS = ")[1].split(";")[0]
    assert json.loads(names) == list(market.LEAGUES)  # skærmen og beregningen har samme ligaer


def test_models_opinion_is_locked_with_the_tip(client):
    with db.connect() as con:
        service.rank(con)
        r = con.execute("SELECT o.* FROM outcomes o JOIN matches m ON m.id=o.match_id WHERE o.market='points:vinder' AND o.selection='home' LIMIT 1").fetchone()
        mid, model = r["match_id"], round(r["p"], 4)
        con.execute("DELETE FROM prices")
        for b, x in (("pinnacle", 2.0), ("draftkings", 2.0), ("bovada", 2.0), ("unibet", 2.2)):
            con.executemany("INSERT INTO prices VALUES(?,'hold','points:vinder',NULL,?,?,?,?)", [(mid, s, b, o, db.now()) for s, o in (("home", x), ("away", 1.85))])
        assert service.log_units(con)
        tip = lambda: con.execute("SELECT * FROM tips WHERE match_id=? AND method='marked'", (mid,)).fetchone()
        assert tip()["model_p"] == model and service.agrees(tip()) == (model * 2.2 > 1)
        con.execute("UPDATE outcomes SET p=.99 WHERE match_id=?", (mid,))
        service.log_units(con)
        assert tip()["model_p"] == model
        names = {c["name"]: c for c in service.history(con)["close"]}
        assert ("Heraf: modellen enig" in names) != ("Heraf: modellen uenig" in names)
        for t in ("tips", "unit_log", "prices"):
            con.execute(f"DELETE FROM {t} WHERE match_id=?", (mid,))


def alarm_code(least=1, endpoint="https://web.push.apple.com/TESTDATA"):
    """Kode, som telefonen laver den. Nøglerne er fra eksemplet i RFC 8291."""
    return alarm.b64(json.dumps(dict(min=least, endpoint=endpoint, auth="BTBZMqHH6r4Tts7J_aSIgg", d="yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw",
                                     p256dh="BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4")).encode())


def test_alarm_encryption_matches_the_standard():
    from cryptography.hazmat.primitives.asymmetric import ec
    c = alarm.read(alarm_code())
    own = ec.derive_private_key(int.from_bytes(alarm.raw(c["d"])), ec.SECP256R1())
    assert alarm.b64(alarm.encrypt(c, b"When I grow up, I want to be a watermelon", alarm.raw("DGv6ra1nlYgDCS1FRnbzlw"), own)) == (
        "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")
    head, body, sign = alarm.permit(c, "https://example.org").split("t=")[1].split(",")[0].split(".")
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
    s = alarm.raw(sign)
    own.public_key().verify(encode_dss_signature(int.from_bytes(s[:32]), int.from_bytes(s[32:])), f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256()))
    assert json.loads(alarm.raw(body))["aud"] == "https://web.push.apple.com"


def test_alarm_is_sent_once_and_leaks_nothing(client, monkeypatch, capsys, tmp_path):
    for bad in ("", "abc", alarm_code(endpoint="https://example.org/x"), alarm_code(endpoint="https://web.push.apple.com.example.org/x"), alarm_code(6)):
        assert alarm.read(bad) is None
    with db.connect() as con:
        service.rank(con)
        r = con.execute("SELECT o.* FROM outcomes o JOIN matches m ON m.id=o.match_id WHERE o.market='points:vinder' AND o.selection='home' LIMIT 1").fetchone()
        mid = r["match_id"]

        def offer(home):
            con.execute("DELETE FROM prices")
            for b, x in (("pinnacle", 2.0), ("draftkings", 2.0), ("bovada", 2.0), ("unibet", home)):
                con.executemany("INSERT INTO prices VALUES(?,'hold','points:vinder',NULL,?,?,?,?)", [(mid, s, b, o, db.now()) for s, o in (("home", x), ("away", 1.95 if x == 2.0 else 1.85))])

        def ready():
            alarm.prepare(con)
            return json.loads(alarm.queue().read_text("utf-8")) if alarm.queue().exists() else []
        offer(2.05)
        low = alarm.current(con)
        assert len(low) == 1 and low[0]["text"] == r["text"] and low[0]["units"] in (1, 2)
        monkeypatch.delenv("ALARM", raising=False)
        assert ready() == [] and alarm.status() is None
        monkeypatch.setenv("ALARM", "forkert")
        assert ready() == [] and alarm.status()["ok"] is False
        monkeypatch.setenv("ALARM", alarm_code(3))
        assert [m["title"] for m in ready()] == ["Alarmen er slået til"]  # for få units
        assert ready() == []
        offer(2.2)
        n = alarm.current(con)[0]["units"]
        assert n >= 3
        got = ready()
        assert len(got) == 1 and f"{n} units" in got[0]["title"] and r["text"] in got[0]["body"] and "2,20" in got[0]["body"] and "18+" in got[0]["body"]
        assert ready() == []  # samme forslag igen
        con.execute("UPDATE alarms SET units=1")
        assert len(ready()) == 1  # flere units end sidst
        con.execute("UPDATE matches SET kickoff_utc='2020-01-01T00:00:00Z' WHERE id=?", (mid,))
        assert alarm.current(con) == []  # begyndt
        many = [dict(n=0, units=u, text=f"Udfald {u}", odds=2.0) for u in (5, 4, 3, 2)]
        assert alarm.message(many)["title"] == "4 nye forslag, op til 5 units" and "og 1 mere" in alarm.message(many)["body"]
    import httpx
    for answers, fine, calls in (([201], True, 1), ([500, 201], True, 2), ([410], True, 1), ([403], False, 1), ([500] * 4, False, 4)):
        alarm.queue().write_text(json.dumps([dict(title="TESTDATA", body="x")]), "utf-8")
        seen, left = [], list(answers)

        def reply(q):
            seen.append(q)
            return httpx.Response(left.pop(0))
        assert alarm.send("https://example.org", httpx.Client(transport=httpx.MockTransport(reply)), 0) is fine and len(seen) == calls
        assert b"TESTDATA" not in seen[0].content and seen[0].headers["ttl"] == "7200" and not alarm.queue().exists()
    from app import publish
    publish.build(tmp_path / "site", with_runtime=False)
    start = json.loads((tmp_path / "site/data/start.json").read_text("utf-8"))
    assert start["alarm"] == dict(id=alarm.ident(), ok=True)
    secret, out = alarm_code(3), capsys.readouterr()
    import gzip
    for text in (out.out + out.err, json.dumps(start), gzip.decompress((tmp_path / "site/data/sport.db.gz").read_bytes()).decode("latin-1")):
        assert secret not in text
        assert "web.push.apple" not in text and "yfWPiYE" not in text


def test_speech_chances():
    from app import tale
    assert tale.mentions("grønl[aæ]nd", "Grønland, grønlandske og Sydgrønland") == 2
    always, never = {y: 1 for y in range(2018, 2026)}, {y: 0 for y in range(2018, 2026)}
    up, mid, down = tale.chance(always)[0], tale.chance({**never, 2024: 1})[0], tale.chance(never)[0]
    assert up > .8 > mid > down > 0 and tale.chance(never, step=2)[0] > down
    assert tale.chance({**never, 2025: 1}, before=2025) == tale.chance({**never}, before=2025)  # talen, der gættes på, tæller ikke
    p, lo, hi = tale.chance({**never, 2024: 1})
    assert tale.index({2024: "Hav og hav, e-mail 12", 2025: "Håb " * 12}) == {"e-mail": "10", "hav": "20", "håb": "09", "og": "10"}
    assert lo < p < hi
