# Sportsanalytikeren

Estimerer sandsynligheder i **kommende** kampe ud fra den aktuelle sæson. Kun gratis kilder, ingen API-nøgler.

**Tallene er estimater, ikke garantier. Spil er 18+.**

## Kør den

Kræver Python 3.11 eller nyere. Åbn en terminal i denne mappe.

    python3 -m venv .venv
    .venv/bin/pip install -r requirements.txt
    .venv/bin/python -m app.cli setup
    .venv/bin/python -m app.cli serve

På Windows: brug `py` i stedet for `python3` og `.venv\Scripts\` i stedet for `.venv/bin/`.
Åbn derefter http://127.0.0.1:8000. Appen kan kun nås fra din egen computer og har ikke login.

| Kommando | Virkning |
|---|---|
| `python -m app.cli update` | Hent nyt fra de automatiske kilder |
| `python -m app.cli backtest` | Vælg indstillinger og test modellerne igen |
| `python -m pytest` | Automatiske test (opdigtede, mærkede testdata; aldrig din database) |

Første `setup` tager typisk 10-20 minutter, fordi Wikipedia beder om pauser. Derefter hentes kun ændrede sider.
Mens serveren kører, tjekkes kilderne automatisk: dagligt og hver 3. time omkring kampdage. Du skal aldrig hente
eller uploade data selv.

## Telefonversionen (GitHub Pages)

`.github/workflows/opdater.yml` kører cirka hver time på GitHub (kan være forsinket): henter odds hver gang og andre data højst hver 3. time, afprøver modellerne og offentliggør appen.
Beregningerne sker i browseren med samme Python-kode (`app/web.py`, `static/worker.js`). Liste, favoritter og odds bliver i browseren.

1. Vælg *Settings → Pages → Source: GitHub Actions* i repositoriet.
2. Vælg *Actions → Opdater appen → Run workflow*. Første gang tager typisk 15-25 minutter.
3. Åbn adressen under *Settings → Pages* på telefonen, og læg den på hjemmeskærmen.

Fanen *Topliste* viser alle modellens udfald for de næste 14 dage fra højeste til laveste chance. Den beregnes ved hver opdatering. Udfald sammenlignes med odds fra Oddset (Danske Spil) og Unibet via PropLine (gratis nøgle i GitHub-hemmeligheden `PROPLINE_KEY`, ikke open source) og ellers fra nflverse til NFL. Udfald med mindst 1 % værdi får 1-5 units, resten viser "Intet spil". Units er en halv Kelly-indsats, hvor 1 unit som standard er 10 kr. Chancen er markedets (Pinnacle og mindst to andre), ikke modellens, fordi modellen ikke har slået bookmakerne i test. Reglerne står i `units()` i `app/service.py` og `static/app.js`, og facit samles i `unit_log`. Udfald med mindst 1 unit gemmes i `tips` med låste odds og vises under *Mere, Historik* med hitrate og resultat.

Fanen *Forslag* viser kun udfald med units, det bedste i hver kamp først, med det laveste odds, der stadig giver værdi. Fanen *Spillere* viser de spillerodds, der er bedst ifølge modellen. I fodbold får de ikke units, fordi bookmakerne kun sætter odds på "ja", så markedets chance er ukendt. I NFL og NBA er der odds på over og under, så de kan få units. NBA-spillere vurderes i `app/nba.py` ud fra mindst tre andre bookmakere, da appen ingen spillermodel har der. Spillerodds uden units, men med værdi, gemmes i `tips` med metoden `spiller` som kontrol.

Knappen *Spillet* ved et udfald registrerer et spil, du selv har placeret, med dine odds, beløb og bookmaker. *Min liste* → *Mine spil* viser resultat i kroner, hitrate og afkast. Appen afgør spillet, når resultatet er hentet, og du kan rette det, hvis bookmakeren har afgjort anderledes. Spillene ligger kun i telefonens browser og følger med i sikkerhedskopien. De kan kun registreres før kampstart.

Siden *Status og kilder* (under *Mere*) i appen tjekker selv kilder, resultater, sæsonskift, træfsikkerhed, tidsplan og sikkerhedskopi, og forsiden
viser en besked, når noget kræver handling. GitHub kan stoppe tidsplaner efter 60 dage uden ændringer; appen siger til 14 dage
før, og en ny linje i `VEDLIGEHOLD.md` udskyder det. Er tidsplanen stoppet, så vælg *Actions → Opdater appen → Enable workflow*.

Byg den lokalt med `python -m app.cli publish site`. Den offentliggjorte database (`data/sport.db.gz`) er en samling af
kilderne nedenfor, og hver del har fortsat sin egen licens.

## Hvad er dækket

| Sport | Markeder | Kilder |
|---|---|---|
| NFL | Spillere: passing, rushing, receiving yards, attempts, targets, receptions, touchdowns. Hold: vinder, handicap, point | nflverse |
| NBA | Hold: vinder, handicap, point | Wikipedia |
| Premier League, Bundesliga | Sejr/uafgjort/nederlag, mål, handicap, målscorere | OpenLigaDB, openfootball, Wikipedia (Premier Leagues målscorere) |
| LaLiga, Serie A | Samme | Wikipedia (resultater), openfootball (program) |
| Superliga, A-League | Samme | Wikipedia |
| Cykling, WorldTour | Vinder, top 3, top 10 i endagsløb og samlet klassement | Wikidata (startlister, placeringer), Wikipedia (kalender) |

Kort (gult eller rødt) og assists pr. spiller vurderes i Premier League, LaLiga, Serie A og Bundesliga, når PropLine har tal for
mindst 85 % af ligaens kampe. I A-League har kilden for få kampe, og Superligaen dækker den ikke. Modellen (`app/props.py`) er
målt på anden halvdel af den aktuelle sæson, og chancen gælder, hvis spilleren kommer på banen.

Ikke dækket, fordi ingen åben kilde klart må bruges: spillerstatistik i NBA, skud på mål, hjørnespark, opstillinger
og skader uden for NFL. Cykling dækker ikke etaper og løb uden for WorldTour.

## Kilder og vilkår

Alle kilder er gratis og må hentes automatisk. Kun PropLine kræver en nøgle og er ikke open source.
PropLines kampstatistik må ikke udgives som datasæt. Rådata ligger derfor kun i GitHubs byggecache (`data/kampdata`), og den
offentlige database har alene beregningerne. Forsvinder cachen, hentes sæsonen igen over en til to døgns kørsler.

- **nflverse** (CC-BY-4.0): kildeangivelse kræves. Licensen er nflverse's egen; dele af data stammer oprindeligt fra
  NFL og Pro Football Reference, som har egne vilkår.
- **OpenLigaDB** (ODbL 1.0): kildeangivelse. Del du en ændret database, skal den have samme licens.
- **Wikipedia** (CC BY-SA 4.0): kildeangivelse og samme licens ved deling. Skrevet af frivillige.
- **Wikidata** (CC0): frit at bruge. Skrevet af frivillige, og de fleste startlister har ingen kildehenvisning.
- **openfootball** (public domain).

Wikimedia vil gerne kunne kontakte dem, der bruger deres API. Vil du oplyse en adresse, så sæt miljøvariablen
`SPORT_CONTACT`. Appen sender ellers ingen oplysninger om dig.

Sådan sikres kvaliteten: NBA- og A-League-kampe læses fra begge holds sider, og et resultat bruges kun, hvis de er
enige. I Superligaen har kun nogle klubber en side med datoer, så en del resultater vises uden dato, og kommende
kampe uden dato vises ikke.

En ny kilde er et modul med en klasse, der arver `Source` (`app/sources/base.py`), plus én linje i
`app/sources/__init__.py`.

## Modellerne

Kun kampe i den aktuelle sæson indgår i estimatet (undtagen i cykling, se nedenfor). Forrige sæson vises som sammenligning og bruges til
at vælge modellernes generelle indstillinger.

- **NFL-spillere** (`app/players.py`): volumen x effektivitet x modstander x forventet kampforløb, med de
  nyeste kampe vægtet højest. Negativ binomialfordeling.
- **Hold** (`app/teams.py`): angrebs- og forsvarsstyrke justeret for modstandere. Poisson i fodbold,
  normalfordeling i NFL og NBA.
- **Målscorere** (`app/scorers.py`): spillerens andel af holdets mål gange holdets forventede mål. Kilderne har ingen
  opstillinger, så chancen gælder uanset, om spilleren er med. En vurdering kræver, at mindst 80 % af holdets mål har
  kendt målscorer. I testen blev de allerstørste topscorere vurderet lidt for lavt.
- **Cykling** (`app/cycling.py`): styrke ud fra placeringer i alle løb, samme slags løb, samme løb før og seneste måned.
  Plackett-Luce-rangering med en risiko for at udgå. Løb fra de seneste 400 dage tæller med, de nyeste mest, fordi
  sæsonen er for kort alene. Løbet vurderes først, når mindst 85 % af det ventede felt står på startlisten. Rutens profil,
  holdtaktik og skader indgår ikke.
- **Interval**: 80 %, fundet ved gentagne gange at vægte sæsonens kampe tilfældigt.

Afprøvet og fravalgt, fordi det ikke gav en sikker forbedring: vejr, quarterback-justering og EPA i NFL (testet på 2018-2026)
og hviledage i NBA. Skifter et NFL-hold quarterback, advarer appen i stedet.

Kendte begrænsninger: Vejr, rejseafstand og bekræftede opstillinger indgår ikke. En skadet medspillers
ekstra chancer fordeles ikke automatisk; ret eventuelt snaps-procenten. I NFL's sidste uger kan hold hvile
deres stamspillere, og det kender modellen ikke. Skader indgår slet ikke i NBA og fodbold.

## Kongens nytårstale

Siden under *Mere* bygger på `static/tale.json`. `app/tale.py` tæller emnerne i `tale/emner.json` i de tidligere taler fra kongehuset.dk. Selve talerne ligger ikke her.
Filen laves i hånden en gang om året. Tallene er løse skøn og giver ikke units.

## Alarm

Under *Mere > Alarm* kan telefonen få besked, når et forslag har mindst det valgte antal units (Web Push). Telefonen laver selv nøgle og abonnement og viser dem som
en kode, der gemmes som GitHub-hemmeligheden `ALARM`. `app/alarm.py` vælger beskederne under opdateringen og sender dem krypteret, når siden er udgivet. Uden hemmeligheden
sker der intet. Kun et fingeraftryk af koden og de kampe, der er givet besked om, står i de offentlige data.

## Modellens mening

`tips.model_p` er modellens chance, da et forslag opstod. Den påvirker ikke units. Historik viser forslag, hvor modellen var enig og uenig,
hver for sig mod slutodds, så det kan afgøres, om modellen tilfører noget. Tom betyder ingen model eller et forslag fra før 30.12.2026.

## Ligaer kun til odds

`app/market.py` har 13 fodboldligaer og turneringer uden model. Chancen er medianen af mindst tre bookmakere uden margin, og units
beregnes som ellers. Kampe, odds og resultater kommer fra PropLine. Pokalkampe afgøres efter 90 minutter. De ekstra ligaer hentes kun,
når der er mindst 150 af dagens kald tilbage, så de andre ligaer altid kommer først.

## Slutodds

Ved hver hentning gemmes Pinnacles chance uden margin for de forslag, hvis kamp ikke er begyndt. Den sidste før kampstart bliver
stående. Er den højst 3 timer gammel, tæller den som slutodds, og forslagets værdi er `odds × chance − 1`. Resultatet står under
Historik og kræver ikke, at kampen er afgjort. PropLines eget kald til slutodds kræver betaling og bruges ikke.
