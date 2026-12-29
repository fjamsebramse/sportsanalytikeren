"""Kampprogram og resultater for fire fodboldligaer. Public domain, ingen nøgle."""
import re
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from .. import db
from .base import Source
from .names import football_id, resolve

BASE = "https://raw.githubusercontent.com/openfootball/football.json/master"
LEAGUES = {"en.1": ("Premier League", "Europe/London"), "es.1": ("LaLiga", "Europe/Madrid"),
           "it.1": ("Serie A", "Europe/Rome"), "de.1": ("Bundesliga", "Europe/Berlin")}


def team(name: str) -> str:
    return re.sub(r" A?FC$", "", name)


def seasons(today: date, back=3):
    y = today.year if today.month >= 7 else today.year - 1
    return [f"{s}-{(s + 1) % 100:02d}" for s in range(y - back, y + 1)]


def parse(data: dict, season: str, league: str, tz: str):
    for m in data["matches"]:
        kick = None
        if m.get("time"):
            local = datetime.fromisoformat(f"{m['date']}T{m['time']}").replace(tzinfo=ZoneInfo(tz))
            kick = local.astimezone(timezone.utc).isoformat(timespec="minutes")
        score = m.get("score")  # Enten {"ht": [..], "ft": [..]} eller blot [hjemme, ude].
        ft = (score.get("ft") if isinstance(score, dict) else score) or [None, None]
        rnd = re.search(r"\d+", m.get("round", ""))
        home, away = team(m["team1"]), team(m["team2"])
        # Id uden dato: en flyttet kamp opdateres i stedet for at blive dubleret.
        yield (football_id(league, season, home, away), "openfootball", "fodbold", league, season,
               m["date"], kick, int(rnd[0]) if rnd else None, home, away, ft[0], ft[1], "{}")


def merge_strays(con, league, season, teams):
    """Kampe under andre holdnavne end programmets er dubletter. De samles med den rigtige kamp, og vurderinger følger med."""
    rows = con.execute("SELECT id, home, away FROM matches WHERE league=? AND season=?", (league, season)).fetchall()
    for mid, *pair in rows:
        new = [resolve(n, teams) for n in pair]
        if new == pair or None in new or new[0] == new[1]:
            continue
        nid = football_id(league, season, *new)
        for a, b in zip(pair, new):
            con.execute("UPDATE OR IGNORE scorers SET match_id=?, team=? WHERE match_id=? AND team=?", (nid, b, mid, a))
            con.execute("UPDATE OR IGNORE predictions SET match_id=?, subject=REPLACE(subject,?,?) WHERE match_id=? AND subject LIKE ?",
                        (nid, f"|{a}|", f"|{b}|", mid, f"%|{a}|%"))
        con.execute("UPDATE OR IGNORE predictions SET match_id=? WHERE match_id=?", (nid, mid))
        con.execute("DELETE FROM scorers WHERE match_id=?", (mid,))
        con.execute("DELETE FROM predictions WHERE match_id=? AND kind='auto'", (mid,))
        con.execute("DELETE FROM matches WHERE id=?", (mid,))
    con.execute("DELETE FROM scorers WHERE match_id LIKE ? AND match_id NOT IN (SELECT id FROM matches)",
                (football_id(league, season, "", "")[:-1] + "%",))


class OpenFootball(Source):
    version = 2

    def __init__(self):
        super().__init__("openfootball", "openfootball", "https://github.com/openfootball/football.json",
                         "Public domain", "Fodbold: kampprogram, resultater og tidligere sæsoner")

    def update(self, client, log=print):
        changed = False
        for season in seasons(date.today()):
            for code, (league, tz) in LEAGUES.items():
                url = f"{BASE}/{season}/{code}.json"
                data, etag = self.fetch_if_changed(client, url)
                if data is None:
                    continue
                rows = list(parse(data, season, league, tz))
                with db.connect() as con:
                    con.executemany(db.UPSERT_MATCH, rows)
                    merge_strays(con, league, season, {n for r in rows for n in r[8:10]})
                    self.remember_etag(con, url, etag)
                changed = True
            if changed:
                log(f"[openfootball] {season} hentet")
        return changed
