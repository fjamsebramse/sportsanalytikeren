"""Cykling: WorldTour-kalenderen (Wikipedia) og startfelter med placeringer (Wikidata, CC0).

Kun poster, der er ændret siden sidst, hentes igen. Kaldene kører ét ad gangen, og serverens ventetid respekteres.
"""
import json
import os
import re
import time
from datetime import date, datetime, timedelta

from .. import db
from .base import Source

API = "https://www.wikidata.org/w/api.php"
SPARQL = "https://query.wikidata.org/sparql"
WIKI = "https://en.wikipedia.org/w/api.php"
LEAGUE = "WorldTour"
RENAMED = {"Critérium du Dauphiné": "Tour Auvergne-Rhône-Alpes", "Classic Brugge–De Panne": "Tour of Bruges",
           "Bretagne Classic Ouest-France": "Bretagne Classic"}  # samme løb under nyt navn


def series(page):
    """Løbets navn uden årstal og tilføjelser, så udgaverne kan parres."""
    s = re.sub(r"\s*\(.*?\)", "", page[5:]).replace("Ouest–France", "Ouest-France").replace("Gent-", "Gent–").replace("Paris-", "Paris–").strip()
    return RENAMED.get(s, s)


def calendar(text, year):
    """[(sidetitel, start, slut)] fra sæsonsidens løbstabel."""
    out = []
    for r in re.split(r"\n\|-", re.sub(r"<!--.*?-->|<ref[^>/]*/>|<ref.*?</ref>", "", text, flags=re.S)):
        page = re.search(rf"\[\[({year} [^\]|#]+)", r)
        d = re.search(r"\n\|\s*(\d{1,2})(?:\s+([A-Z][a-z]+))?(?:\s*(?:[–-]|&ndash;)\s*(\d{1,2})\s+([A-Z][a-z]+))?\s*(?:\n|\|\||$)", r)
        if not page or not d or not (d[2] or d[4]):
            continue
        day = lambda n, mon: datetime.strptime(f"{n} {mon} {year}", "%d %B %Y").date()
        try:
            start = day(d[1], d[2] or d[4])
            out.append((page[1].strip(), start, day(d[3], d[4]) if d[3] else start))
        except ValueError:
            continue
    return out


def starters(claims):
    """[(rytter, startnummer, placering)] fra "deltager" (P710)."""
    out = {}
    for s in claims.get("P710", []):
        if s.get("rank") == "deprecated" or "datavalue" not in s["mainsnak"]:
            continue
        q = {k: v[0]["datavalue"]["value"] for k, v in s.get("qualifiers", {}).items() if "datavalue" in v[0]}
        bib = str(q.get("P1618", ""))
        rank = int(float(q["P1352"]["amount"])) if "P1352" in q else None
        out[s["mainsnak"]["datavalue"]["value"]["id"]] = (int(bib) if bib.isdigit() else None, rank if rank and rank > 0 else None)
    return [(k, *v) for k, v in out.items()]


class Wikidata(Source):
    def __init__(self):
        super().__init__("wikidata", "Wikidata", "https://www.wikidata.org", "CC0. Løbskalenderen er fra Wikipedia, CC BY-SA 4.0",
                         "Cykling, WorldTour: startlister og placeringer, tastet ind af frivillige")

    def query(self, client, log, api=API, **params):
        params = params if api == SPARQL else dict(format="json", formatversion=2, **params)
        contact = os.environ.get("SPORT_CONTACT")
        for _ in range(10):
            r = client.get(api, params=params, headers={"Accept": "application/json",
                "User-Agent": "Sportsanalytikeren/5.0 (personal research app" + (f"; {contact}" if contact else "") + ")"})
            if r.status_code == 200 and "error" not in (j := r.json()):
                time.sleep(1)
                return j
            if r.status_code not in (200, 429, 503):
                r.raise_for_status()
            wait = r.headers.get("retry-after", "")
            wait = min(int(wait) if wait.isdigit() else 15, 90) + 1
            log(f"[wikidata] serveren beder om en pause på {wait} s")
            time.sleep(wait)
        raise RuntimeError("Wikidata svarer ikke lige nu; prøver igen senere")

    def update(self, client, log=print, today=None):
        today = today or date.today()
        with db.connect() as con:
            seen = json.loads(con.execute("SELECT etags FROM sources WHERE id=?", (self.id,)).fetchone()[0])
        years = range(today.year - 2, today.year + 2)
        # Afsluttede sæsoners kalender hentes én gang.
        want = [y for y in years if y >= today.year or f"kalender {y}" not in seen]
        got = self.query(client, log, WIKI, action="query", prop="revisions", rvprop="timestamp|content", rvslots="main",
                         titles="|".join(f"{y} UCI World Tour" for y in want))["query"]["pages"]
        for p in got:
            if p.get("revisions"):
                self.save_calendar(int(p["title"][:4]), p["revisions"][0], seen)
        self.find_items(client, log, today)
        with db.connect() as con:
            rows = [dict(r) for r in con.execute("SELECT r.*, m.date, m.home_goals FROM races r JOIN matches m USING(id) WHERE item IS NOT NULL")]
        # Færdige løb tjekkes kun i en måned efter slut. Derefter ligger resultaterne fast.
        check = [r for r in rows if r["date"] <= (today + timedelta(30)).isoformat()
                 and (r["revision"] is None or r["end_date"] >= (today - timedelta(30)).isoformat())]
        todo = []
        for i in range(0, len(check), 50):
            pages = self.query(client, log, action="query", prop="info", titles="|".join(r["item"] for r in check[i:i + 50]))["query"]["pages"]
            new = {p["title"]: p.get("lastrevid") for p in pages}
            todo += [r | dict(new=new[r["item"]]) for r in check[i:i + 50] if new.get(r["item"]) and self.mark(r, new[r["item"]], today) != r["revision"]]
        for i in range(0, len(todo), 20):  # grænsen gælder antal kald, så få og store er bedst
            part = todo[i:i + 20]
            ents = self.query(client, log, action="wbgetentities", ids="|".join(r["item"] for r in part), props="claims")["entities"]
            with db.connect() as con:
                for r in part:
                    self.save_race(con, r, ents[r["item"]].get("claims") or {}, today)
            log(f"[wikidata] {min(i + 20, len(todo))} af {len(todo)} løb hentet")
        self.save_names(client, log)
        return bool(todo)

    def save_calendar(self, year, rev, seen):
        races = calendar(rev["slots"]["main"]["content"], year)
        if len(races) < 20:
            raise ValueError(f"kun {len(races)} løb fundet i kalenderen for {year}")
        with db.connect() as con:
            for page, start, end in races:
                rid = f"cyk-{page}".replace(" ", "_")
                name = re.sub(r"\s*\(.*?\)", "", page[5:])
                con.execute("INSERT INTO matches(id,source,sport,league,season,date,home,away) VALUES(?,?,?,?,?,?,?,'') "
                            "ON CONFLICT(id) DO UPDATE SET date=excluded.date", (rid, self.id, "cykling", LEAGUE, str(year), start.isoformat(), name))
                con.execute("INSERT INTO races(id,page,series,kind,end_date) VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                            "kind=excluded.kind,end_date=excluded.end_date",
                            (rid, page, series(page), "dag" if start == end else "etape", end.isoformat()))
            keep = [f"cyk-{p}".replace(" ", "_") for p, *_ in races]  # aflyste løb forsvinder fra kalenderen
            marks = ",".join("?" * len(keep))
            con.execute(f"DELETE FROM matches WHERE sport='cykling' AND season=? AND home_goals IS NULL AND id NOT IN ({marks})", (str(year), *keep))
            self.remember_etag(con, f"kalender {year}", rev["timestamp"])

    def find_items(self, client, log, today):
        """Find løbets post: først via Wikipedia-siden, ellers ved søgning på det præcise navn (nære løb)."""
        with db.connect() as con:
            miss = [dict(r) for r in con.execute("SELECT r.id, r.page, m.date FROM races r JOIN matches m USING(id) WHERE item IS NULL AND m.date<=?",
                                                 ((today + timedelta(30)).isoformat(),))]
        found = {}
        for i in range(0, len(miss), 50):
            part = miss[i:i + 50]
            pages = self.query(client, log, WIKI, action="query", prop="pageprops", ppprop="wikibase_item", redirects=1,
                               titles="|".join(r["page"] for r in part))["query"]
            back = {x["to"]: x["from"] for x in pages.get("redirects", [])}
            for p in pages["pages"]:
                if q := p.get("pageprops", {}).get("wikibase_item"):
                    found[back.get(p["title"], p["title"])] = q
        for r in miss:
            if r["page"] not in found and r["date"] >= (today - timedelta(30)).isoformat():
                hits = self.query(client, log, action="wbsearchentities", search=r["page"], language="en", limit=10)["search"]
                same = [h["id"] for h in hits if h.get("label") == r["page"]]
                if len(same) == 1:
                    found[r["page"]] = same[0]
        with db.connect() as con:
            con.executemany("UPDATE races SET item=? WHERE id=?", [(found[r["page"]], r["id"]) for r in miss if r["page"] in found])

    @staticmethod
    def mark(r, revision, today):
        """Placeringer kan være foreløbige til og med sidste løbsdag og bruges først dagen efter. Det negative tal
        sikrer, at løbet så hentes igen, også når posten ikke er ændret siden."""
        return revision if r["end_date"] < today.isoformat() else -revision

    def save_race(self, con, r, claims, today):
        field = starters(claims)
        con.execute("DELETE FROM race_riders WHERE race_id=?", (r["id"],))
        over = r["end_date"] < today.isoformat()
        con.executemany("INSERT INTO race_riders VALUES(?,?,?,?)", [(r["id"], k, bib, rank if over else None) for k, bib, rank in field])
        ranks = [x[2] for x in field if x[2]]
        done = over and len({x for x in ranks if x <= 10}) >= 9 and len(ranks) >= 40
        con.execute("UPDATE matches SET home_goals=?, away_goals=? WHERE id=?", (0 if done else None, 0 if done else None, r["id"]))
        con.execute("UPDATE races SET revision=? WHERE id=?", (self.mark(r, r["new"], today), r["id"]))

    def save_names(self, client, log):
        with db.connect() as con:
            miss = [r[0] for r in con.execute("SELECT DISTINCT rider_id FROM race_riders WHERE rider_id NOT IN (SELECT rider_id FROM riders)")]
        for i in range(0, len(miss), 300):
            part = miss[i:i + 300]
            rows = self.query(client, log, SPARQL, query="SELECT ?r ?l WHERE { VALUES ?r { " + " ".join(f"wd:{k}" for k in part) +
                              " } ?r rdfs:label ?l FILTER(LANG(?l) IN ('en','mul','da')) }")["results"]["bindings"]
            names = {}
            for lang in ("da", "mul", "en"):  # engelsk vinder, hvis der er flere
                names |= {x["r"]["value"].rsplit("/", 1)[1]: x["l"]["value"] for x in rows if x["l"].get("xml:lang") == lang}
            with db.connect() as con:
                # Uden navn vises nummeret, og navnet hentes igen næste gang.
                con.executemany("INSERT OR REPLACE INTO riders VALUES(?,?)", names.items())
