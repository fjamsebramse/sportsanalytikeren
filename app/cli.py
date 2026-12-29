"""python -m app.cli setup | update | backtest | serve [port] | publish <mappe> [adresse]"""
import sys

from . import backtest, db, service
from .sources import SOURCES


def main():
    cmd, args = (sys.argv[1] if len(sys.argv) > 1 else ""), sys.argv[2:]
    if cmd not in ("setup", "update", "backtest", "serve", "publish"):
        raise SystemExit(__doc__)
    if cmd == "publish":
        if not args:
            raise SystemExit(__doc__)
        from . import publish
        publish.run(*args[:2])
        return
    db.init()
    if cmd == "serve":
        import uvicorn
        uvicorn.run("app.main:app", host="127.0.0.1", port=int(args[0]) if args else 8000)
        return
    if cmd in ("setup", "update"):
        for s in SOURCES.values():
            s.run()
    if cmd in ("setup", "backtest"):
        backtest.run()
    with db.connect() as con:
        print(f"{service.settle(con)} vurderinger afgjort, {service.snapshot(con)} gemt for de næste 7 dage, {service.rank(con)} udfald i toplisten")


if __name__ == "__main__":
    main()
