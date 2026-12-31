"""Alarm på telefonen, når der er et forslag med units (Web Push, RFC 8030, 8291 og 8292).

Telefonen laver selv nøgle og abonnement og samler dem i en kode, som ejeren gemmer som GitHub-hemmeligheden ALARM.
Koden må aldrig stå i siden, databasen eller loggen. Kun et kort fingeraftryk udgives, så appen kan vise, om koden er modtaget.

prepare() vælger beskederne under opdateringen. `python -m app.alarm` sender dem bagefter, så siden er klar, når man trykker på beskeden.
"""
import base64
import hashlib
import json
import math
import os
import struct
import sys
import time
from datetime import datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx

from . import db, service

HOSTS = ("web.push.apple.com", "fcm.googleapis.com", "push.services.mozilla.com", "notify.windows.com")  # telefonernes egne beskedtjenester
LIFE = 2 * 3600  # sekunder; er telefonen slukket længere, er oddset for gammelt
DAYS = ("mandag", "tirsdag", "onsdag", "torsdag", "fredag", "lørdag", "søndag")
b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
raw = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def queue():
    return db.DB_PATH.parent / "alarm.json"


def code():
    return "".join(os.environ.get("ALARM", "").split())


def ident():
    """Fingeraftryk af koden. Den indeholder en tilfældig nøgle på 256 bit og kan ikke regnes tilbage."""
    return hashlib.sha256(code().encode()).hexdigest()[:16] if code() else None


def read(text):
    """Koden fra telefonen. Fejl nævner aldrig indholdet."""
    try:
        c = json.loads(raw(text))
        host = urlsplit(c["endpoint"])
        ok = host.scheme == "https" and any(host.hostname == h or host.hostname.endswith("." + h) for h in HOSTS)
        if ok and c["min"] in range(1, 6) and len(raw(c["p256dh"])) == 65 and len(raw(c["auth"])) == 16 and len(raw(c["d"])) == 32:
            return c
    except Exception:
        pass
    return None


def status():
    """Til appen: fingeraftrykket, og om koden kan læses."""
    return dict(id=ident(), ok=bool(read(code()))) if code() else None


def current(con):
    """De samme spil som fanen Forslag, bedste først, ét pr. kamp."""
    seen, best = service.prices(con), {}
    if not seen["updated"]:
        return []
    sure = {tuple(key): (p, n) for *key, p, n in seen["market"]}
    ms = {m["id"]: m for m in service.upcoming(con)}
    starts = dict(con.execute("SELECT match_id, start FROM starts").fetchall())
    for *key, book, odds, _ in seen["items"]:
        key = tuple(key)
        m = ms.get(key[0])
        if key not in sure or not m:
            continue
        begins = m["kickoff_utc"] or starts.get(m["id"])
        if begins[:16] <= db.now()[:16] if begins else m["date"] < service.today():
            continue
        chance, n = sure[key]
        u = service.units(odds, chance, n)
        rank = (u, (chance * odds - 1) / max(odds - 1, .5), odds)
        if u and (key[0] not in best or rank > best[key[0]]["rank"]):
            text = con.execute("SELECT text FROM outcomes WHERE match_id=? AND subject=? AND market=? AND line IS ? AND selection=?", key).fetchone()[0]
            best[key[0]] = dict(rank=rank, match_id=key[0], units=u, text=text, odds=odds, book=book, least=math.ceil(101 / chance - 1e-9) / 100, m=m, begins=begins)
    return sorted(best.values(), key=lambda t: t["rank"], reverse=True)


def plural(n):
    return f"{n} unit{'s' if n > 1 else ''}"


def when(t):
    if t["begins"]:
        d = datetime.fromisoformat(t["begins"].replace("Z", "+00:00")).astimezone(ZoneInfo("Europe/Copenhagen"))
        return f"{DAYS[d.weekday()]} {d.day}/{d.month} kl. {d:%H.%M}"
    d = datetime.fromisoformat(t["m"]["date"])
    return f"{DAYS[d.weekday()]} {d.day}/{d.month}"


def message(tips):
    dk = lambda x: f"{x:.2f}".replace(".", ",")
    foot = "Estimat, ingen garanti. 18+"
    if len(tips) == 1:
        t = tips[0]
        game = f"{t['m']['home']} – {t['m']['away']}" if t["m"]["away"] else t["m"]["home"]
        return dict(title=f"Nyt forslag: {plural(t['units'])}", body=f"{t['text']}, odds {dk(t['odds'])} hos {t['book']}\n{game}, {when(t)}\nSpil kun til mindst {dk(t['least'])}. {foot}")
    lines = [f"{plural(t['units'])}: {t['text']}, odds {dk(t['odds'])}" for t in tips[:3]] + ([f"og {len(tips) - 3} mere"] if len(tips) > 3 else [])
    return dict(title=f"{len(tips)} nye forslag, op til {plural(tips[0]['units'])}", body="\n".join(lines) + f"\n{foot}")


def prepare(con):
    """Vælg beskeder. En kamp giver kun besked igen, hvis dens bedste forslag får flere units end sidst."""
    queue().unlink(missing_ok=True)
    if not code():
        return
    c = read(code())
    if not c:
        print("[alarm] koden kan ikke læses. Lav en ny i appen under Mere, Alarm")
        return
    out = []
    if not con.execute("SELECT 1 FROM alarm_codes WHERE id=?", (ident(),)).fetchone():
        con.execute("DELETE FROM alarm_codes")
        con.execute("DELETE FROM alarms")  # ny kode: begynd forfra med de forslag, der er nu
        con.execute("INSERT INTO alarm_codes VALUES(?)", (ident(),))
        out.append(dict(title="Alarmen er slået til", body=f"Du får besked ved forslag på mindst {plural(c['min'])}.", tag="til"))
    told = dict(con.execute("SELECT match_id, units FROM alarms").fetchall())
    new = [t for t in current(con) if t["units"] >= c["min"] and t["units"] > told.get(t["match_id"], 0)]
    if new:
        out.append(message(new) | dict(tag=f"forslag-{int(time.time())}"))
        con.executemany("INSERT OR REPLACE INTO alarms VALUES(?,?)", [(t["match_id"], t["units"]) for t in new])
    if out:
        queue().write_text(json.dumps(out), "utf-8")
    print(f"[alarm] {len(out)} beskeder klar")


def encrypt(c, data, salt=None, own=None):
    """RFC 8291: kun telefonen kan læse beskeden, ikke Apple eller Google."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    salt, own = salt or os.urandom(16), own or ec.generate_private_key(ec.SECP256R1())
    theirs = raw(c["p256dh"])
    mine = own.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    derive = lambda key, salt, info, n: HKDF(hashes.SHA256(), n, salt, info).derive(key)
    shared = own.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), theirs))
    key = derive(shared, raw(c["auth"]), b"WebPush: info\0" + theirs + mine, 32)
    sealed = AESGCM(derive(key, salt, b"Content-Encoding: aes128gcm\0", 16)).encrypt(derive(key, salt, b"Content-Encoding: nonce\0", 12), data + b"\2", None)
    return salt + struct.pack("!IB", 4096, len(mine)) + mine + sealed


def permit(c, site):
    """RFC 8292: underskrift, der viser, at beskeden kommer fra den, telefonen gav lov."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    key = ec.derive_private_key(int.from_bytes(raw(c["d"])), ec.SECP256R1())
    u = urlsplit(c["endpoint"])
    head = b64(json.dumps(dict(typ="JWT", alg="ES256")).encode()) + "." + b64(json.dumps(dict(aud=f"{u.scheme}://{u.netloc}", exp=int(time.time()) + 6 * 3600, sub=site)).encode())
    r, s = decode_dss_signature(key.sign(head.encode(), ec.ECDSA(hashes.SHA256())))
    public = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return f"vapid t={head}.{b64(r.to_bytes(32) + s.to_bytes(32))}, k={b64(public)}"


def send(site, client=None, pause=5):
    """Send de ventende beskeder. Loggen er offentlig og viser kun antal og svarkode."""
    if not queue().exists():
        print("[alarm] ingen beskeder")
        return True
    c, items = read(code()), json.loads(queue().read_text("utf-8"))
    queue().unlink()
    if not c:
        return False
    good = 0
    with client or httpx.Client(timeout=20) as web:
        for item in items:
            for attempt in range(4):
                try:
                    r = web.post(c["endpoint"], content=encrypt(c, json.dumps(item).encode()), headers={
                        "Authorization": permit(c, site), "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream", "TTL": str(LIFE), "Urgency": "high"}).status_code
                except httpx.HTTPError as e:
                    r = type(e).__name__
                if r in (404, 410):
                    print("[alarm] telefonen har slået alarmen fra. Lav en ny kode i appen, eller slet hemmeligheden ALARM")
                    return True
                if r in (200, 201, 202):
                    good += 1
                    break
                if isinstance(r, int) and r < 500 and r != 429:
                    break
                time.sleep(pause * attempt)
            if r not in (200, 201, 202):
                print(f"[alarm] afvist: {r}")
    print(f"[alarm] {good} af {len(items)} beskeder sendt")
    return good == len(items)


if __name__ == "__main__":
    sys.exit(0 if send(sys.argv[1]) else 1)
