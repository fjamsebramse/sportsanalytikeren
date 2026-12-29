"""Samme klub staves forskelligt i kilderne. Her oversættes til ét fælles navn."""
import re
import unicodedata

NOISE = {"fc", "cf", "afc", "ac", "acf", "as", "ss", "ssc", "us", "rc", "rcd", "ca", "cd", "ud", "sc", "bc", "cfc", "bk", "if",
         "ff", "club", "calcio", "de", "la", "a", "the", "tsg", "f", "c", "boldklub", "fodbold"}
ALIAS = {"athletic bilbao": "athletic club", "inter milan": "fc internazionale milano", "f c copenhagen": "fc kobenhavn", "copenhagen": "fc kobenhavn", "fc copenhagen": "fc kobenhavn",
         "aarhus gymnastikforening": "agf", "aarhus": "agf", "odense": "ob", "odense boldklub": "ob"}


def words(name):
    s = name.lower().replace("ø", "o").replace("æ", "ae").replace("å", "a")
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    s = " ".join(re.findall(r"[a-z0-9]+", s))
    s = ALIAS.get(s, s)
    w = {x for x in s.split() if not x.isdigit()}
    return (w - NOISE) or w


def resolve(name, known):
    """Find klubben i `known`. None, hvis der ikke er præcis ét bedste bud."""
    if name in known:
        return name
    w = words(name)
    score = sorted(((len(w & k) / len(w | k), n) for n in known if (k := words(n)) & w), reverse=True)
    if not score or score[0][0] < .3 or (len(score) > 1 and score[1][0] == score[0][0]):
        return None
    return score[0][1]


def mapping(names, known):
    """Kræver én-til-én. En forkert parring ville give forkerte resultater, så tvivl er en fejl."""
    out = {n: resolve(n, known) for n in names}
    if None in out.values() or len(set(out.values())) != len(out):
        raise ValueError(f"Kan ikke parre holdnavne entydigt: {[n for n, v in out.items() if v is None] or out}")
    return out


def football_id(league, season, home, away):
    return f"of-{league}-{season}-{home}-{away}".replace(" ", "_")
