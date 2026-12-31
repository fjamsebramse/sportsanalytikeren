"""Kongens nytårstale: python -m app.tale <mappe med taler som ÅR.txt> <emner.json>

Tæller ord og temaer i tidligere taler og skriver static/tale.json. Talerne selv udgives ikke, kun optællingen.
Chancen har to dele: hvor ofte ordet er nævnt før, og et skøn over, hvad 2026 betyder. Skønnet står for sig selv i filen.
"""
import json
import math
import re
import sys
from collections import Counter
from pathlib import Path

KING = 2024  # første tale af kong Frederik
OLD = .35  # vægt på dronning Margrethes taler
PRIOR, STRENGTH = .3, 1.0  # uden erfaring: 30 %, talt som én tale
STEP = .7  # ét trin i skønnet over 2026, i log-odds


def mentions(pattern, text):
    return len(re.findall(rf"(?<![\w])(?:{pattern})", text, re.I))


def shift(p, x):
    return 1 / (1 + math.exp(-(math.log(p / (1 - p)) + x)))


def chance(counts, before=9999, step=0):
    """counts: {år: antal}. Kun taler før `before` tæller, så metoden kan prøves på gamle taler."""
    past = [(1 if y >= KING else OLD, n > 0) for y, n in counts.items() if y < before]
    a = PRIOR * STRENGTH + sum(w for w, hit in past if hit)
    b = (1 - PRIOR) * STRENGTH + sum(w for w, hit in past if not hit)
    p, sd = a / (a + b), math.sqrt(a * b / (a + b) ** 2 / (a + b + 1))
    return tuple(round(shift(min(.97, max(.02, x)), step * STEP), 3) for x in (p, p - 1.28 * sd, p + 1.28 * sd))


def trial(items, years):
    """Hvor godt havde optællingen alene ramt kongens egne taler? Brier: 0 er perfekt, 0,25 er plat eller krone."""
    rows = [(chance(i["counts"], y)[0], i["counts"][y] > 0) for y in years if y >= KING for i in items if min(i["counts"]) < KING]
    return dict(n=len(rows), brier=round(sum((p - hit) ** 2 for p, hit in rows) / len(rows), 3), right=sum((p >= .5) == hit for p, hit in rows)) if rows else None


def index(texts):
    """Alle ord med antal pr. tale (højst 9), så man kan søge. Rækkefølgen er alfabetisk; talerne kan ikke genskabes."""
    seen = {y: Counter(re.findall(r"[^\W\d_]+(?:-[^\W\d_]+)*", t.lower())) for y, t in texts.items()}
    return {w: "".join(str(min(9, seen[y][w])) for y in texts) for w in sorted(set().union(*seen.values())) if len(w) > 1}


def build(folder, topics):
    texts = {int(f.stem): f.read_text("utf-8") for f in sorted(Path(folder).glob("[0-9]*.txt"))}
    spec = json.loads(Path(topics).read_text("utf-8"))
    items = []
    for t in spec["topics"]:
        counts = {y: mentions(t["match"], text) for y, text in texts.items() if y >= t.get("since", 0)}  # titler, der har skiftet person
        p, lo, hi = chance(counts, step=t.get("step", 0))
        items.append(dict(text=t["text"], group=t["group"], counts=counts, base=chance(counts)[0], step=t.get("step", 0), p=p, lo=lo, hi=hi, why=t.get("why", ""), url=t.get("url", "")))
    items.sort(key=lambda i: (-i["p"], i["text"]))
    return dict(made=spec["made"], start=spec["start"], speeches=[dict(year=y, words=len(t.split()), url=spec["sources"][str(y)]) for y, t in texts.items()],
                trial=trial(items, texts), items=items, words=index(texts), style=spec.get("style", []), outline=spec.get("outline", []))


if __name__ == "__main__":
    out = Path(__file__).parent.parent / "static" / "tale.json"
    out.write_text(json.dumps(build(*sys.argv[1:3]), ensure_ascii=False, indent=0), "utf-8")
    print(out)
