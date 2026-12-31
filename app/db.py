"""SQLite-lager. Alle tidspunkter er UTC i ISO-format."""
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(os.environ.get("SPORT_DB", Path(__file__).parent.parent / "data" / "sport3.db"))

STATS = ("attempts", "passing_yards", "passing_tds", "carries", "rushing_yards", "targets", "receptions",
         "receiving_yards", "tds")

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS sources(
  id TEXT PRIMARY KEY, name TEXT, url TEXT, terms TEXT, description TEXT,
  last_checked TEXT, last_updated TEXT, status TEXT, etags TEXT DEFAULT '{{}}');
CREATE TABLE IF NOT EXISTS matches(
  id TEXT PRIMARY KEY, source TEXT NOT NULL, sport TEXT NOT NULL, league TEXT NOT NULL,
  season TEXT NOT NULL, date TEXT NOT NULL, kickoff_utc TEXT, round INTEGER,
  home TEXT NOT NULL, away TEXT NOT NULL, home_goals INTEGER, away_goals INTEGER, extra TEXT NOT NULL DEFAULT '{{}}');
CREATE INDEX IF NOT EXISTS ix_matches ON matches(league, season, date);
CREATE TABLE IF NOT EXISTS player_games(
  match_id TEXT NOT NULL, season TEXT NOT NULL, date TEXT NOT NULL, player_id TEXT NOT NULL, team TEXT NOT NULL,
  opponent TEXT NOT NULL, pos TEXT NOT NULL, snap REAL, {", ".join(f"{s} REAL NOT NULL DEFAULT 0" for s in STATS)},
  PRIMARY KEY(match_id, player_id));
CREATE INDEX IF NOT EXISTS ix_pg ON player_games(player_id);
CREATE TABLE IF NOT EXISTS players(
  player_id TEXT PRIMARY KEY, name TEXT NOT NULL, pos TEXT NOT NULL, team TEXT, status TEXT, week INTEGER);
CREATE TABLE IF NOT EXISTS injuries(
  player_id TEXT, season TEXT, week INTEGER, injury TEXT, status TEXT, practice TEXT,
  PRIMARY KEY(player_id, season, week));
CREATE TABLE IF NOT EXISTS scorers(
  match_id TEXT NOT NULL, team TEXT NOT NULL, name TEXT NOT NULL, goals INTEGER NOT NULL, own INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(match_id, team, name));
CREATE TABLE IF NOT EXISTS races(
  id TEXT PRIMARY KEY, item TEXT, page TEXT NOT NULL, series TEXT NOT NULL, kind TEXT NOT NULL, end_date TEXT NOT NULL, revision INTEGER);
CREATE TABLE IF NOT EXISTS race_riders(
  race_id TEXT NOT NULL, rider_id TEXT NOT NULL, bib INTEGER, rank INTEGER, PRIMARY KEY(race_id, rider_id));
CREATE INDEX IF NOT EXISTS ix_rr ON race_riders(rider_id);
CREATE TABLE IF NOT EXISTS riders(rider_id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS predictions(
  id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, kind TEXT NOT NULL, match_id TEXT NOT NULL, subject TEXT NOT NULL,
  label TEXT NOT NULL, market TEXT NOT NULL, line REAL, selection TEXT NOT NULL, p REAL NOT NULL, lo REAL, hi REAL,
  sample INTEGER, confidence TEXT, odds REAL, fair REAL, detail TEXT,
  actual TEXT, status TEXT NOT NULL DEFAULT 'afventer', settled_at TEXT, stake REAL, book TEXT, units INTEGER);
CREATE UNIQUE INDEX IF NOT EXISTS ux_auto ON predictions(match_id, subject, market) WHERE kind='auto';
CREATE TABLE IF NOT EXISTS props(
  match_id TEXT NOT NULL, subject TEXT NOT NULL, market TEXT NOT NULL, player TEXT NOT NULL, name TEXT NOT NULL, team TEXT NOT NULL,
  p REAL NOT NULL, lo REAL NOT NULL, hi REAL NOT NULL, games INTEGER, hits INTEGER, minutes REAL, recent INTEGER, rate REAL, base REAL, opp REAL, side REAL,
  value INTEGER, done INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(match_id, subject, market));
CREATE TABLE IF NOT EXISTS nba_props(
  match_id TEXT NOT NULL, subject TEXT NOT NULL, market TEXT NOT NULL, line REAL NOT NULL, name TEXT NOT NULL, p REAL NOT NULL, lo REAL NOT NULL, hi REAL NOT NULL,
  books INTEGER NOT NULL, live INTEGER NOT NULL DEFAULT 1, value REAL, done INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(match_id, subject, market, line));
CREATE TABLE IF NOT EXISTS prices(
  match_id TEXT NOT NULL, subject TEXT NOT NULL, market TEXT NOT NULL, line REAL, selection TEXT NOT NULL, book TEXT NOT NULL,
  odds REAL NOT NULL, seen TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS outcomes(
  day TEXT NOT NULL, match_id TEXT NOT NULL, subject TEXT NOT NULL, market TEXT NOT NULL, line REAL, selection TEXT NOT NULL,
  text TEXT NOT NULL, p REAL NOT NULL, lo REAL NOT NULL, hi REAL NOT NULL, confidence TEXT NOT NULL,
  odds REAL, fair REAL);
CREATE TABLE IF NOT EXISTS unit_log(
  match_id TEXT NOT NULL, subject TEXT NOT NULL, market TEXT NOT NULL, line REAL, selection TEXT NOT NULL,
  units INTEGER NOT NULL, p REAL NOT NULL, need REAL NOT NULL, status TEXT NOT NULL DEFAULT 'afventer', method TEXT NOT NULL DEFAULT 'model');
CREATE INDEX IF NOT EXISTS ix_unit_log ON unit_log(match_id);
CREATE TABLE IF NOT EXISTS tips(
  created_at TEXT NOT NULL, match_id TEXT NOT NULL, subject TEXT NOT NULL, market TEXT NOT NULL, line REAL, selection TEXT NOT NULL,
  text TEXT NOT NULL, units INTEGER NOT NULL, p REAL NOT NULL, odds REAL NOT NULL, book TEXT NOT NULL, last_odds REAL NOT NULL,
  status TEXT NOT NULL DEFAULT 'afventer', actual TEXT, method TEXT NOT NULL DEFAULT 'model', PRIMARY KEY(match_id, subject, market, method));
CREATE TABLE IF NOT EXISTS market_lines(
  match_id TEXT NOT NULL, market TEXT NOT NULL, line REAL, selection TEXT NOT NULL, p REAL NOT NULL, lo REAL NOT NULL, hi REAL NOT NULL, books INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS ix_market_lines ON market_lines(match_id);
CREATE TABLE IF NOT EXISTS starts(match_id TEXT PRIMARY KEY, start TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS alarms(match_id TEXT PRIMARY KEY, units INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS alarm_codes(id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS favorites(kind TEXT, key TEXT, label TEXT, PRIMARY KEY(kind, key));
CREATE TABLE IF NOT EXISTS backtests(id TEXT PRIMARY KEY, created_at TEXT, params TEXT, report TEXT);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    try:
        yield con
        con.commit()
    except BaseException:
        con.rollback()
        raise
    finally:
        con.close()


def init():
    with connect() as con:
        if "method" not in {r["name"] for r in con.execute("PRAGMA table_info(tips)")} and con.execute("SELECT 1 FROM sqlite_master WHERE name='tips'").fetchone():
            con.execute("ALTER TABLE tips RENAME TO tips_old")  # den nye metode må gerne have et forslag i samme marked som den gamle
        con.executescript(SCHEMA)
        if con.execute("SELECT 1 FROM sqlite_master WHERE name='tips_old'").fetchone():
            con.execute("INSERT OR IGNORE INTO tips SELECT *, 'model' FROM tips_old")
            con.execute("DROP TABLE tips_old")
        if "method" not in {r["name"] for r in con.execute("PRAGMA table_info(unit_log)")}:
            con.execute("ALTER TABLE unit_log ADD COLUMN method TEXT NOT NULL DEFAULT 'model'")
        if "fair" not in {r["name"] for r in con.execute("PRAGMA table_info(outcomes)")}:
            con.execute("ALTER TABLE outcomes ADD COLUMN odds REAL")
            con.execute("ALTER TABLE outcomes ADD COLUMN fair REAL")
        if con.execute("PRAGMA user_version").fetchone()[0] < 1:  # 1 unit betød før også "ingen værdi", så de rækker kan ikke bruges til kontrol
            con.execute("UPDATE unit_log SET method='gammel' WHERE method='marked' AND units=1")
            con.execute("PRAGMA user_version=1")
        for name, kind in (("stake", "REAL"), ("book", "TEXT"), ("units", "INTEGER")):  # brugerens egne spil
            if name not in {r["name"] for r in con.execute("PRAGMA table_info(predictions)")}:
                con.execute(f"ALTER TABLE predictions ADD COLUMN {name} {kind}")
        for name, kind in (("start", "TEXT"), ("close_p", "REAL"), ("close_at", "TEXT"), ("model_p", "REAL")):  # Pinnacles sidste chance før kampstart og modellens chance, da forslaget opstod
            if name not in {r["name"] for r in con.execute("PRAGMA table_info(tips)")}:
                con.execute(f"ALTER TABLE tips ADD COLUMN {name} {kind}")
        if "last_ok" not in {r["name"] for r in con.execute("PRAGMA table_info(sources)")}:
            con.execute("ALTER TABLE sources ADD COLUMN last_ok TEXT")
            con.execute("UPDATE sources SET last_ok=last_checked WHERE status='ok'")


UPSERT_MATCH = """INSERT INTO matches(id,source,sport,league,season,date,kickoff_utc,round,home,away,home_goals,
away_goals,extra) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET date=excluded.date,
kickoff_utc=excluded.kickoff_utc,round=excluded.round,home_goals=COALESCE(excluded.home_goals,home_goals),
away_goals=COALESCE(excluded.away_goals,away_goals),extra=excluded.extra,source=excluded.source
WHERE excluded.source<>'openfootball' OR (matches.source='openfootball' AND
(matches.home_goals IS NULL OR excluded.home_goals IS NOT NULL))"""  # en forældet kilde overskriver ikke en nyere
# Overskriver også med "intet resultat": bruges, når to sider er uenige.
UPSERT_FULL = """INSERT INTO matches(id,source,sport,league,season,date,kickoff_utc,round,home,away,home_goals,
away_goals,extra) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET date=excluded.date,
kickoff_utc=excluded.kickoff_utc,round=excluded.round,home=excluded.home,away=excluded.away,
home_goals=excluded.home_goals,away_goals=excluded.away_goals,extra=excluded.extra"""


def save_scorers(con, match_id, team, goals, own):
    """goals: {navn: mål}, tomt navn = selvmål. own: holdets egen side, som går forud for modstanderens."""
    if con.execute("SELECT 1 FROM scorers WHERE match_id=? AND team=? AND own>?", (match_id, team, own)).fetchone():
        return
    con.execute("DELETE FROM scorers WHERE match_id=? AND team=?", (match_id, team))
    con.executemany("INSERT INTO scorers VALUES(?,?,?,?,?)", [(match_id, team, n, v, own) for n, v in goals.items()])


def fingerprint(con, league, season):
    return [tuple(r) for r in con.execute("SELECT id,date,kickoff_utc,home_goals,away_goals FROM matches WHERE league=? AND "
                                          "season=? ORDER BY id", (league, season))]
