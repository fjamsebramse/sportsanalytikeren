"""Webudgaven: samme beregninger som serveren, men kørt i telefonens browser (Pyodide).

Databasen hentes færdig fra nettet. Brugerens liste og favoritter ligger kun i browseren og lægges ind i databasen her.
"""
import gzip
import json
import os
import sqlite3
from urllib.parse import parse_qsl

from . import db, service
from .stats import Unavailable

FIELDS = ("created_at", "match_id", "subject", "label", "market", "line", "selection", "p", "lo", "hi", "sample", "confidence",
          "odds", "fair", "detail", "actual", "status", "settled_at", "stake", "book", "units")
STATUS = ("afventer", "ramt", "ikke ramt", "annulleret")
SAME = ("created_at", "match_id", "subject", "market", "selection")


def backtests(con):
    return dict(reports=[dict(id=r["id"], created_at=r["created_at"], **json.loads(r["report"]))
                         for r in con.execute("SELECT * FROM backtests ORDER BY rowid")], live=service.track_record(con), units=service.unit_record(con))


def toggle_favorite(con, kind, key, label):
    if kind not in ("hold", "spiller"):
        raise ValueError("Ukendt type")
    if con.execute("DELETE FROM favorites WHERE kind=? AND key=?", (kind, key)).rowcount:
        return {"favorite": False}
    con.execute("INSERT INTO favorites VALUES(?,?,?)", (kind, key, label))
    return {"favorite": True}


def favorites(con):
    return [dict(r) for r in con.execute("SELECT * FROM favorites ORDER BY kind, label")]


def save(con, selection, stake=None, price=None, book=None, units=None, **d):
    """Gem en vurdering. Med indsats er det et spil: odds, beløb og bookmaker er brugerens egne og låses."""
    number = lambda v, low, high: isinstance(v, (int, float)) and not isinstance(v, bool) and low < v <= high
    if stake is not None and not (number(stake, 0, 1e6) and number(price, 1, 1000)):
        raise ValueError("Skriv odds over 1 og et beløb over 0 kr.")
    pid = service.store(con, service.estimate(con, **d), selection, "bruger")
    if stake is not None:
        con.execute("UPDATE predictions SET odds=?, fair=NULL, stake=?, book=?, units=? WHERE id=?",
                    (price, stake, str(book or "")[:60] or None, units if units in (1, 2, 3, 4, 5) else None, pid))
    return {"id": pid}


def result(con, id, status):
    """Ret resultatet af et eget spil. "afventer" giver det tilbage til appen."""
    if status not in STATUS:
        raise ValueError("Ukendt resultat")
    if not con.execute("UPDATE predictions SET status=?, actual=?, settled_at=? WHERE id=? AND kind='bruger' AND stake IS NOT NULL",
                       (status, *((None, None) if status == "afventer" else ("rettet af dig", db.now())), id)).rowcount:
        raise ValueError("Spillet findes ikke")
    if status == "afventer":
        service.settle(con)
    return {"ok": True}


def remove(con, pid):
    con.execute("DELETE FROM predictions WHERE id=? AND kind='bruger'", (pid,))
    return {"ok": True}


GET = {"status": service.status, "match": lambda con, id: service.match_detail(con, id),
       "matches": lambda con, sport=None, league=None, date_from=None, date_to=None:
           service.upcoming(con, sport, league, date_from, date_to)[:150],
       "team": service.team_page, "player": lambda con, id: service.player_page(con, id),
       "search": lambda con, q="": service.search(con, q), "outcomes": service.outcomes, "list": service.my_list, "favorites": favorites, "backtest": backtests, "history": service.history}
POST = {"estimate": lambda con, **b: service.estimate(con, **b), "list": save, "result": result, "favorites": toggle_favorite}


def checked(body):
    """Samme grænser som serverens: endelige tal inden for det mulige."""
    for key, low, high in (("line", -200, 700), ("snap", 0, 1)):
        v = body.get(key)
        if v is not None and not (isinstance(v, (int, float)) and low <= v <= high):
            raise ValueError("Kontrollér de indtastede værdier")
    return body


def handle(path, method="GET", body=None):
    """(ok, json). Fejl får samme tekst som fra serveren."""
    name, _, query = path.partition("?")
    try:
        with db.connect() as con:
            if method == "DELETE":
                out = remove(con, int(name.split("/")[1]))
            elif method == "POST":
                out = POST[name](con, **checked(json.loads(body)))
            else:
                out = GET[name](con, **dict(parse_qsl(query)))
        return True, json.dumps(out)
    except Unavailable as e:
        return True, json.dumps({"unavailable": str(e)})
    except (service.NotFound, ValueError) as e:
        return False, str(e)


# ---------- Brugerens egne data ----------
def export_mine():
    with db.connect() as con:
        rows = [{k: r[k] for k in FIELDS} for r in con.execute("SELECT * FROM predictions WHERE kind='bruger' ORDER BY id")]
        return json.dumps(dict(app="sportsanalytikeren", list=rows, favorites=favorites(con)))


def import_mine(text):
    """Læg listen til uden dubletter. Bruges ved start og når brugeren indlæser en sikkerhedskopi."""
    bad = ValueError("Filen er ikke en kopi fra Sportsanalytikeren")
    try:
        data = json.loads(text)
        rows, favs = data["list"], [(f["kind"], f["key"], f["label"]) for f in data["favorites"]]
        assert data["app"] == "sportsanalytikeren" and all(k in ("hold", "spiller") for k, *_ in favs)
        for r in rows:
            assert r["status"] in STATUS and isinstance(json.loads(r["detail"])["text"], str)
            assert all(isinstance(r[k], (int, float)) for k in ("p", "lo", "hi"))
            assert r.get("stake") is None or (0 < r["stake"] <= 1e6 and 1 < r["odds"] <= 1000 and isinstance(r.get("book") or "", str) and r.get("units") in (None, 1, 2, 3, 4, 5))
    except (ValueError, KeyError, TypeError, AssertionError, AttributeError):
        raise bad from None
    try:
        with db.connect() as con:
            for r in rows:
                if not con.execute(f"SELECT 1 FROM predictions WHERE kind='bruger' AND {' AND '.join(k + ' IS ?' for k in SAME)}",
                                   [r.get(k) for k in SAME]).fetchone():
                    con.execute(f"INSERT INTO predictions(kind,{','.join(FIELDS)}) VALUES('bruger'{',?' * len(FIELDS)})", [r.get(k) for k in FIELDS])
            con.executemany("INSERT OR IGNORE INTO favorites VALUES(?,?,?)", favs)
            service.settle(con)
    except sqlite3.Error:
        raise bad from None


def load(packed, mine=None):
    """Skift til en ny database og læg brugerens egne data ind i den."""
    fresh = str(db.DB_PATH) + ".ny"
    db.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(fresh, "wb") as f:
        f.write(gzip.decompress(packed))
    os.replace(fresh, db.DB_PATH)
    db.init()
    if mine:
        import_mine(mine)
    with db.connect() as con:
        service.settle(con)
