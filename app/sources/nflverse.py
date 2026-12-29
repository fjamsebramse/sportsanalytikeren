"""NFL: kampe, spillerstatistik, snaps, trupper og skadesrapporter. CC-BY-4.0, ingen nøgle."""
import csv
import io
import json
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from .. import db
from .base import Source

BASE = "https://github.com/nflverse/nflverse-data/releases/download"
POS = {"QB": "QB", "RB": "RB", "FB": "RB", "HB": "RB", "WR": "WR", "TE": "TE"}
GAME_FIELDS = ("home_rest", "away_rest", "home_moneyline", "away_moneyline", "spread_line", "total_line",
               "home_spread_odds", "away_spread_odds", "over_odds", "under_odds", "roof", "stadium", "referee",
               "home_qb_name", "away_qb_name", "game_type")


def number(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def current_season(today: date) -> int:
    return today.year if today.month >= 8 else today.year - 1


def rows(text):
    return csv.DictReader(io.StringIO(text))


def game_row(g):
    kick = None
    if g["gametime"]:
        local = datetime.fromisoformat(f"{g['gameday']}T{g['gametime']}").replace(tzinfo=ZoneInfo("America/New_York"))
        kick = local.astimezone(timezone.utc).isoformat(timespec="minutes")
    extra = {k: number(g[k]) if number(g[k]) is not None else (g[k] or None) for k in GAME_FIELDS}
    hs, as_ = number(g["home_score"]), number(g["away_score"])
    return (g["game_id"], "nflverse", "nfl", "NFL", g["season"], g["gameday"], kick, int(g["week"]), g["home_team"],
            g["away_team"], None if hs is None else int(hs), None if as_ is None else int(as_), json.dumps(extra))


def merge_player_games(stats, snaps, pfr_to_id, game_dates):
    """Én række pr. spiller pr. kamp. Snaps sikrer, at kampe med 0 targets tæller som 0."""
    out = {}
    for s in snaps:
        pos, pid = POS.get(s["position"]), pfr_to_id.get(s["pfr_player_id"])
        if pos and pid and (number(s["offense_snaps"]) or 0) > 0 and s["game_id"] in game_dates:
            out[s["game_id"], pid] = dict(team=s["team"], opponent=s["opponent"], pos=pos,
                                          snap=number(s["offense_pct"]), season=s["season"])
    for s in stats:
        pos, key = POS.get(s["position"]), (s["game_id"], s["player_id"])
        if not pos or s["game_id"] not in game_dates:
            continue
        v = {k: number(s[k]) or 0 for k in db.STATS if k != "tds"}
        if key not in out and not (v["attempts"] or v["carries"] or v["targets"]):
            continue
        r = out.setdefault(key, dict(team=s["team"], opponent=s["opponent_team"], pos=pos, snap=None,
                                     season=s["season"]))
        r.update(v, tds=(number(s["rushing_tds"]) or 0) + (number(s["receiving_tds"]) or 0))
    return [(gid, r["season"], game_dates[gid], pid, r["team"], r["opponent"], r["pos"], r["snap"],
             *(r.get(k, 0) for k in db.STATS)) for (gid, pid), r in out.items()]


class Nflverse(Source):
    def __init__(self):
        super().__init__("nflverse", "nflverse", "https://github.com/nflverse/nflverse-data",
                         "CC-BY-4.0, kræver kildeangivelse",
                         "NFL: kampe, spillerstatistik, snaps, trupper, skadesrapporter og markedslinjer")

    def update(self, client, log=print):
        cur = current_season(date.today())
        years, changed = range(cur - 2, cur + 1), False
        text, etag = self.fetch_if_changed(client, url := f"{BASE}/schedules/games.csv", False)
        if text:
            games = [game_row(g) for g in rows(text) if int(g["season"]) in years]
            with db.connect() as con:
                con.executemany(db.UPSERT_MATCH, games)
                self.remember_etag(con, url, etag)
            changed = True
        with db.connect() as con:
            dates = dict(con.execute("SELECT id, date FROM matches WHERE sport='nfl'").fetchall())
        ids = None
        for y in years:
            urls = (f"{BASE}/stats_player/stats_player_week_{y}.csv", f"{BASE}/snap_counts/snap_counts_{y}.csv")
            got = [self.fetch_if_changed(client, u, False) for u in urls]
            if not any(t for t, _ in got):
                continue
            # Begge filer skal bruges, også hvis kun den ene er ændret.
            texts = [t or client.get(u).raise_for_status().text for (t, _), u in zip(got, urls)]
            if ids is None:
                people = client.get(f"{BASE}/players/players.csv").raise_for_status().text
                ids = {r["pfr_id"]: r["gsis_id"] for r in rows(people) if r["pfr_id"] and r["gsis_id"]}
            stats = list(rows(texts[0]))
            snaps = list(rows(texts[1]))
            merged = merge_player_games(stats, snaps, ids, dates)
            names = {ids[s["pfr_player_id"]]: (s["player"], POS[s["position"]]) for s in snaps
                     if s["position"] in POS and s["pfr_player_id"] in ids}
            names |= {s["player_id"]: (s["player_display_name"], POS[s["position"]]) for s in stats
                      if s["position"] in POS}
            with db.connect() as con:
                con.execute("DELETE FROM player_games WHERE season=?", (str(y),))
                con.executemany(f"INSERT INTO player_games VALUES({','.join('?' * (8 + len(db.STATS)))})", merged)
                con.executemany("INSERT INTO players(player_id,name,pos) VALUES(?,?,?) ON CONFLICT(player_id) DO "
                                "UPDATE SET name=excluded.name,pos=excluded.pos",
                                [(k, *v) for k, v in names.items()])
                for u, (_, tag) in zip(urls, got):
                    self.remember_etag(con, u, tag)
            log(f"[nflverse] {y}: {len(merged)} spillerkampe")
            changed = True
        for u, save in ((f"{BASE}/weekly_rosters/roster_weekly_{cur}.csv", self._rosters),
                        (f"{BASE}/injuries/injuries_{cur}.csv", self._injuries)):
            text, etag = self.fetch_if_changed(client, u, False)
            if text:
                with db.connect() as con:
                    save(con, list(rows(text)))
                    self.remember_etag(con, u, etag)
                changed = True
        return changed

    @staticmethod
    def _rosters(con, rs):
        latest = {}
        for r in rs:
            if r["gsis_id"] and r["position"] in POS:
                w = int(r["week"])
                if w >= latest.get(r["gsis_id"], (0,))[0]:
                    latest[r["gsis_id"]] = (w, r["team"], r["status"])
        con.execute("UPDATE players SET team=NULL, status=NULL, week=NULL")
        con.executemany("UPDATE players SET week=?, team=?, status=? WHERE player_id=?",
                        [(*v, k) for k, v in latest.items()])

    @staticmethod
    def _injuries(con, rs):
        con.executemany("INSERT OR REPLACE INTO injuries VALUES(?,?,?,?,?,?)",
                        [(r["gsis_id"], r["season"], int(r["week"]),
                          r["report_primary_injury"] or r["practice_primary_injury"], r["report_status"],
                          r["practice_status"]) for r in rs if r["gsis_id"] and r["position"] in POS])
