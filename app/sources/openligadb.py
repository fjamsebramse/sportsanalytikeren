"""Bundesliga og Premier League: resultater og kamptider. ODbL 1.0, ingen nøgle."""
import json
from datetime import date

from .. import db
from .base import Source
from .names import football_id, mapping
from .openfootball import seasons

BASE = "https://api.openligadb.de/getmatchdata"
LEAGUES = {"bl1": "Bundesliga", "pl": "Premier League"}


def parse(data, season, league, known):
    to = mapping({m[t]["teamName"] for m in data for t in ("team1", "team2")}, known)
    for m in data:
        h, a = to[m["team1"]["teamName"]], to[m["team2"]["teamName"]]
        end = next((r for r in m["matchResults"] if r["resultTypeID"] == 2), None) if m["matchIsFinished"] else None
        kick = m["matchDateTimeUTC"]
        yield (football_id(league, season, h, a), "openligadb", "fodbold", league, season, m["matchDateTime"][:10],
               kick[:16] + "+00:00", m["group"]["groupOrderID"], h, a, end and end["pointsTeam1"], end and end["pointsTeam2"], "{}")


def scorers(data, season, league, known):
    """(kamp-id, hold, {navn: mål}). Stillingen efter hvert mål afgør, hvem der scorede."""
    to = mapping({m[t]["teamName"] for m in data for t in ("team1", "team2")}, known)
    full = {}
    for m in data:
        for g in m["goals"]:
            n = " ".join(reversed((g["goalGetterName"] or "").split(", "))).strip()  # "Poulsen, Yussuf"
            if len(n) > len(full.get(g["goalGetterID"], "")):
                full[g["goalGetterID"]] = n
    for m in (m for m in data if m["matchIsFinished"]):
        pair, now = [to[m[t]["teamName"]] for t in ("team1", "team2")], [0, 0]
        out = [{}, {}]
        for g in sorted(m["goals"], key=lambda g: (g["scoreTeam1"] or 0) + (g["scoreTeam2"] or 0)):
            new = [g["scoreTeam1"] or 0, g["scoreTeam2"] or 0]
            step = [b - a for a, b in zip(now, new)]
            now = new
            name = "" if g["isOwnGoal"] else full.get(g["goalGetterID"], "") if g["goalGetterID"] else ""
            if sorted(step) != [0, 1] or not (name or g["isOwnGoal"]):
                out[max(range(2), key=step.__getitem__)] = None  # hul i listen: holdets målscorere er ukendte
                break
            i = step.index(1)
            out[i][name] = out[i].get(name, 0) + 1
        else:
            for t, o in zip(pair, out):
                yield football_id(league, season, *pair), t, o


class OpenLigaDB(Source):
    version = 3

    def __init__(self):
        super().__init__("openligadb", "OpenLigaDB", "https://www.openligadb.de", "ODbL 1.0, kræver kildeangivelse",
                         "Bundesliga og Premier League: resultater og kamptider. Bundesliga: målscorere")

    def update(self, client, log=print):
        *_, prev2, prev, season = seasons(date.today())
        changed, waiting = False, []
        with db.connect() as con:
            done = json.loads(con.execute("SELECT etags FROM sources WHERE id=?", (self.id,)).fetchone()[0])
        # De to forrige sæsoner hentes én gang og bruges kun til at afprøve målscorermodellen.
        jobs = [(c, l, season) for c, l in LEAGUES.items()] + [("bl1", "Bundesliga", s) for s in (prev, prev2) if s not in done]
        for code, league, s in jobs:
            data = client.get(f"{BASE}/{code}/{s[:4]}").raise_for_status().json()
            if not data:
                continue
            with db.connect() as con:
                known = {r[0] for r in con.execute("SELECT DISTINCT home FROM matches WHERE league=? AND season=?", (league, s))}
                if not known:  # egne holdnavne ville give dobbelte kampe, når programmet kommer
                    waiting.append(f"{league} {s}")
                    continue
                before = db.fingerprint(con, league, s)
                if s == season:
                    con.executemany(db.UPSERT_MATCH, list(parse(data, s, league, known)))
                else:
                    self.remember_etag(con, s, "hentet")
                if code == "bl1":
                    for mid, team, goals in scorers(data, s, league, known):
                        db.save_scorers(con, mid, team, goals, 1)
                changed |= s != season or db.fingerprint(con, league, s) != before
            log(f"[openligadb] {league} {s}: {sum(m['matchIsFinished'] for m in data)} resultater")
        if waiting:
            raise RuntimeError(f"venter på kampprogrammet fra openfootball: {', '.join(waiting)}")
        return changed
