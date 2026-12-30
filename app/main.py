import asyncio
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import db, service, web
from .sources import SOURCES
from .stats import Unavailable

STATIC = Path(__file__).parent.parent / "static"
_lock = threading.Lock()

turn = threading.Lock()  # én beregning ad gangen: tråde, der læser databasen samtidig, bremser hinanden mange gange


def update_sources():
    with _lock:
        changed = False
        for sid, source in SOURCES.items():
            with db.connect() as con:
                due = service.update_due(con, sid)
            changed |= bool(due and source.run())
        with db.connect() as con:
            service.settle(con)
        if changed:
            with db.connect() as con:
                print(f"[vurderinger] {service.snapshot(con)} gemt automatisk, {service.rank(con)} udfald i toplisten, {service.log_units(con)} units gemt")


async def scheduler():
    while True:
        try:
            await asyncio.to_thread(update_sources)
        except Exception as exc:
            print(f"[planlagt opdatering] {type(exc).__name__}: {exc}")
        await asyncio.sleep(600)


@asynccontextmanager
async def lifespan(_):
    db.init()
    task = None if os.environ.get("SPORT_NO_UPDATE") else asyncio.create_task(scheduler())
    yield
    if task:
        task.cancel()


app = FastAPI(title="Sportsanalytikeren", lifespan=lifespan)


@app.exception_handler(Unavailable)
def unavailable(_: Request, exc):
    return JSONResponse({"unavailable": str(exc)}, 200)


@app.exception_handler(service.NotFound)
def not_found(_: Request, exc):
    return JSONResponse({"detail": str(exc)}, 404)


@app.exception_handler(ValueError)
def bad_value(_: Request, exc):
    return JSONResponse({"detail": str(exc)}, 422)


class EstimateIn(BaseModel):
    match_id: str
    subject: str
    market: str
    line: float | None = Field(None, ge=-200, le=700)
    odds: list[float | None] | None = Field(None, max_length=3)
    snap: float | None = Field(None, gt=0, le=1)


class SaveIn(EstimateIn):
    selection: str
    stake: float | None = None
    price: float | None = None
    book: str | None = Field(None, max_length=60)
    units: int | None = None


class ResultIn(BaseModel):
    id: int
    status: str


class Favorite(BaseModel):
    kind: str = Field(pattern="^(hold|spiller)$")
    key: str
    label: str


@app.get("/api/status")
def api_status():
    with turn, db.connect() as con:
        return service.status(con)


@app.get("/api/matches")
def api_matches(sport: str | None = None, league: str | None = None, date_from: str | None = None,
                date_to: str | None = None):
    with turn, db.connect() as con:
        return service.upcoming(con, sport, league, date_from, date_to)[:300]


@app.get("/api/outcomes")
def api_outcomes():
    with turn, db.connect() as con:
        if not con.execute("SELECT 1 FROM outcomes WHERE day=?", (service.today(),)).fetchone():
            service.rank(con)
        return service.outcomes(con)


@app.get("/api/prices")
def api_prices():
    with turn, db.connect() as con:
        return service.prices(con)


@app.get("/api/match")
def api_match(id: str):
    with turn, db.connect() as con:
        return service.match_detail(con, id)


@app.get("/api/team")
def api_team(name: str, league: str):
    with turn, db.connect() as con:
        return service.team_page(con, name, league)


@app.get("/api/player")
def api_player(id: str):
    with turn, db.connect() as con:
        return service.player_page(con, id)


@app.get("/api/search")
def api_search(q: str):
    with turn, db.connect() as con:
        return service.search(con, q)


@app.post("/api/estimate")
def api_estimate(b: EstimateIn):
    with turn, db.connect() as con:
        return service.estimate(con, **b.model_dump())


@app.get("/api/list")
def api_list():
    with turn, db.connect() as con:
        return service.my_list(con)


@app.post("/api/list")
def api_save(b: SaveIn):
    with turn, db.connect() as con:  # Beregnes igen på serveren, så gemte tal altid er modellens egne.
        return web.save(con, **b.model_dump())


@app.post("/api/result")
def api_result(r: ResultIn):
    with turn, db.connect() as con:
        return web.result(con, r.id, r.status)


@app.delete("/api/list/{pid}")
def api_delete(pid: int):
    with turn, db.connect() as con:
        return web.remove(con, pid)


@app.get("/api/favorites")
def api_favorites():
    with turn, db.connect() as con:
        return web.favorites(con)


@app.post("/api/favorites")
def api_toggle_favorite(f: Favorite):
    with turn, db.connect() as con:
        return web.toggle_favorite(con, f.kind, f.key, f.label)


@app.get("/api/history")
def api_history():
    with turn, db.connect() as con:
        return service.history(con)


@app.get("/api/backtest")
def api_backtest():
    with turn, db.connect() as con:
        return web.backtests(con)


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
