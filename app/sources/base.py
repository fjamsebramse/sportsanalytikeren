"""Fælles kontrakt for datakilder. En ny kilde = ét nyt modul + én linje i __init__."""
import json
import time
from dataclasses import dataclass

import httpx

from .. import db


class Client(httpx.Client):
    """Prøver igen, hvis forbindelsen ryger. Svar fra serveren, også afvisninger, sendes videre uden nyt forsøg."""

    def get(self, *args, **kwargs):
        for pause in (2, 6, 15):
            try:
                return super().get(*args, **kwargs)
            except httpx.TransportError:
                time.sleep(pause)
        return super().get(*args, **kwargs)


@dataclass(frozen=True)
class Source:
    id: str
    name: str
    url: str
    terms: str
    description: str
    version = 1  # hæves, når modulet gemmer noget nyt; så hentes alt én gang til

    def update(self, client: httpx.Client, log=print) -> bool:
        """Hent nyt og skriv til databasen. Returnér True, hvis noget blev ændret."""
        raise NotImplementedError

    def run(self, log=print) -> bool:
        with db.connect() as con:
            con.execute(
                "INSERT INTO sources(id,name,url,terms,description) VALUES(?,?,?,?,?) ON CONFLICT(id) DO "
                "UPDATE SET name=excluded.name,url=excluded.url,terms=excluded.terms,description=excluded.description",
                (self.id, self.name, self.url, self.terms, self.description))
            etags = json.loads(con.execute("SELECT etags FROM sources WHERE id=?", (self.id,)).fetchone()[0])
            if etags.get("version") != self.version:
                con.execute("UPDATE sources SET etags=? WHERE id=?", (json.dumps(dict(version=self.version)), self.id))
        try:
            # Uden egen transport, så systemets proxyindstillinger bliver brugt.
            with Client(timeout=60, follow_redirects=True) as client:
                changed = self.update(client, log)
            status = "ok"
        except Exception as exc:
            changed, status = False, f"fejl: {type(exc).__name__}: {exc}"[:300]
            log(f"[{self.id}] {status}")
        with db.connect() as con:
            con.execute("UPDATE sources SET last_checked=?, status=? WHERE id=?", (db.now(), status, self.id))
            if status == "ok":
                con.execute("UPDATE sources SET last_ok=last_checked WHERE id=?", (self.id,))
            if changed:
                con.execute("UPDATE sources SET last_updated=? WHERE id=?", (db.now(), self.id))
        return changed

    # Betinget hentning: serveren sender kun data, hvis filen er ændret.
    def fetch_if_changed(self, client, url, as_json=True):
        with db.connect() as con:
            etags = json.loads(con.execute("SELECT etags FROM sources WHERE id=?", (self.id,)).fetchone()[0])
        r = client.get(url, headers={"If-None-Match": etags[url]} if url in etags else {})
        if r.status_code == 304:
            return None, None
        r.raise_for_status()
        return (r.json() if as_json else r.text), r.headers.get("etag")

    def remember_etag(self, con, url, etag):
        if etag:
            etags = json.loads(con.execute("SELECT etags FROM sources WHERE id=?", (self.id,)).fetchone()[0])
            con.execute("UPDATE sources SET etags=? WHERE id=?", (json.dumps({**etags, url: etag}), self.id))
