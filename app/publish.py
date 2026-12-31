"""Byg webudgaven: python -m app.cli publish <mappe> [adresse på den nuværende side]

Kører på GitHub efter tidsplan. Den forrige database hentes fra siden selv, så historikken bevares.
"""
import gzip
import hashlib
import io
import json
import os
import shutil
import sqlite3
import tarfile
import tempfile
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from . import alarm, backtest, db, market, nba, service, web
from .sources import SOURCES, propline, spillerdata
from .sources.base import Client

ROOT = Path(__file__).parent
STATIC = ROOT.parent / "static"
VERSION = "314.0.8"  # Pyodide: Python til browseren (MPL-2.0). Filerne kontrolleres mod faste kontrolsummer.
RUNTIME = f"pyodide-{VERSION}"
NUMPY = "numpy-2.4.6-cp314-cp314-pyemscripten_2026_0_wasm32.whl"
FILES = {
    "pyodide.mjs": "1bb8cc14f9405aaa7cd4e00c12edd0a8539de9cc026618d6ee5a9663f367dc70",
    "pyodide.asm.mjs": "22514b8be6980e28a02c8b1d6387ce8dfe666fc4edf8d547cff5dce29ff4d972",
    "pyodide.asm.wasm": "e14d49ceca9b4a0e274ea918f3a898de2d3880b6e5573a6cfe1a2267ecc70329",
    "python_stdlib.zip": "2bd3394a145bfbbe5bbc9d9d6ab9136abbb986c6fef6c142b3a2962227aa5c28",
    "pyodide-lock.json": "5dc2fc119108bc148c7457dc86e7675b5c87e1cafd420b9c34c1eaef7b36c010",
    NUMPY: "a292c1f5d7d8a2208cd5e94fc467604c131cabcd2fc14fed6eefde121e7fabdf"}
CODE = ("__init__", "backtest", "cycling", "db", "market", "nba", "players", "props", "scorers", "service", "stats", "teams", "web")


def restore(address):
    """Hent den offentliggjorte database. Kun "findes ikke" betyder første gang; andre fejl stopper, så historikken ikke tabes."""
    with Client(timeout=60, follow_redirects=True) as c:
        r = c.get(address.rstrip("/") + "/data/sport.db.gz")
    if r.status_code == 404:
        print("[web] ingen tidligere database; alt hentes forfra")
        return
    r.raise_for_status()
    db.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db.DB_PATH.write_bytes(gzip.decompress(r.content))


def counts():
    with db.connect() as con:
        return {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("matches", "player_games", "race_riders", "predictions")}


def players():
    """Kort, assists og facit til NBA-spillere og de ligaer, der kun er med for oddsene. En fejl her må ikke stoppe resten af siden."""
    try:
        with Client(timeout=60) as c:
            spillerdata.collect(c)
        with db.connect() as con:
            spillerdata.assess(con)
    except Exception as e:
        print(f"[spillerdata] fejl: {type(e).__name__}")
    try:
        with Client(timeout=60) as c, db.connect() as con:
            nba.results(con, c, propline.API + propline.SPORTS["NBA"], {"X-API-Key": os.environ["PROPLINE_KEY"]}, propline.team, spillerdata.KEEP // 2)
    except Exception as e:
        print(f"[nba] fejl: {type(e).__name__}")
    try:
        with Client(timeout=60) as c, db.connect() as con:
            market.results(con, c, propline.API, {"X-API-Key": os.environ["PROPLINE_KEY"]}, propline.CORE)
    except Exception as e:
        print(f"[odds-ligaer] fejl: {type(e).__name__}")


def refresh():
    before = counts()
    changed = False
    for sid, source in SOURCES.items():
        with db.connect() as con:
            due = service.update_due(con, sid)
        got = bool(due and source.run())
        changed |= got and sid != "propline"  # nye odds ændrer ikke modellen
    if "propline" in SOURCES:
        players()
    after = counts()
    for t, n in before.items():
        if after[t] < .95 * n:
            raise SystemExit(f"[web] {t} faldt fra {n} til {after[t]}. Den gamle side beholdes")
    with db.connect() as con:
        last = con.execute("SELECT MAX(created_at) FROM backtests WHERE id NOT IN ('spiller:kort', 'spiller:assist')").fetchone()[0]
        if not con.execute("SELECT 1 FROM backtests WHERE id LIKE 'hold:%' AND params LIKE '%\"level\"%'").fetchone():
            changed, last = True, None  # indstillinger fra en ældre udgave af modellen
    if changed and (not last or datetime.now(timezone.utc) - datetime.fromisoformat(last) > timedelta(hours=20)):
        backtest.run()
    with db.connect() as con:
        print(f"{service.settle(con)} vurderinger afgjort, {service.snapshot(con) if changed else 0} gemt for de næste 7 dage, {service.rank(con)} udfald i toplisten, {service.log_units(con)} units gemt")
        if not con.execute("SELECT COUNT(*) FROM backtests").fetchone()[0]:
            raise SystemExit("[web] ingen test af modellen; siden offentliggøres ikke")


def runtime(target):
    """Pyodide og numpy fra de officielle udgivelser."""
    cache = db.DB_PATH.parent / RUNTIME
    ok = lambda name: (cache / name).exists() and hashlib.sha256((cache / name).read_bytes()).hexdigest() == FILES[name]
    if not all(map(ok, FILES)):
        cache.mkdir(parents=True, exist_ok=True)
        with httpx.Client(timeout=120, follow_redirects=True) as c:
            r = c.get(f"https://registry.npmjs.org/pyodide/-/pyodide-{VERSION}.tgz").raise_for_status()
            with tarfile.open(fileobj=io.BytesIO(r.content)) as t:
                for name in FILES:
                    if name != NUMPY:
                        (cache / name).write_bytes(t.extractfile(f"package/{name}").read())
            # Udgivelsen fylder 340 MB, så den læses kun, til numpy er fundet.
            with c.stream("GET", f"https://github.com/pyodide/pyodide/releases/download/{VERSION}/pyodide-{VERSION}.tar.bz2") as r:
                r.raise_for_status()
                with tarfile.open(fileobj=Stream(r.iter_raw()), mode="r|bz2") as t:
                    wheel = next(m for m in t if m.name.endswith(NUMPY))
                    (cache / NUMPY).write_bytes(t.extractfile(wheel).read())
        wrong = [n for n in FILES if not ok(n)]
        if wrong:
            raise SystemExit(f"[web] forkert kontrolsum: {wrong}")
    target.mkdir(parents=True)
    for name in FILES:
        shutil.copy(cache / name, target / name)


class Stream:
    def __init__(self, chunks):
        self.chunks, self.rest = chunks, b""

    def read(self, n):
        while len(self.rest) < n and (more := next(self.chunks, None)) is not None:
            self.rest += more
        out, self.rest = self.rest[:n], self.rest[n:]
        return out


def project():
    """Adresse og seneste kodeændring, når siden bygges på GitHub. Efter 60 dage uden ændringer kan tidsplanen blive stoppet."""
    repo, changed = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("KODE_DATO")
    return dict(url=f"https://github.com/{repo}", changed=changed) if repo and changed else None


def build(out, with_runtime=True):
    out = Path(out)
    if out.exists() and any(out.iterdir()) and not (out / "sw.js").exists():
        raise SystemExit(f"{out} er ikke tom og ligner ikke en tidligere webudgave")
    shutil.rmtree(out, ignore_errors=True)
    shutil.copytree(STATIC, out / "static")
    (out / "data").mkdir()
    if with_runtime:
        runtime(out / RUNTIME)
    page = (STATIC / "index.html").read_text("utf-8")
    page = page.replace('<html lang="da">', f'<html lang="da" data-web="{RUNTIME}" data-numpy="{NUMPY}">')
    page = page.replace("</title>", '</title>\n<meta name="robots" content="noindex">')
    (out / "index.html").write_text(page, "utf-8")
    (out / "sw.js").write_text((STATIC / "sw.js").read_text("utf-8").replace("__RUNTIME__", RUNTIME), "utf-8")
    (out / "static" / "sw.js").unlink()
    (out / ".nojekyll").touch()
    with zipfile.ZipFile(out / "data" / "app.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for name in CODE:
            z.write(ROOT / f"{name}.py", f"app/{name}.py")
    with tempfile.TemporaryDirectory() as tmp:  # kopi uden personlige data og uden tom plads
        slim = Path(tmp) / "sport.db"
        with db.connect() as con:
            con.execute("VACUUM INTO ?", (str(slim),))
        con = sqlite3.connect(slim)
        con.execute("PRAGMA journal_mode=DELETE")
        con.execute("DELETE FROM predictions WHERE kind='bruger'")
        con.execute("DELETE FROM favorites")
        con.execute("DELETE FROM prices")  # må vises, men ikke udgives som datasæt
        con.execute("DELETE FROM starts")
        con.commit()
        con.execute("VACUUM")
        con.close()
        (out / "data" / "sport.db.gz").write_bytes(gzip.compress(slim.read_bytes(), 9, mtime=0))
    # Vises med det samme, mens telefonen gør beregningerne klar.
    first = {p: json.loads(web.handle(p)[1]) for p in ("status", "matches?", "backtest", "outcomes", "history")}
    (out / "data" / "start.json").write_text(json.dumps(dict(built=db.now(), project=project(), alarm=alarm.status(), answers=first)), "utf-8")
    with db.connect() as con:
        (out / "data" / "odds.json").write_text(json.dumps(service.prices(con)), "utf-8")
    print(f"[web] {out}: {sum(f.stat().st_size for f in out.rglob('*') if f.is_file()) / 1e6:.1f} MB")


def run(out, address=None):
    if address and not db.DB_PATH.exists():
        restore(address)
    db.init()
    refresh()
    try:
        with db.connect() as con:
            alarm.prepare(con)
    except Exception as e:  # alarmen må aldrig stoppe siden
        alarm.queue().unlink(missing_ok=True)
        print(f"[alarm] fejl: {type(e).__name__}")
    build(out)
