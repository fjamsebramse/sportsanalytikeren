"""python -m app.tjek <adresse>: afprøv PropLine på den offentliggjorte database. Udgiver intet og viser kun antal."""
import os
import sys

from . import db, publish, service
from .sources import propline


def main():
    if not os.environ.get("PROPLINE_KEY"):
        print("Nøglen PROPLINE_KEY er ikke sat endnu. Intet er afprøvet.")
        return
    publish.restore(sys.argv[1])
    db.init()
    if not propline.SOURCE.run():
        raise SystemExit("Ingen odds hentet. Se fejlen ovenfor")
    with db.connect() as con:
        for r in con.execute("SELECT m.league, p.book, p.market, COUNT(DISTINCT m.id), COUNT(*) FROM prices p JOIN matches m ON m.id=p.match_id GROUP BY 1,2,3"):
            print(*r, sep=" | ")
        print(service.rank(con), "udfald på toplisten,", len(service.prices(con)["items"]), "sammenligninger med bookmakere")


if __name__ == "__main__":
    main()
