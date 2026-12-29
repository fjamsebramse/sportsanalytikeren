"""NBA, Superliga, A-League, LaLiga og Serie A fra engelsk Wikipedias officielle API. CC BY-SA 4.0.

Kun sider, der er ændret, hentes igen. Kaldene kører ét ad gangen, og serverens ventetid respekteres.
"""
import json
import os
import re
import time
from datetime import date, datetime, timedelta, timezone

from .. import db
from .base import Source
from .names import football_id, mapping, resolve
from .openfootball import seasons

API = "https://en.wikipedia.org/w/api.php"
NBA = [t.strip() for t in """Atlanta Hawks, Boston Celtics, Brooklyn Nets, Charlotte Hornets, Chicago Bulls, Cleveland Cavaliers,
Dallas Mavericks, Denver Nuggets, Detroit Pistons, Golden State Warriors, Houston Rockets, Indiana Pacers, Los Angeles Clippers,
Los Angeles Lakers, Memphis Grizzlies, Miami Heat, Milwaukee Bucks, Minnesota Timberwolves, New Orleans Pelicans, New York Knicks,
Oklahoma City Thunder, Orlando Magic, Philadelphia 76ers, Phoenix Suns, Portland Trail Blazers, Sacramento Kings, San Antonio Spurs,
Toronto Raptors, Utah Jazz, Washington Wizards""".split(",")]
ALEAGUE = ["Adelaide United FC", "Auckland FC", "Brisbane Roar FC", "Central Coast Mariners FC", "Macarthur FC", "Melbourne City FC",
           "Melbourne Victory FC", "Newcastle Jets FC", "Perth Glory FC", "Sydney FC", "Wellington Phoenix FC",
           "Western Sydney Wanderers FC"]
SUPERLIGA = ["Aarhus Gymnastikforening", "AC Horsens", "Brøndby IF", "F.C. Copenhagen", "FC Midtjylland", "FC Nordsjælland",
             "Lyngby Boldklub", "Odense Boldklub", "Randers FC", "Silkeborg IF", "Sønderjyske Fodbold", "Viborg FF"]
DANISH = {"Copenhagen": "FC København", "Horsens": "AC Horsens", "Midtjylland": "FC Midtjylland", "Nordsjælland": "FC Nordsjælland"}
MATRIX = {"LaLiga": "Template:{} La Liga table", "Serie A": "{} Serie A", "Superliga": "{} Danish Superliga"}
HEADING = {"Premier League": "Premier League", "LaLiga": "La Liga", "Serie A": "Serie A"}
ZONES = {"CEST": 2, "CET": 1, "AEDT": 11, "AEST": 10, "ACDT": 10.5, "ACST": 9.5, "AWST": 8, "NZDT": 13, "NZST": 12}


# ---------- Wikitekst ----------
def clean(s):
    s = re.sub(r"<!--.*?-->|<ref[^>/]*/>|<ref.*?</ref>", "", s, flags=re.S)
    return re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", s).replace("'''", "").strip()


def score(s):
    m = re.match(r"\s*(\d{1,2})\s*[–—-]\s*(\d{1,2})(?!\d)", clean(s))
    return (int(m[1]), int(m[2])) if m else None


def en_date(s):
    m = re.search(r"(\d{1,2}) ([A-Z][a-z]+) (\d{4})", clean(s)) or None
    t = re.search(r"\{\{\s*start date\s*\|(\d{4})\|(\d+)\|(\d+)", s, re.I)
    try:
        if t:
            return date(*map(int, t.groups()))
        return datetime.strptime(" ".join(m.groups()), "%d %B %Y").date() if m else None
    except ValueError:
        return None


def kickoff(day, s):
    m, z = re.search(r"(\d{1,2}):(\d\d)", clean(s)), re.search("|".join(sorted(ZONES, key=len, reverse=True)), s)
    if not m or not z:
        return None
    t = datetime(day.year, day.month, day.day, int(m[1]), int(m[2]), tzinfo=timezone(timedelta(hours=ZONES[z[0]])))
    return t.astimezone(timezone.utc).isoformat(timespec="minutes")


MONTHS = "October|November|December|January|February|March|April"


def nba_team(cell):
    """Modstanderen fra linket, ellers ud fra by- eller holdnavn ("L.A. Lakers", "Portland")."""
    full = [t for t in NBA if t in cell]
    if full:
        return full[0]
    s = clean(cell).lstrip("@ ").replace("vs.", "").strip()
    hit = [t for t in NBA if s and (t.startswith(s) or t.split()[-1] == s.split()[-1])]
    return hit[0] if len(hit) == 1 else None


def nba_games(text, team, season):
    """Grundspilskampe set fra ét hold: {(hjemme, ude, dato): (hjemmepoint, udepoint) eller None}."""
    log = text[max(text.lower().find("game log"), 0):]
    # Sæsonens pokalkampe (NBA Cup) tæller med i grundspillet, men kan stå i deres eget afsnit. Slutspil gør ikke.
    parts = re.split(r"\n==+\s*([^=\n]+?)\s*==+", log)
    log = "".join(b for h, b in zip(parts[1::2], parts[2::2]) if not re.search(r"pre-?season|play-?off|play-?in", h, re.I))
    out, y = {}, int(season[:4])
    for r in re.split(r"\n\|-", log):
        cells = re.findall(r"\n\|\s*([^\n]*)", r)
        n, d = next(((k, m) for k, c in enumerate(cells[:4]) if (m := re.match(rf"({MONTHS})\s+(\d{{1,2}})\b", clean(c)))), (0, None))
        g = re.search(r"\{\{NBA game\|([^}]*)\}\}", r)
        # Udsatte kampe har ingen kampskabelon; 001, 004, 005 og 006 er ikke grundspil.
        if not d or not g or len(cells) < n + 2 or re.search(r"\bfinal\b", " ".join(cells[:n]), re.I) or re.search(r"id=-?00[1456]", g[1]) or not (opp := nba_team(cells[n + 1])):
            continue
        mon = datetime.strptime(d[1], "%B").month
        pts = [re.search(rf"\b{k}=\s*(\d+)", g[1]) for k in ("pf", "pa")]
        res = [int(p[1]) for p in pts] if all(pts) else None
        head = re.sub(r"<!--.*?-->", "", r.split("\n")[0])
        won = True if re.search("Game-won|#cfc", head) else False if re.search("Game-lost|#fcc", head) else None
        if res and won is not None and (res[0] > res[1]) != won:  # point skrevet i omvendt rækkefølge
            res.reverse()
        home = not clean(cells[n + 1]).startswith("@")
        if res and not home:
            res.reverse()
        out[(team, opp) if home else (opp, team), date(y + (mon < 9), mon, int(d[2])).isoformat()] = res
    return {(*k, day): v for (k, day), v in out.items()}


def matrix(text):
    """Resultattabel: ({(hjemme, ude): (mål, mål) eller None}, dato for tabellens opdatering)."""
    block = next((b for b in text.split("{{#invoke:") if re.search(r"\|\s*match_\w+_\w+\s*=", b)), None)
    if not block:
        raise ValueError("Resultattabellen findes ikke på siden")
    names = {k: clean(v) for k, v in re.findall(r"\|\s*name_(\w+?)\s*=\s*(\[\[[^\]]*\]\]|[^|\n]*)", block)}
    res = {(names[h], names[a]): score(v) for h, a, v in re.findall(r"\|\s*match_([A-Z0-9]+)_([A-Z0-9]+)\s*=([^\n]*)", block)
           if h in names and a in names}
    up = re.search(r"\|\s*update\s*=\s*([^\n]*)", block)
    return res, en_date(up[1]) if up else None


def goalscorers(s):
    """Målscorere fra kampskabelonen: {navn: mål}. Tomt navn = selvmål. None, hvis et mål mangler navn."""
    s = re.sub(r"<!--.*?-->|<ref[^>/]*/>|<ref.*?</ref>", "", s, flags=re.S)
    # Linkets mål er spillerens fulde navn: [[Erling Haaland|Haaland]].
    s = re.sub(r"\[\[([^\]|]*)(?:\|[^\]]*)?\]\]", lambda m: re.sub(r"\s*\(.*?\)", "", m[1]), s)
    out = {}
    for line in re.split(r"<br\s*/?>|\n|\*", s, flags=re.I):
        name = ""
        for text, kind, args in re.findall(r"([^{}]*)\{\{\s*([\w ]*?)\s*((?:\|[^{}]*)?)\}\}", line):
            word = re.sub(r"\d+'?|\(.*?\)|[^\w .'’-]", "", text).strip(" .-'")
            name = word or name
            if kind.lower() not in ("goal", "pengoal", "goals", "own goal", "owngoal"):
                continue
            a = args.split("|")[1:]
            minutes = [i for i, x in enumerate(a) if re.match(r"\s*\d", x)]
            for i in minutes or [-1]:
                note = " ".join(x for x in a[i + 1:i + 2] if not re.match(r"\s*\d", x)) if minutes else " ".join(a)
                own = "own" in kind.lower() or re.search(r"\bo\.? ?g\b|own goal", note, re.I)
                if not own and not name:
                    return None
                key = "" if own else name
                out[key] = out.get(key, 0) + 1
    return out


def boxes(text, heading):
    """Kampe i ligaens eget afsnit på en klubside (ikke pokal- eller træningskampe)."""
    h = re.search(rf"\n(==+)\s*(?:Danish )?{heading}\s*==+", text)
    if not h:
        return
    rest = text[h.end():]
    end = re.search(rf"\n={{2,{len(h[1])}}}[^=]", rest)
    for b in re.split(r"\{\{\s*football ?box", rest[:end.start()] if end else rest, flags=re.I)[1:]:
        f = {}
        for k in ("round", "date", "time", "team1", "team2", "score"):
            m = re.search(rf"\|\s*{k}\s*=((?:\[\[[^\]]*\]\]|\{{\{{[^}}]*\}}\}}|[^|\n])*)", b)
            f[k] = m[1] if m else ""
        goals = []
        for k in ("goals1", "goals2"):
            m = re.search(rf"\|\s*{k}\s*=(.*?)(?=\|\s*(?:\w+)\s*=|\n\s*\}}\}}|$)", b, re.S)
            goals.append(goalscorers(m[1]) if m else None)
        d, rnd = en_date(f["date"]), re.match(r"\s*(\d+)", clean(f["round"]))
        if d and rnd:
            yield dict(date=d, kickoff=kickoff(d, f["time"]), round=int(rnd[1]), home=clean(f["team1"]), away=clean(f["team2"]),
                       score=score(f["score"]), goals=goals)


# ---------- Kilden ----------
class Wikipedia(Source):
    version = 3

    def __init__(self):
        super().__init__("wikipedia", "Wikipedia", "https://en.wikipedia.org", "CC BY-SA 4.0, kræver kildeangivelse",
                         "NBA, Superliga, A-League, LaLiga og Serie A: resultater og kampprogram. Målscorere i alle fodboldligaer undtagen Bundesliga. Skrevet af frivillige")

    def query(self, client, titles, prop, log):
        contact = os.environ.get("SPORT_CONTACT")
        for _ in range(6):
            r = client.get(API, headers={"User-Agent": "Sportsanalytikeren/3.0 (personal research app" + (f"; {contact}" if contact else "") + ")"},
                           params=dict(action="query", format="json", formatversion=2, redirects=1, maxlag=5, prop="revisions",
                                       rvprop=prop, rvslots="main", titles="|".join(titles)))
            wait = r.headers.get("retry-after")
            if r.status_code == 200 and "error" not in (j := r.json()):
                q, back = j["query"], {}
                for k in ("normalized", "redirects"):
                    back |= {x["to"]: back.get(x["from"], x["from"]) for x in q.get(k, [])}
                if "continue" in j:
                    raise ValueError("Svaret blev delt op; bed om færre sider ad gangen")
                return {back.get(p["title"], p["title"]): p["revisions"][0] for p in q["pages"] if p.get("revisions")}
            if r.status_code not in (200, 429, 503):
                r.raise_for_status()
            wait = min(int(wait) if (wait or "").isdigit() else 15, 90)
            log(f"[wikipedia] serveren beder om en pause på {wait} s")
            time.sleep(wait)
        raise RuntimeError("Wikipedia svarer ikke lige nu; prøver igen senere")

    def update(self, client, log=print):
        cur, prev, prev2 = seasons(date.today())[:0:-1]
        jobs = {}
        for s in (cur, prev, prev2):
            w = f"{s[:4]}–{s[5:]}"
            jobs |= {f"{w} {t} season": (self.save_nba, t, s) for t in NBA}
            if s != prev2:
                jobs |= {MATRIX["Superliga"].format(w): (self.save_matrix, "Superliga", s)}
                jobs |= {f"{w} {t} season": (self.save_aleague, t, s) for t in ALEAGUE}
            if s == cur:
                jobs |= {MATRIX[l].format(w): (self.save_matrix, l, s) for l in ("LaLiga", "Serie A")}
                jobs |= {f"{w} {t} season": (self.save_superliga_club, t, s) for t in SUPERLIGA}
                jobs |= {f"{w} Premier League": (self.save_clubs, "Premier League", s)}
        changed = self.process(client, jobs, cur, log)
        # Klubsiderne har målscorerne. Ligaens egen side fortæller, hvilke klubber der er med i år.
        with db.connect() as con:
            seen = json.loads(con.execute("SELECT etags FROM sources WHERE id=?", (self.id,)).fetchone()[0])
        clubs = {f"{cur[:4]}–{cur[5:]} {t} season": (self.save_goals, (l, t), cur) for l in HEADING for t in seen.get(f"klubber {l} {cur}", [])}
        return self.process(client, clubs, cur, log) or changed

    def process(self, client, jobs, cur, log):
        with db.connect() as con:
            seen = json.loads(con.execute("SELECT etags FROM sources WHERE id=?", (self.id,)).fetchone()[0])
        # Afsluttede sæsoner hentes kun én gang.
        check = [t for t, (_, _, s) in jobs.items() if s == cur or t not in seen]
        new = {}
        for i in range(0, len(check), 50):
            new |= {t: r["timestamp"] for t, r in self.query(client, check[i:i + 50], "timestamp", log).items()}
        todo = [t for t in jobs if t in new and seen.get(t) != new[t]]
        problems, self_notes = [], []
        object.__setattr__(self, "notes", self_notes)
        for i in range(0, len(todo), 8):
            got = self.query(client, todo[i:i + 8], "timestamp|content", log)
            with db.connect() as con:
                for t in todo[i:i + 8]:
                    save, what, season = jobs[t]
                    try:
                        save(con, got[t]["slots"]["main"]["content"], what, season)
                        self.remember_etag(con, t, got[t]["timestamp"])
                    except (ValueError, KeyError) as e:  # én ødelagt side må ikke stoppe resten
                        problems.append(f"{t}: {e}")
            log(f"[wikipedia] {min(i + 8, len(todo))} af {len(todo)} ændrede sider hentet")
            time.sleep(2)
        if todo:
            with db.connect() as con:
                self.reconcile(con)
        if problems:
            log("[wikipedia] sprunget over: " + "; ".join(problems))
        for n in self_notes:
            log(f"[wikipedia] kontrol: {n}")
        return bool(todo)

    def save_views(self, con, sport, league, season, team, games):
        """games: {kamp-id: (dato, kickoff, runde, hjemme, ude, resultat)} set fra holdets egen side.

        Begge holds sider skal være enige. Ellers vises resultatet ikke, før siderne er rettet.
        """
        old = {r["id"]: r for r in con.execute("SELECT * FROM matches WHERE league=? AND season=? AND ? IN (home, away)",
                                               (league, season, team))}
        for mid in old.keys() - games.keys():  # flyttet eller rettet på siden
            views = json.loads(old[mid]["extra"])["views"]
            views.pop("home" if old[mid]["home"] == team else "away", None)
            self.write(con, dict(old[mid]), views)
        for mid, (day, kick, rnd, h, a, res) in games.items():
            views = json.loads(old[mid]["extra"])["views"] if mid in old else {}
            side = "home" if h == team else "away"
            views[side] = res
            if side == "away" and "home" in views:  # hjemmeholdets side bestemmer tidspunktet
                day, kick = old[mid]["date"], old[mid]["kickoff_utc"] or kick
            self.write(con, dict(id=mid, sport=sport, league=league, season=season, date=day, kickoff_utc=kick, round=rnd,
                                 home=h, away=a), views)

    def write(self, con, m, views):
        if not views:
            con.execute("DELETE FROM matches WHERE id=?", (m["id"],))
            return
        known = {tuple(v) for v in views.values() if v}
        final = known.pop() if len(known) == 1 else (None, None)
        con.execute(db.UPSERT_FULL, (m["id"], self.id, m["sport"], m["league"], m["season"], m["date"], m["kickoff_utc"],
                                     m["round"], m["home"], m["away"], *final, json.dumps(dict(views=views))))

    def reconcile(self, con):
        """Ret slåfejl, hvor de to sider har samme kamp med hver sin dato eller modstander."""
        single = [dict(r) | dict(views=v) for r in con.execute("SELECT * FROM matches WHERE source=? AND extra LIKE '%views%'",
                                                               (self.id,)) if len(v := json.loads(r["extra"])["views"]) == 1]
        days = lambda m: date.fromisoformat(m["date"]).toordinal()
        for h in (m for m in single if m["league"] == "NBA" and "home" in m["views"]):
            twin = [a for a in single if "away" in a["views"] and (a["home"], a["away"]) == (h["home"], h["away"])
                    and abs(days(a) - days(h)) <= 3]
            if twin:
                con.execute("UPDATE OR IGNORE predictions SET match_id=? WHERE match_id=?", (h["id"], twin[0]["id"]))
                self.write(con, twin[0], {})
                self.write(con, h, h["views"] | twin[0]["views"])
        # Begge sider skriver "hjemme" (eller "ude"): den side, der ikke går op i 41 hjemmekampe, tager fejl.
        homes = lambda m, side: con.execute(
            "SELECT COUNT(*) FROM matches WHERE league='NBA' AND season=? AND home=? AND extra LIKE '%\"home\":%'",
            (m["season"], m[side])).fetchone()[0]
        nba = [m for m in single if m["league"] == "NBA"]
        for x in nba:
            for y in nba:
                if x["id"] < y["id"] and x["date"] == y["date"] and (x["home"], x["away"]) == (y["away"], y["home"]) \
                        and x["views"].keys() == y["views"].keys():
                    side = next(iter(x["views"]))
                    # "hjemme" fra begge: et hold med 42 tager fejl. "ude" fra begge: holdet med 40 er den rigtige hjemmeside.
                    x_right = homes(x, "home") <= homes(y, "home") if side == "home" else homes(x, "home") <= homes(x, "away")
                    keep, drop = (x, y) if x_right else (y, x)
                    other = next(iter(drop["views"].values()))
                    con.execute("UPDATE OR IGNORE predictions SET match_id=? WHERE match_id=?", (keep["id"], drop["id"]))
                    self.write(con, drop, {})
                    self.write(con, keep, keep["views"] | {"away" if side == "home" else "home": other and other[::-1]})
        for m in (m for m in single if m["league"] == "A-League"):
            both = con.execute("SELECT COUNT(*) FROM matches WHERE league=? AND season=? AND round=? AND id<>? AND "
                               "(home IN (?,?) OR away IN (?,?)) AND extra LIKE '%\"home\"%' AND extra LIKE '%\"away\"%'",
                               (m["league"], m["season"], m["round"], m["id"], *(m["home"], m["away"]) * 2)).fetchone()[0]
            if both:
                self.write(con, m, {})

    def save_nba(self, con, text, team, season):
        games = nba_games(text, team, season)
        self.check_record(text, team, season, games)
        if len(games) < 60:
            raise ValueError(f"kun {len(games)} kampe fundet på siden")
        self.save_views(con, "nba", "NBA", season, team, {
            f"nba-{season}-{day}-{h}-{a}".replace(" ", "_"): (day, None, None, h, a, res) for (h, a, day), res in games.items()})

    def check_record(self, text, team, season, games):
        """Holdets egen stilling på siden afslører, hvis vi overser kampe."""
        m = re.search(r"NBA game log start(?![^}]*preseason)[^}]*record=\s*Total:\s*(\d+)\D+(\d+)", text)
        n = sum(v is not None for v in games.values())
        if m and abs(int(m[1]) + int(m[2]) - n) > 2:
            self.notes.append(f"{season} {team}: læste {n} resultater, men stillingen er {m[1]}-{m[2]}")

    def save_clubs(self, con, text, league, season):
        block = next((b for b in text.split("{{#invoke:") if re.search(r"\|\s*match_\w+_\w+\s*=", b)), "")
        titles = re.findall(r"\|\s*name_\w+?\s*=\s*\[\[([^\]|]*)", block)
        if len(titles) < 10:
            raise ValueError("ligaens klubber findes ikke på siden")
        self.remember_etag(con, f"klubber {league} {season}", titles)

    def save_box_goals(self, con, mid, pair, page_team, box):
        for team, goals, n in zip(pair, box["goals"], box["score"] or (None, None)):
            if n is not None and goals is not None and sum(goals.values()) == n:
                db.save_scorers(con, mid, team, goals, int(team == page_team))

    def save_goals(self, con, text, what, season):
        """Målscorere for begge hold i klubbens ligakampe. Selve resultatet kommer fra ligaens kilde."""
        league, title = what
        known = [r[0] for r in con.execute("SELECT DISTINCT home FROM matches WHERE league=? AND season=?", (league, season))]
        if not known:
            raise ValueError("venter på kampprogrammet")
        me = resolve(title, known)
        for b in boxes(text, HEADING[league]):
            pair = [resolve(b["home"], known), resolve(b["away"], known)]
            if None not in pair and me in pair:
                self.save_box_goals(con, football_id(league, season, *pair), pair, me, b)

    def save_aleague(self, con, text, team, season):
        short, games, goals = lambda n: re.sub(r" FC$", "", n), {}, []
        for b in boxes(text, "A-League Men"):
            h, a = resolve(b["home"], ALEAGUE), resolve(b["away"], ALEAGUE)
            if h and a and team in (h, a):
                h, a = short(h), short(a)
                mid = f"wp-{season}-{b['round']}-{h}-{a}".replace(" ", "_")
                goals.append((mid, (h, a), b))
                games[mid] = (
                    b["date"].isoformat(), b["kickoff"], b["round"], h, a, b["score"])
        if len(games) < 15:
            raise ValueError(f"kun {len(games)} ligakampe fundet på siden")
        self.save_views(con, "fodbold", "A-League", season, short(team), games)
        for mid, pair, b in goals:
            self.save_box_goals(con, mid, pair, short(team), b)

    def save_superliga_club(self, con, text, team, season):
        """Tabellen har resultatet; klubsiden giver dato og tidspunkt."""
        league = "Superliga"
        known, n = [r[0] for r in con.execute("SELECT DISTINCT home FROM matches WHERE league=? AND season=?", (league, season))], 0
        for b in boxes(text, league):
            h, a = resolve(b["home"], known), resolve(b["away"], known)
            if not h or not a or h == a or b["round"] > 22:
                continue
            mid = football_id(league, season, h, a)
            con.execute("INSERT OR IGNORE INTO matches(id,source,sport,league,season,date,home,away) VALUES(?,?,?,?,?,?,?,?)",
                        (mid, self.id, "fodbold", league, season, b["date"].isoformat(), h, a))
            con.execute("UPDATE matches SET date=?, kickoff_utc=?, round=?, home_goals=COALESCE(home_goals,?), "
                        "away_goals=COALESCE(away_goals,?), extra='{}' WHERE id=?",
                        (b["date"].isoformat(), b["kickoff"], b["round"], *(b["score"] or (None, None)), mid))
            self.save_box_goals(con, mid, (h, a), resolve(team, known), b)
            n += 1
        if not n:
            raise ValueError("ingen ligakampe fundet på siden")

    def save_matrix(self, con, text, league, season):
        res, updated = matrix(text)
        if league in HEADING:
            self.save_clubs(con, text, league, season)
        if league == "Superliga":
            dansk = lambda n: DANISH.get(n, n)
            res = {(dansk(h), dansk(a)): r for (h, a), r in res.items()}
        names = {n for k in res for n in k}
        if league == "Superliga":
            for (h, a), r in res.items():
                mid = football_id(league, season, h, a)
                old = con.execute("SELECT date, extra FROM matches WHERE id=?", (mid,)).fetchone()
                if old and "undated" not in old["extra"]:
                    if r:
                        con.execute("UPDATE matches SET home_goals=?, away_goals=? WHERE id=?", (*r, mid))
                    continue
                # Datoen er ukendt: "senest" tabellens opdatering, eller sæsonslut for kampe, der ikke er spillet.
                day = updated.isoformat() if r and updated else f"{int(season[:4]) + 1}-06-30"
                con.execute(db.UPSERT_FULL, (mid, self.id, "fodbold", league, season, day, None, None, h, a, *(r or (None, None)),
                                             json.dumps(dict(undated=True))))
            return
        known = {r[0] for r in con.execute("SELECT DISTINCT home FROM matches WHERE league=? AND season=?", (league, season))}
        to = mapping(names, known)
        for (h, a), r in res.items():
            if r:  # programmet (openfootball) har datoen, tabellen har resultatet
                mid = football_id(league, season, to[h], to[a])
                con.execute("UPDATE matches SET home_goals=?, away_goals=? WHERE id=?", (*r, mid))
                if updated:  # spillet før den planlagte dato
                    con.execute("UPDATE matches SET date=?, extra=? WHERE id=? AND date>?",
                                (updated.isoformat(), json.dumps(dict(undated=True)), mid, updated.isoformat()))
