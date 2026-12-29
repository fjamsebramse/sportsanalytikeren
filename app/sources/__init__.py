import os

from . import propline
from .nflverse import Nflverse
from .openfootball import OpenFootball
from .openligadb import OpenLigaDB
from .wikidata import Wikidata
from .wikipedia import Wikipedia

# Rækkefølgen betyder noget: openfootball leverer kampprogrammet, som de næste to sætter resultater på.
SOURCES = {s.id: s for s in (Nflverse(), OpenFootball(), OpenLigaDB(), Wikipedia(), Wikidata())}
# Odds kræver en nøgle. Uden den virker resten af appen som før.
if os.environ.get("PROPLINE_KEY"):
    SOURCES["propline"] = propline.SOURCE
