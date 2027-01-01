const $ = (s, r = document) => r.querySelector(s);
const app = $("#app");
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const NA = '<span class="muted">ikke tilgængelig</span>';
const num = (x, d = 0) => x == null ? NA : x.toLocaleString("da-DK", {minimumFractionDigits: d, maximumFractionDigits: d});
const pct = (x, d = 0) => x == null ? NA : num(x * 100, d) + " %";
const signed = (x, unit, d = 1) => x == null ? "–" : (+(x * 100).toFixed(d) === 0 ? "" : x > 0 ? "+" : x < 0 ? "−" : "") + num(Math.abs(x * 100), d) + " " + unit;
const day = (s, o = {day: "numeric", month: "short", year: "numeric"}) => new Date(s + "T12:00").toLocaleDateString("da-DK", o);
const stamp = s => s ? new Date(s).toLocaleString("da-DK", {dateStyle: "medium", timeStyle: "short"}) : "aldrig";
const url = (page, id) => `#/${page}/${encodeURIComponent(id)}`;
const link = (page, id, text) => `<a href="${esc(url(page, id))}">${esc(text)}</a>`;

/* Webudgaven regner i browseren (worker.js). Den lokale udgave spørger serveren. */
const WEB = document.documentElement.dataset.web;
const engine = {ready: false, waiting: new Map(), n: 0};
if (WEB) {
  engine.start = fetch("data/start.json", {cache: "no-cache"}).then(r => r.json()).catch(() => null);
  engine.boot = (async () => {
    if ("serviceWorker" in navigator) {
      // Vent kort på service workeren, så filerne gemmes allerede første gang.
      const taken = navigator.serviceWorker.controller ? 0 : new Promise(r => navigator.serviceWorker.addEventListener("controllerchange", r, {once: true}));
      navigator.serviceWorker.register("sw.js").catch(() => {});
      navigator.serviceWorker.addEventListener("message", e => { if (e.data?.forslag) { location.hash = "#/forslag"; location.reload(); } });  // trykket på en alarm: hent de nyeste odds
      await Promise.race([taken, new Promise(r => setTimeout(r, 3000))]);
    }
    navigator.storage?.persist?.().catch(() => {});
    const w = engine.worker = new Worker("static/worker.js", {type: "module"});
    await new Promise((done, stop) => {
      w.onerror = () => stop(new Error("Beregningerne kunne ikke startes. Opdatér telefonens system eller browser, og prøv igen"));
      w.onmessage = ({data: d}) => {
        if (d.mine) try { localStorage.setItem("mine", d.mine); } catch { alert("Telefonen kunne ikke gemme din liste. Frigør plads, og prøv igen."); }
        if (d.ready) { engine.ready = true; done(); }
        if (d.failed) stop(new Error(navigator.onLine ? `Beregningerne kunne ikke startes: ${d.failed}` : "Der er ingen forbindelse. Åbn appen med internet første gang"));
        const p = engine.waiting.get(d.id);
        if (p) { engine.waiting.delete(d.id); d.ok ? p.done(d.data) : p.stop(new Error(d.data)); }
      };
      w.postMessage({init: {runtime: WEB, numpy: document.documentElement.dataset.numpy, mine: localStorage.getItem("mine")}});
    });
  })();
  engine.boot.catch(() => {});
  let seen = Date.now();
  document.addEventListener("visibilitychange", async () => {
    if (document.hidden || !engine.ready || Date.now() - seen < 30 * 60e3) return;
    seen = Date.now();
    const fresh = await engine.ask({refresh: true});
    if (fresh) engine.ranking = null;
    if (fresh && ["", "#/", "#/kilder", "#/min-liste", "#/mine-spil", "#/topliste", "#/forslag", "#/spillerodds"].includes(location.hash)) route();
  });
}
engine.ask = m => new Promise((done, stop) => { const id = ++engine.n; engine.waiting.set(id, {done, stop}); engine.worker.postMessage({id, ...m}); });
async function compute(path, body, method) {
  if (path === "prices") return fetch("data/odds.json", {cache: "no-cache"}).then(r => r.ok ? r.json() : {items: []}).catch(() => ({items: []}));
  if (!engine.ready) {
    const s = !body && !method && await engine.start;
    if (s && path in s.answers && Date.now() - new Date(s.built) < 12 * 36e5) return s.answers[path];
    await engine.boot;
  }
  if (path === "outcomes") return engine.ranking ||= engine.ask({path, method: "GET", body: null}).then(JSON.parse);
  return JSON.parse(await engine.ask({path, method: method || (body ? "POST" : "GET"), body: body ? JSON.stringify(body) : null}));
}
/* Svar til en side, brugeren har forladt, kasseres. Ellers kunne den gamle side overskrive den nye. */
let turn = 0;
const stay = async p => { const mine = turn, v = await p.then(d => () => d, e => () => { throw e; }); return mine === turn ? v() : new Promise(() => {}); };
const api = (...a) => stay(WEB ? compute(...a) : request(...a));
async function request(path, body, method) {
  const r = await fetch("api/" + path, body || method ? {method: method || "POST", headers: {"Content-Type": "application/json"}, body: body && JSON.stringify(body)} : {});
  const d = await r.json();
  if (!r.ok) throw new Error(typeof d.detail === "string" ? d.detail : "Kontrollér de indtastede værdier");
  return d;
}
const table = (heads, rows, left = 1) => `<div class="scroll"><table><thead><tr>${heads.map((h, i) => `<th${i < left ? ' class="l"' : ""}>${h}</th>`).join("")}</tr></thead><tbody>${rows.map(r => `<tr>${r.map((c, i) => `<td${i < left ? ' class="l"' : ""}>${c}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;

/* Ligaer uden model: chancen er bookmakernes. Samme liste som LEAGUES i app/market.py. */
const ODDS = ["Champions League", "Europa League", "Conference League", "Championship", "League One", "League Two", "FA Cup", "EFL Cup", "Ligue 1", "LaLiga 2", "Primeira Liga", "Scottish Premiership", "Saudi Pro League"];
const noModel = (subject, league) => isNba(subject) || (subject === "hold" && ODDS.includes(league));
const LEAGUES = {fodbold: ["Superliga", "Premier League", "LaLiga", "Serie A", "Bundesliga", "A-League", ...ODDS], nba: ["NBA"], nfl: ["NFL"], cykling: ["WorldTour"]};
const versus = m => m.away ? `${m.home} – ${m.away}` : m.home;
const chance = p => pct(p, p < .1 ? 1 : 0);
const teamLink = (league, name) => link("hold", `${league}|${name}`, name);
const kick = m => m.kickoff_utc ? new Date(m.kickoff_utc).toLocaleTimeString("da-DK", {hour: "2-digit", minute: "2-digit"}) : "";
const localDay = m => m.kickoff_utc ? new Date(m.kickoff_utc).toLocaleDateString("sv-SE") : m.date;
const dec = s => { s = String(s).trim().replace(",", "."); return s === "" ? null : Number(s); };
async function sourceLine(...ids) {
  const s = (await api("status")).sources.filter(s => ids.includes(s.id));
  return `<p class="muted small">Kilde: ${s.map(s => `<a href="${esc(s.url)}" rel="noreferrer">${esc(s.name)}</a>, hentet ${stamp(s.last_updated)}, tjekket ${stamp(s.last_checked)}`).join(". ")}.</p>`;
}

/* ---------- Vedligeholdelse ---------- */
const DAY = 864e5;
async function upkeep(st) {
  const out = [];
  if (WEB) {
    const last = Math.max(...st.sources.map(s => +new Date(s.last_checked || 0))), project = (await engine.start)?.project;
    const run = project && `<a href="${esc(project.url)}/actions/workflows/opdater.yml" rel="noreferrer">Åbn opdateringen på GitHub</a>`;
    const fresh = Date.now() - last < 30 * 36e5;
    out.push({ok: fresh, title: "Automatisk opdatering", html: fresh ? `Data er senest tjekket ${stamp(last)}.` : `Data er ikke opdateret siden ${stamp(last)}. Tjek, om telefonen er online. ${run ? `${run}, og tryk på Enable workflow, hvis knappen er der, og derefter på Run workflow.` : ""}`});
    if (project) {
      const stop = +new Date(project.changed) + 60 * DAY, ok = stop - Date.now() > 14 * DAY, d = day(new Date(stop).toLocaleDateString("sv-SE"));
      out.push({ok, title: "Tidsplan på GitHub", html: ok ? `GitHub kan stoppe tidsplanen ${d}, hvis koden ikke ændres inden. Du får besked her 14 dage før.` : `GitHub kan stoppe tidsplanen ${d}. <a href="${esc(project.url)}/edit/main/VEDLIGEHOLD.md" rel="noreferrer">Åbn logbogen</a>, skriv dagens dato på en ny linje, og tryk på Commit changes. Så udskydes det 60 dage.`});
    }
    const bell = await alarmState();
    if (bell.code) out.push({ok: bell.ok, title: "Alarm", html: `${bell.text}${bell.ok ? "" : ' <a href="#/alarm">Åbn Alarm</a>.'}`});
    const own = (await api("list")).items.length + (await api("favorites")).length, saved = +localStorage.getItem("kopi") || 0;
    const ok = !own || Date.now() - saved < 30 * DAY;
    out.push({ok, title: "Sikkerhedskopi", html: !own ? "Du har intet på din liste eller i favoritter endnu." : saved ? `Seneste kopi: ${stamp(saved)}.${ok ? "" : ' <a href="#/min-liste">Gem en ny kopi</a>.'}` : 'Din liste findes kun i denne browser. <a href="#/min-liste">Gem en kopi</a>.'});
  }
  return out.concat(st.checks.map(c => ({ok: c.ok, title: c.title, html: esc(c.text)})));
}
async function upkeepNote(st) {
  const bad = (await upkeep(st)).filter(c => !c.ok);
  return bad.length ? `<div class="note"><p><strong>Kræver din opmærksomhed: ${bad.map(c => esc(c.title.toLowerCase())).join(", ")}.</strong> <a href="#/kilder">Se, hvad du skal gøre</a></p></div>` : "";
}

/* ---------- Fælles byggesten ---------- */
const SPORTS = {"": "Alle", fodbold: "Fodbold", nfl: "NFL", nba: "NBA", cykling: "Cykling"};
const chips = (name, options, on) => `<div class="chips" role="group" aria-label="${esc(name)}">${Object.entries(options).map(([k, v]) => `<button type="button" data-chip="${esc(k)}" aria-pressed="${String(k) === String(on)}">${esc(v)}</button>`).join("")}</div>`;
const bindChips = (el, set) => el.querySelectorAll("[data-chip]").forEach(b => b.onclick = () => { el.querySelectorAll("[data-chip]").forEach(x => x.setAttribute("aria-pressed", x === b)); set(b.dataset.chip); });
const fold = (title, html, open = false) => `<details class="fold"${open ? " open" : ""}><summary>${title}</summary><div>${html}</div></details>`;
const conf = c => `<span class="conf ${{høj: "c3", middel: "c2", lav: "c1"}[c] || ""}">${esc(c[0].toUpperCase() + c.slice(1))} konfidens</span>`;
// Næsten sikre udfald rundes aldrig op til 100 %.
const top = p => p > .999 ? "over 99,9 %" : p < .001 ? "under 0,1 %" : pct(p, p > .9 || p < .1 ? 1 : 0);
const plus = n => { const d = new Date(); d.setDate(d.getDate() + n); return d.toLocaleDateString("sv-SE"); };
const nice = d => d === plus(0) ? "I dag" : d === plus(1) ? "I morgen" : (s => s[0].toUpperCase() + s.slice(1))(day(d, {weekday: "long", day: "numeric", month: "long"}));

/* ---------- Forside ---------- */
const front = {sport: "", league: "", from: "", to: ""};
async function home() {
  app.innerHTML = `<h1>Kommende kampe</h1><div id="sport">${chips("Sport", SPORTS, front.sport)}</div>
  <details class="filter"${front.league || front.from || front.to ? " open" : ""}><summary>Vælg liga eller datoer</summary><div class="fields">
    <label>Liga<select id="league"></select></label><label>Fra dato<input type="date" id="from"></label><label>Til dato<input type="date" id="to"></label>
  </div></details><div id="upkeep"></div><div id="out"></div>`;
  const leagues = () => { const l = front.sport ? LEAGUES[front.sport] : Object.values(LEAGUES).flat(); if (!l.includes(front.league)) front.league = ""; $("#league").innerHTML = `<option value="">Alle</option>${l.map(x => `<option>${x}</option>`).join("")}`; $("#league").value = front.league; };
  let seq = 0;
  const draw = async () => {
    const ranking = api("outcomes").catch(() => null), mine = ++seq, q = new URLSearchParams(Object.entries({sport: front.sport, league: front.league, date_from: front.from, date_to: front.to}).filter(([, v]) => v));
    const [ms, st, best] = await Promise.all([api("matches?" + q), api("status"), Promise.race([ranking, new Promise(r => setTimeout(r, 800))])]);
    if (mine !== seq || !$("#out")) return; // brugeren er gået videre
    const win = {}, groups = {};
    const chances = r => { for (const [id, subject, market, , sel, , p] of r.items) if (subject === "hold" && market.endsWith(":vinder")) (win[id] ||= {})[sel] = p; };
    if (best) chances(best);
    for (const m of ms) ((groups[localDay(m)] ||= {})[m.league] ||= []).push(m);
    const stale = st.coverage.filter(c => c.stale && ms.some(m => m.league === c.league)).map(c => c.league), days = Object.entries(groups);
    const src = await sourceLine(...new Set(st.coverage.filter(c => ms.some(m => m.league === c.league)).flatMap(c => c.sources).concat(ms.some(m => ODDS.includes(m.league)) ? ["propline"] : [])));
    if (mine !== seq || !$("#out")) return;
    let shown = 3;
    const show = () => {
      $("#out").innerHTML = (stale.length ? `<div class="note"><p><strong>Nye resultater mangler for ${stale.join(", ")}.</strong> Kampene kan ikke vurderes endnu. Appen prøver igen automatisk. <a href="#/kilder">Se status</a></p></div>` : "")
        + (days.slice(0, shown).map(([d, ls]) => `<h2 class="day">${nice(d)}</h2>${Object.entries(ls).map(([l, x]) => `<section class="list"><h3>${esc(l)}${ODDS.includes(l) ? ' <span class="muted small">kun odds</span>' : ""}</h3>${x.map(m => fixture(m, win[m.id])).join("")}</section>`).join("")}`).join("") || `<section class="empty"><p>Ingen kampe i perioden.</p><p class="muted">Prøv en anden sport eller andre datoer.</p></section>`)
        + (days.length > shown ? `<button id="more" class="wide-btn">Vis flere dage</button>` : ms.length === 300 ? '<p class="muted small">Viser de første 300 kampe. Vælg liga eller datoer for at se andre.</p>' : "")
        + (Object.keys(win).length ? `<p class="muted small">Procenterne er modellens chance for sejr de næste 14 dage${ms.some(m => ODDS.includes(m.league)) ? ', og bookmakernes i ligaer mærket "kun odds"' : ""}. X er uafgjort. Tider er i din tidszone.</p>` : "") + src;
      if ($("#more")) $("#more").onclick = () => { shown += 4; show(); };
    };
    show();
    // Kampene vises med det samme. Procenterne sættes på, når de er klar.
    if (!best) ranking.then(r => { if (r && mine === seq && $("#out")) { chances(r); show(); } });
    const note = await upkeepNote(st);  // må ikke forsinke kampene
    if ($("#upkeep")) $("#upkeep").innerHTML = note;
  };
  leagues();
  bindChips($("#sport"), s => { front.sport = s; leagues(); draw().catch(fail); });
  for (const key of ["league", "from", "to"]) {
    $("#" + key).value = front[key];
    $("#" + key).onchange = e => { front[key] = e.target.value; draw().catch(fail); };
  }
  await draw();
}
const odds3 = w => { const best = Math.max(...Object.values(w)); return `<span class="probs">${[["home", "1"], ["draw", "X"], ["away", "2"]].filter(([k]) => w[k] != null).map(([k, l]) => `<span class="${w[k] === best ? "best" : ""}"><small>${w.draw == null ? { home: "1", away: "2" }[k] : l}</small>${pct(w[k])}</span>`).join("")}</span>`; };
const fixture = (m, w) => `<a class="fix${kick(m) ? "" : " two"}" href="${esc(url("kamp", m.id))}">${kick(m) ? `<span class="k">${kick(m)}</span>` : ""}<span class="t">${m.away ? `<span>${esc(m.home)}</span><span>${esc(m.away)}</span>` : `<span>${esc(m.home)}</span>`}</span>${w ? odds3(w) : '<span class="go" aria-hidden="true">›</span>'}</a>`;

/* Bookmakernes odds. Er de mere end et døgn gamle, vises de ikke. */
const outcomeKey = (...a) => a.map(x => x ?? "").join("|");
async function offers() {
  const d = await api("prices"), map = new Map();
  if (d.updated && Date.now() - new Date(d.updated) < DAY) for (const [mid, subject, market, line, sel, book, odds, fair] of d.items) {
    const k = outcomeKey(mid, subject, market, line, sel);
    map.set(k, [...(map.get(k) || []), {book, odds, fair, line, market, mid, subject, sel}]);
  }
  map.updated = d.updated;
  map.sure = new Map(map.size ? (d.market || []).map(x => [outcomeKey(...x.slice(0, 5)), {chance: x[5], books: x[6]}]) : []);
  return map;
}

/* Units: 0 er intet spil. 1-5 er en halv Kelly-indsats ud fra markedets chance, hvor 1 unit er 1 % af spillebeløbet. Samme regler som units() i service.py. */
const units = (odds, chance, books) => {
  if (!chance) return {n: 0, k: -9, why: odds ? "Pinnacle eller nok andre bookmakere mangler, så værdien er ukendt" : "Ingen odds, så værdien er ukendt"};
  if (!odds) return {n: 0, k: -8, why: "Ingen odds hos Oddset, Unibet eller Bet25"};
  const value = chance * odds - 1, k = 50 * value / Math.max(odds - 1, .5);
  if (value > .15) return {n: 0, k: -7, why: "Oddset er mistænkeligt højt. Det kan være forældet eller en fejl"};
  if (value < .01) return {n: 0, k: Math.min(k, 0), why: value <= 0 ? "Ingen værdi i forhold til markedet" : "Værdien er for lille til at være sikker"};
  const n = Math.max(1, Math.min(books >= 6 ? 5 : books >= 4 ? 4 : 3, Math.floor(k + .5)));
  return {n, k, why: `${["Meget lille", "Lille", "Nogen", "God", "Klar"][n - 1]} værdi i forhold til ${books} bookmakere`};
};
const stake = () => { const v = +localStorage.getItem("unit"); return v > 0 ? v : 10; };
const unitLine = u => !u.n ? `<span class="units" data-n="0"><b>Intet spil</b><small>${u.why}</small></span>` : `<span class="units" data-n="${u.n}"><span aria-hidden="true">${[1, 2, 3, 4, 5].map(i => `<i${i <= u.n ? ' class="on"' : ""}></i>`).join("")}</span><b>${u.n} ${u.n === 1 ? "unit" : "units"} · ${num(u.n * stake(), stake() % 1 ? 2 : 0)} kr.</b><small>${u.why}</small></span>`;
/* Bedste odds blandt bookmakerne. Chancen er gennemsnittet af deres egne, uden margin. */
const bestOffer = all => { const top = all.reduce((a, b) => b.odds > a.odds ? b : a), fair = all.map(x => x.fair).filter(Boolean); return {odds: top.odds, book: top.book, fair: fair.length ? fair.reduce((a, b) => a + b) / fair.length : null}; };

/* ---------- Brugerens egne spil ---------- */
let toastTimer;
function toast(text) {
  let t = $("#toast");
  if (!t) { t = document.createElement("div"); t.id = "toast"; t.setAttribute("role", "status"); document.body.append(t); }
  t.textContent = text; t.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.hidden = true, 5000);
}
const kr = v => `${num(v, v % 1 ? 2 : 0)} kr.`;
const played = (own, id, subject, market, line, sel) => own.filter(i => i.stake != null && outcomeKey(i.match_id, i.subject, i.market, i.line, i.selection) === outcomeKey(id, subject, market, line, sel));
const playedLine = bets => bets.map(b => `<span class="played small">✓ Spillet: ${kr(b.stake)} til odds ${num(b.odds, 2)}</span>`).join("");
/* Formularen under et udfald. b er udfaldet, som det sendes til beregningen; q er markedets chance. */
function betForm(host, b, {title, odds, book, q, own}) {
  const same = host.firstChild && host.dataset.sel === b.selection;
  host.textContent = "";
  host.dataset.sel = b.selection;
  if (same) return;  // andet tryk lukker formularen
  const field = v => v ? String(Math.round(v * 100) / 100).replace(".", ",") : "", u = units(odds, q?.chance, q?.books);
  host.innerHTML = `<form class="bet">${title ? `<p><strong>${esc(title)}</strong></p>` : ""}<div class="fields"><label>Dine odds<input name="odds" inputmode="decimal" size="6" value="${field(odds)}" autocomplete="off"></label>
    <label>Beløb i kr.<input name="stake" inputmode="decimal" size="7" value="${field(u.n * stake())}" autocomplete="off"></label>
    <label>Bookmaker<input name="book" size="14" maxlength="60" value="${esc(book || "")}" placeholder="valgfri" autocomplete="off"></label></div>
    ${u.n ? "" : `<p class="small">Appen foreslår intet beløb. ${u.why}.</p>`}<p class="small muted">Ret tallene, så de svarer til din kupon. Appen registrerer kun spillet. Den placerer det ikke.</p><p role="status" class="small"></p><button class="primary">Gem spil</button></form>`;
  const f = host.firstChild, say = t => f.querySelector("[role=status]").textContent = t;
  f.onsubmit = async e => {
    e.preventDefault();
    const price = dec(f.odds.value), amount = dec(f.stake.value);
    if (!(price > 1 && price <= 1000)) return say("Skriv odds over 1, fx 1,85.");
    if (!(amount > 0 && amount <= 1e6)) return say("Skriv et beløb over 0 kr.");
    const button = f.querySelector("button");
    button.disabled = true;
    try {
      const r = await api("list", {...b, odds: null, stake: amount, price, book: f.book.value.trim() || null, units: units(price, q?.chance, q?.books).n});
      if (r.unavailable) throw new Error(r.unavailable);
      own.push({match_id: b.match_id, subject: b.subject, market: b.market, line: b.line ?? null, selection: b.selection, stake: amount, odds: price});
      host.innerHTML = `${playedLine([{stake: amount, odds: price}])} <a class="small" href="#/mine-spil">Se mine spil</a>`;
      host.dispatchEvent(new CustomEvent("played", {bubbles: true}));
    } catch (err) { button.disabled = false; say(`Spillet er ikke gemt. ${err.message}.`); }
  };
}

/* Alle udfald med de bedste odds (i[10] til i[13]), markedets chance (q) og units (u). */
async function ranked() {
  const [d, own, books] = await Promise.all([api("outcomes"), api("list"), offers()]);
  // Odds, brugeren selv har gemt på et udfald, bruges, når kilden ingen har.
  const typed = new Map(own.items.filter(i => i.odds).reverse().map(i => [outcomeKey(i.match_id, i.subject, i.market, i.line, i.selection), i]));
  const items = d.items.map(i => {
    const k = outcomeKey(...i.slice(0, 5)), all = books.get(k), mine = typed.get(k);
    if (all) { const b = bestOffer(all); return [...i.slice(0, 10), b.odds, b.fair, b.book, all]; }
    return i[10] ? [...i, "Bookmaker"] : mine ? [...i.slice(0, 10), mine.odds, mine.fair, "Dine odds"] : i;
  }).map(i => { const q = books.sure.get(outcomeKey(...i.slice(0, 5))); return Object.assign(i, {q, u: units(i[10], q?.chance, q?.books)}); });
  return {d, own, books, items};
}
const begun = m => m.kickoff_utc && new Date(m.kickoff_utc) <= new Date();
const where = m => `${m.away ? esc(versus(m)) : esc(m.home)}<br>${esc(m.league)}, ${nice(localDay(m)).toLowerCase()}${kick(m) ? ` kl. ${kick(m)}` : ""}`;
const spot = ([id, subject, market, line]) => esc([url("kamp", id), subject, market, line ?? ""].map((x, n) => n ? encodeURIComponent(x) : x).join("/"));
const facts = rows => `<dl class="facts">${rows.map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${v}</dd></div>`).join("")}</dl>`;
const playBox = (i, own, items) => `<div class="play">${playedLine(played(own.items, ...i.slice(0, 5)))}<button type="button" data-bet="${items.indexOf(i)}" aria-label="Spillet: ${esc(i[5])}">Spillet</button><div class="betbox"></div></div>`;
function bindBets(el, items, own) {
  el.addEventListener("click", e => {
    const b = e.target.closest("[data-bet]");
    if (!b) return;
    const i = items[b.dataset.bet], [id, subject, market, line, sel] = i;
    betForm(b.nextElementSibling, {match_id: id, subject, market, line, selection: sel}, {odds: i[10], book: ["Bookmaker", "Dine odds"].includes(i[12]) ? "" : i[12], q: i.q, own: own.items});
  });
}
const checkedAt = books => books.size ? `Odds hentet ${stamp(books.updated)}.` : `Friske odds er ikke tilgængelige lige nu.${books.updated ? ` Senest hentet ${stamp(books.updated)}.` : ""}`;
const soFar = (t, what) => t.settled ? `<b>${num(t.hits)} af ${num(t.settled)}</b> ${what} har ramt (${pct(t.hits / t.settled)}, ${pct(t.need)} giver nul). Resultat ${money(t.profit)} ved ${num(stake(), stake() % 1 ? 2 : 0)} kr. pr. unit.${t.settled < 200 ? " Det er for få til at konkludere noget." : ""}` : `${num(t.saved)} ${what} er registreret, men ingen er afgjort endnu. Metoden er altså ikke bevist.`;

const least = i => num(Math.ceil(101 / i.q.chance - 1e-9) / 100, 2);  // mindst 1 % værdi

/* ---------- Bedste forslag ---------- */
async function suggestions() {
  const [{d, own, books, items}, h] = await Promise.all([ranked(), api("history")]), src = await sourceLine("propline", "nflverse", "openfootball", "openligadb", "wikipedia");
  const bets = () => own.items.filter(b => b.stake != null && d.matches[b.match_id] && !begun(d.matches[b.match_id]));
  const named = b => items.find(i => outcomeKey(...i.slice(0, 5)) === outcomeKey(b.match_id, b.subject, b.market, b.line, b.selection))?.[5] || b.text;
  const draw = () => {
  const mine = bets(), taken = i => mine.filter(b => b.match_id === i[0]), games = new Map();  // spil på samme kamp
  const good = items.filter(i => i.u.n && !begun(d.matches[i[0]])), left = good.filter(i => !played(mine, ...i.slice(0, 5)).length).sort((a, b) => b.u.n - a.u.n || b.u.k - a.u.k);
  left.forEach(i => games.set(i[0], [...(games.get(i[0]) || []), i]));
  const fresh = [...games.values()].map(g => g[0]).filter(i => !taken(i).length), sum = fresh.reduce((s, i) => s + i.u.n, 0) * stake();
  const already = i => taken(i).length ? `<p class="taken small"><strong>Du har allerede spillet på kampen:</strong> ${taken(i).map(b => `${esc(named(b))}, ${kr(b.stake)} til odds ${num(b.odds, 2)}`).join("; ")}. Et spil mere i samme kamp giver større risiko på én kamp.</p>` : "";
  $("#tips").innerHTML = `${games.size ? `<p class="muted small" role="status">${num(games.size)} ${games.size === 1 ? "kamp" : "kampe"} med værdi. ${fresh.length ? `Indsats i alt, hvis du kun tager det bedste i hver kamp: ${kr(sum)}` : ""}${fresh.length < games.size ? ` Du har allerede spillet på ${num(games.size - fresh.length)} af kampene.${fresh.length ? " Det er ikke regnet med i beløbet." : ""}` : ""}</p>
  <div class="cards">${[...games.values()].map(([i, ...more]) => `<section class="card tip"><a class="head" href="${spot(i)}"><strong>${esc(i[5])}</strong><span class="muted small">${where(d.matches[i[0]])}</span></a>
    ${already(i)}${unitLine(i.u)}${facts([[i[12], num(i[10], 2)], ["Spil kun til mindst", least(i)], ["Markedets chance", pct(i.q.chance, 1)], ["Værdi mod markedet", signed(i.q.chance * i[10] - 1, "%")]])}${playBox(i, own, items)}
    ${more.length ? `<details class="filter"><summary>Også værdi i samme kamp (${more.length})</summary><p class="small muted">Udfald i samme kamp hænger ofte sammen. Vælg helst kun ét, ellers er det reelt ét større spil.</p>${more.map(o => `<div class="also"><a href="${spot(o)}">${esc(o[5])}</a><span class="small muted">Odds ${num(o[10], 2)} hos ${esc(o[12])}, mindst ${least(o)}. ${o.u.n} ${o.u.n === 1 ? "unit" : "units"}, værdi ${signed(o.q.chance * o[10] - 1, "%")}.</span>${playBox(o, own, items)}</div>`).join("")}</details>` : ""}</section>`).join("")}</div>`
    : good.length ? `<section class="empty"><p>Du har spillet alle forslag.</p><p class="muted">Nye forslag kommer, når odds ændrer sig. De hentes cirka hver time.</p></section>`
    : `<section class="empty"><p>Ingen spil med værdi lige nu.</p><p class="muted">Det er normalt. ${books.size ? "Bookmakerne betaler sjældent mere end markedet." : "Appen foreslår ikke spil ud fra gamle odds."} Kig igen senere. Odds hentes cirka hver time.</p></section>`}
  ${mine.length ? fold(`Allerede spillet (${num(mine.length)})`, `<ul>${mine.map(b => `<li>${esc(named(b))}<br><span class="small muted">${where(d.matches[b.match_id]).replace("<br>", ", ")}. ${kr(b.stake)} til odds ${num(b.odds, 2)}</span></li>`).join("")}</ul><p class="small">Trykkede du forkert? Slet spillet under <a href="#/mine-spil">Mine spil</a>, så kommer forslaget tilbage.</p>`) : ""}`;
  };
  app.innerHTML = `<h1>Bedste forslag</h1><p class="sub">Spil, hvor Oddset, Unibet eller Bet25 betaler mere end markedet. ${checkedAt(books)}</p><div id="tips"></div>
  ${WEB ? `<p class="small"><a href="#/alarm">Få besked, når der er et nyt forslag</a></p>` : ""}
  <section><h2>Holder forslagene?</h2><p>${soFar(h.total, "forslag")} <a href="#/historik">Se historikken</a></p></section>
  <p class="small muted">Værdien er regnet mod Pinnacle og mindst to andre bookmakere eller børser. Er oddset faldet under "Spil kun til mindst", er værdien væk. Tallene er estimater og ikke garantier. Spil er for personer over 18 år.</p>${src}`;
  draw();
  bindBets($("#tips"), items, own);
  $("#tips").addEventListener("played", () => { draw(); toast("Spillet er gemt under Mine spil, og forslaget er skjult."); });
}

/* ---------- Bedste spillerodds ---------- */
const TYPES = {maal: "Målscorere", assist: "Assists", kort: "Kort", passing_yards: "Passing yards", passing_tds: "Passing touchdowns", attempts: "Passing attempts", rushing_yards: "Rushing yards", carries: "Rushing attempts",
  receiving_yards: "Receiving yards", receptions: "Receptions", nba_point: "Point", nba_rebounds: "Rebounds", nba_assists: "Assists", nba_treere: "Trepointsscoringer", nba_pra: "Point + rebounds + assists", nba_steals: "Steals", nba_blocks: "Blocks"};
const star = {sport: "", kind: "", sort: "", shown: 20, days: {}};
async function playerOdds() {
  const [{d, own, books, items}, h] = await Promise.all([ranked(), api("history")]), src = await sourceLine("propline", "nflverse", "openfootball", "openligadb", "wikipedia");
  const sport = i => d.matches[i[0]].sport;
  const all = items.filter(i => i[1] !== "hold" && i[13] && !begun(d.matches[i[0]])).map(i => Object.assign(i, {v: (i.q ? i.q.chance : i[6]) * i[10] - 1})).sort((a, b) => b.v - a.v);
  const weight = i => i.v / Math.max(i[10] - 1, .5);  // som units: samme værdi tæller mest ved lave odds, hvor chancen er mindst usikker
  app.innerHTML = `<h1>Bedste spillerodds</h1><p class="sub">Spillere i fodbold, NBA og NFL. ${checkedAt(books)}</p>
  <div id="sport">${chips("Sport", {"": "Alle", fodbold: "Fodbold", nba: "NBA", nfl: "NFL"}, star.sport)}</div><div id="sort">${chips("Sortér", {"": "Bedste først", dato: "Dato"}, star.sort)}</div><div class="fields"><label>Type<select id="kind"></select></label></div><div id="out"></div>
  <section><h2>Holder de?</h2><p>Spillerodds med units tæller med under <a href="#/forslag">Forslag</a>. For resten: ${soFar(h.players, "spillerodds")} Appen registrerer selv dem med en værdi fra 0 til 15 % og regner med 1 unit på hver.</p></section>
  ${fold("Sådan læser du listen", `<p><strong>Units</strong> gives kun, når Pinnacle og mindst to andre bookmakere har samme spiller og samme grænse. Så kan markedets chance beregnes, præcis som under Forslag.</p>
    <p><strong>NBA:</strong> Appen har ingen egen model for spillere. Chancen er den midterste af mindst 3 andre bookmakeres, uden margin.</p>
    <p><strong>NFL:</strong> Har Pinnacle ikke grænsen, bygger værdien på appens model. Den har ikke slået bookmakerne i test.</p>
    <p><strong>Fodbold:</strong> Bookmakerne sætter kun odds på, at det sker, så markedets chance er ukendt. Værdien bygger alene på modellen, og der gives ikke units. Mange bookmakere giver indsatsen retur, hvis spilleren ikke kommer på banen, men for målscorere tæller appen det som ikke ramt.</p>
    <p>Er værdien over 15 %, er det oftest en fejl, et forældet odds eller viden, modellen mangler, fx en skade. De odds står for sig selv.</p>
    <p>Under "Bedste først" står odds med units øverst, derefter dem med værdi. Ved samme værdi kommer lave odds før høje, fordi små chancer er mest usikre. Under "Dato" står de tidligste dage øverst, og hver dag begynder med de 10 bedste odds.</p>
    <p>Der er odds på målscorere og assists i Premier League, LaLiga, Serie A og Bundesliga og på kort i Premier League. Spillerodds til Superligaen, A-League og cykling er ikke tilgængelige i appen. I NBA og NFL kommer de typisk først kort før kampen.</p>`)}
  <p class="small muted">Tallene er estimater og ikke garantier. Spil er for personer over 18 år.</p>${src}`;
  const basis = i => i.q ? ["Værdi mod markedet", "Markedets chance", i.q.chance] : isNba(i[1]) ? ["Værdi mod andre bookmakere", "Bookmakernes chance", i[6]] : ["Værdi ifølge modellen", "Modellens chance", i[6]];
  const row = (i, n) => { const [worth, whose, p] = basis(i); return `<li><a href="${spot(i)}"><span class="no">${n + 1}</span><span class="t"><strong>${esc(i[5])}</strong><span class="muted small">${where(d.matches[i[0]])}</span></span><span class="p"><b>${num(i[10], 2)}</b><span class="muted small">odds</span></span>
    ${i.u.n ? unitLine(i.u) : ""}<span class="wide">${facts([[worth, signed(i.v, "%")], [whose, chance(p)], ["Skal ramme", pct(1 / i[10], 1)], i.u.n ? ["Spil kun til mindst", least(i)] : ["Usikkerhed", `${chance(i[7])} til ${chance(i[8])}`]])}</span><span class="foot small muted">${esc(i[12])}${i.q || isNba(i[1]) ? "" : conf(i[9])}</span></a>${playBox(i, own, items)}</li>`; };
  const dayOf = i => localDay(d.matches[i[0]]), numbered = list => `<ol class="rank">${list.map(row).join("")}</ol>`;
  const byDay = list => [...new Set(list.map(dayOf))].sort().map(x => { const all = list.filter(i => dayOf(i) === x), n = star.days[x] || 10;
    return `<h2 class="date">${nice(x)} <span class="muted small">${num(all.length)} odds</span></h2>${numbered(all.slice(0, n))}${all.length > n ? `<button data-day="${x}" class="wide-btn" aria-label="Vis 20 mere, ${nice(x).toLowerCase()}">Vis 20 mere</button>` : ""}`; }).join("");
  const draw = () => {
    const rows = all.filter(i => (!star.sport || sport(i) === star.sport) && (!star.kind || i[2] === star.kind)), odd = rows.filter(i => i.v > .15);
    const best = rows.filter(i => i.u.n).sort((a, b) => b.u.n - a.u.n || b.u.k - a.u.k), plus = rows.filter(i => !i.u.n && i.v > 0 && i.v <= .15).sort((a, b) => weight(b) - weight(a)), list = [...best, ...plus, ...rows.filter(i => i.v <= 0)];
    $("#out").innerHTML = rows.length ? `<p class="note">${best.length ? `${num(best.length)} af ${num(rows.length)} odds har units.` : `Ingen af de ${num(rows.length)} odds har units lige nu.`} ${plus.length ? `${num(plus.length)} andre har lidt værdi, men på et svagere grundlag.` : ""} Et typisk odds her ligger på ${signed(rows[Math.floor(rows.length / 2)].v, "%", 0)}.</p>
      ${star.sort ? byDay(list) : numbered(list.slice(0, star.shown))}${!star.sort && list.length > star.shown ? `<button id="more" class="wide-btn">Vis 20 mere</button>` : ""}
      ${odd.length ? fold(`Mistænkeligt høje odds (${num(odd.length)})`, `<p>Over 15 % værdi skyldes oftest en fejl eller viden, appen mangler. Spil ikke på dem uden at undersøge hvorfor.</p>${numbered(star.sort ? [...odd].sort((a, b) => dayOf(a).localeCompare(dayOf(b))) : odd)}`) : ""}`
      : `<section class="empty"><p>Ingen spillerodds lige nu.</p><p class="muted">Odds på spillere kommer typisk få dage før kampen og hentes cirka hver time.</p></section>`;
    if ($("#more")) $("#more").onclick = () => { star.shown += 20; draw(); };
    $("#out").querySelectorAll("[data-day]").forEach(b => b.onclick = () => { star.days[b.dataset.day] = (star.days[b.dataset.day] || 10) + 20; draw(); });
  };
  const kinds = () => {
    const has = Object.keys(TYPES).filter(k => all.some(i => i[2] === k && (!star.sport || sport(i) === star.sport))), league = {nba: "NBA", nfl: "NFL", fodbold: "fodbold"};
    if (!has.includes(star.kind)) star.kind = "";
    $("#kind").innerHTML = `<option value="">Alle</option>${has.map(k => `<option value="${k}">${esc(TYPES[k])}${star.sport ? "" : ` (${league[sport(all.find(i => i[2] === k))]})`}</option>`).join("")}`;
    $("#kind").value = star.kind;
  };
  bindChips($("#sport"), v => { star.sport = v; star.shown = 20; star.days = {}; kinds(); draw(); });
  bindChips($("#sort"), v => { star.sort = v; star.shown = 20; star.days = {}; draw(); });
  $("#kind").onchange = e => { star.kind = e.target.value; star.shown = 20; star.days = {}; draw(); };
  bindBets($("#out"), items, own);
  kinds(); draw();
}

/* ---------- Topliste ---------- */
const best = {sort: "", units: "0", priced: false, sport: "", days: "14", who: "", conf: "", only: localStorage.getItem("kun-ja") === "1"};
async function toplist() {
  const {d, own, books, items} = await ranked();
  const versusOdds = (p, odds, fair, from, all, q, nb) => { if (!odds) return `<span class="bm small muted">Bookmakerodds: ikke tilgængelig</span>`;
    const list = all?.length > 1 ? `<span class="all">${all.map(x => `${esc(x.book)} ${num(x.odds, 2)}`).join(" · ")}</span>` : "", cell = (k, v) => `<span><small>${esc(k)}</small><b>${v}</b></span>`;
    if (q) return `<span class="bm small">${cell(from, num(odds, 2))}${cell("Markedets chance", pct(q.chance, 1))}${cell("Skal ramme", pct(1 / odds, 1))}${cell("Værdi mod markedet", signed(q.chance * odds - 1, "%"))}${list}</span>`;
    const ev = p * odds - 1;
    return `<span class="bm small"><span><small>${esc(from)}</small><b>${num(odds, 2)}</b></span><span><small>${fair ? "Bookmakers chance" : "Inkl. margin"}</small><b>${pct(fair || 1 / odds)}</b></span><span><small>Forskel</small><b>${signed(p - (fair || 1 / odds), "pp")}</b></span><span><small>${nb ? "Værdi mod andre bookmakere" : "Værdi ifølge modellen"}</small><b>${signed(ev, "%")}</b></span>${list}</span>`; };
  const notes = (line, market) => PROPS.includes(market) ? `<span class="foot small muted">Gælder, hvis spilleren kommer på banen.${market === "kort" ? " Gult eller rødt kort." : ""}</span>` : line != null && line % 1 === 0 ? `<span class="foot small muted">Ender det præcis på grænsen, får du indsatsen retur. Procenten gælder, når det ikke sker.</span>` : "";
  app.innerHTML = `<h1>Topliste</h1><p class="sub">Alle udfald de næste ${d.days} dage efter chance.${d.day ? ` Beregnet ${day(d.day)}.` : ""}${books.size ? ` Odds hentet ${stamp(books.updated)}.` : ""} <a href="#/forslag">Se kun de bedste</a> eller <a href="#/historik">tidligere forslag</a></p>
  <div id="sport">${chips("Sport", SPORTS, best.sport)}</div>
  <div id="sort">${chips("Sortér", {"": "Højeste chance", units: "Flest units"}, best.sort)}</div>
  <label class="switch"><input type="checkbox" id="only"${best.only ? " checked" : ""}><span>Skjul udfald med "ikke" og "under"</span></label>
  <label class="switch"><input type="checkbox" id="priced"${best.priced ? " checked" : ""}><span>Vis kun udfald med bookmakerodds</span></label>
  <details class="filter"${best.who || best.conf || best.days !== "14" || best.units !== "0" ? " open" : ""}><summary>Flere filtre</summary><div class="fields">
    <label>Periode<select id="days"><option value="0">I dag</option><option value="2">3 dage</option><option value="6">7 dage</option><option value="14">14 dage</option></select></label>
    <label>Type<select id="who"><option value="">Alle</option><option value="hold">Kampe og hold</option><option value="spiller">Spillere og ryttere</option><option value="maal">Målscorere</option><option value="kort">Kort</option><option value="assist">Assists</option></select></label>
    <label>Konfidens<select id="conf"><option value="">Alle</option><option value="middel">Mindst middel</option><option value="høj">Kun høj</option></select></label>
    <label>Units<select id="least"><option value="0">Alle</option><option value="1">Kun med værdi</option><option value="2">Mindst 2</option><option value="3">Mindst 3</option><option value="4">Mindst 4</option><option value="5">Kun 5</option></select></label>
    <label>Kroner pr. unit<input id="stake" inputmode="decimal" size="6" value="${String(stake()).replace(".", ",")}"></label></div></details>
  <div id="out"></div>${fold("Sådan læser du listen", `<p><strong>Units</strong> er indsatsen fra 1 til 5. 1 unit er det beløb, du vælger under "Flere filtre", og bør højst være 1 % af det, du har sat af til spil. Units viser, om Oddset, Unibet eller Bet25 betaler mere end det brede marked. Markedets chance er regnet uden margin ud fra Pinnacle og mindst to andre bookmakere eller børser. Er de uenige, gælder den laveste chance. Jo større værdi og jo lavere odds, jo flere units (en halv Kelly-indsats). "Intet spil" betyder, at værdien er under 1 %, mistænkeligt høj eller ikke kan beregnes. Det gælder de fleste udfald. 5 kræver mindst 6 bookmakere.</p><p>Modellens procent giver ikke units, fordi modellen ikke har slået bookmakerne i test. Tryk på "Spillet", når du har placeret et spil hos en bookmaker. Så følger appen det under <a href="#/mine-spil">Mine spil</a>. Brug procenten som et ekstra blik på kampen. Odds hentes cirka hver time og kan have ændret sig, så tjek altid, at du kan få mindst det viste odds. Metoden er ny og ikke bevist. Se resultaterne under <a href="#/historik">Historik</a>.</p><p>En høj procent betyder, at udfaldet er sandsynligt, ikke at det er et godt spil. "Fair odds" er modellens egne: 1 delt med chancen. Først når bookmakeren giver mere, er der værdi ifølge modellen.</p><p>Bookmakernes odds vises, når kilderne har dem: Oddset (Danske Spil) og Unibets internationale udgave via PropLine og ellers nflverse til NFL, som ikke oplyser bookmakeren. Superligaen og cykling er ikke med. De højeste odds står først. Odds kan have ændret sig, så tjek dem hos bookmakeren. "Bookmakers chance" er regnet uden margin og er et gennemsnit, når der er flere, og "Forskel" er modellens chance minus den. "Værdi mod markedet" er det gennemsnitlige afkast, hvis markedet har ret, og "Værdi ifølge modellen" er det, hvis modellen har ret. Til andre udfald kan du indtaste odds på kampens side og gemme udfaldet; så vises de her som "Dine odds".</p><p>I test har bookmakeren ramt bedre end modellen i NFL. En stor forskel skyldes derfor oftere, at modellen mangler viden, end at oddsene er gode.</p><p>NBA-spillere vurderes ud fra andre bookmakere, fordi appen ingen model har for dem. Det samme gælder kampe i ligaer, der kun er med for oddsene. Modellen kender ikke skader i NBA og fodbold og ved ikke, om en målscorer er på holdet. Kort og assists gælder kun, hvis spilleren kommer på banen. Unibet har odds på assists i Premier League, LaLiga, Serie A og Bundesliga og på kort i Premier League. De viser altid "Intet spil", fordi bookmakerne kun sætter odds på "ja", så markedets chance ikke kan beregnes uden margin. De spil er som regel dyre: I Premier League svarede Unibets odds 29. december 2026 til 7,6 kort og 3,6 assists pr. kamp, mens der i sæsonen er kommet 4,2 og 1,9. De øverste udfald rammer derfor typisk lidt sjældnere, end procenten siger. Spillerlinjer ligger tæt på modellens forventning; andre grænser vælger du på kampens side.</p>`)}${await sourceLine("nflverse", "openfootball", "openligadb", "wikipedia", "wikidata", "propline")}`;
  $("#days").value = best.days; $("#who").value = best.who; $("#conf").value = best.conf; $("#least").value = best.units;
  let shown = 50;
  const draw = () => {
    const until = plus(+best.days), rows = items.filter(i => {
      const [id, subject, market, , sel, , , , , c, odds] = i, m = d.matches[id];
      return i.u.n >= +best.units && (!best.priced || odds) && (!best.sport || m.sport === best.sport) && localDay(m) <= until && (!best.only || !["under", "nej"].includes(sel))
        && (!best.who || (["maal", ...PROPS].includes(best.who) ? market === best.who : (subject === "hold") === (best.who === "hold"))) && (!best.conf || c === "høj" || c === best.conf)
        && !(m.kickoff_utc && new Date(m.kickoff_utc) <= new Date());
    });
    if (best.sort) rows.sort((a, b) => b.u.n - a.u.n || b.u.k - a.u.k || b[6] - a[6]);
    $("#out").innerHTML = rows.length ? `<p class="muted small" role="status">${num(rows.length)} udfald, heraf ${num(rows.filter(r => r[10]).length)} med bookmakerodds</p><ol class="rank">${rows.slice(0, shown).map(([id, subject, market, line, sel, text, p, lo, hi, c, odds, fair, from, all], i) => { const m = d.matches[id];
      return `<li><a href="${esc([url("kamp", id), subject, market, line ?? ""].map((x, n) => n ? encodeURIComponent(x) : x).join("/"))}"><span class="no">${num(i + 1)}</span><span class="t"><strong>${esc(text)}</strong><span class="muted small">${m.away ? `${esc(versus(m))}<br>` : `${esc(m.home)}<br>`}${esc(m.league)}, ${nice(localDay(m)).toLowerCase()}${kick(m) ? ` kl. ${kick(m)}` : ""}</span></span>
        <span class="p"><b>${top(p)}</b><span class="muted small">fair odds ${num(1 / p, 2)}</span></span><span class="meter" aria-hidden="true"><i style="width:${p * 100}%"></i></span>${unitLine(rows[i].u)}${versusOdds(p, odds, fair, from, all, rows[i].q, noModel(subject, m.league))}<span class="foot small muted">Usikkerhed ${top(lo)} til ${top(hi)}${conf(c)}</span>${notes(line, market)}</a><div class="play">${playedLine(played(own.items, id, subject, market, line, sel))}<button type="button" data-bet="${items.indexOf(rows[i])}" aria-label="Spillet: ${esc(text)}">Spillet</button><div class="betbox"></div></div></li>`; }).join("")}</ol>
      ${rows.length > shown ? `<button id="more" class="wide-btn">Vis 50 mere</button>` : ""}` : `<section class="empty"><p>${d.items.length ? "Ingen udfald passer til filtrene." : "Der er ingen beregnede udfald lige nu."}</p><p class="muted">${+best.units ? "Det er normalt, at der ikke er spil med værdi. Odds opdateres cirka hver time." : best.priced ? "Kilderne har ingen bookmakerodds til disse udfald lige nu. Du kan indtaste odds på kampens side og gemme udfaldet. Så kommer sammenligningen med her." : best.sport === "cykling" ? "Cykelløb kommer med, når startlisten er offentliggjort, typisk få dage før start." : "Prøv en længere periode eller en anden sport."}</p></section>`;
    if ($("#more")) $("#more").onclick = () => { shown += 50; draw(); };
  };
  bindBets($("#out"), items, own);
  const set = k => v => { best[k] = v; shown = 50; draw(); };
  bindChips($("#sport"), set("sport"));
  bindChips($("#sort"), set("sort"));
  $("#least").onchange = e => set("units")(e.target.value);
  $("#stake").onchange = e => { const v = dec(e.target.value); if (v > 0 && v <= 1e5) localStorage.setItem("unit", v); e.target.value = String(stake()).replace(".", ","); draw(); };
  $("#days").onchange = e => set("days")(e.target.value);
  $("#who").onchange = e => set("who")(e.target.value);
  $("#conf").onchange = e => set("conf")(e.target.value);
  $("#priced").onchange = e => set("priced")(e.target.checked);
  $("#only").onchange = e => { localStorage.setItem("kun-ja", e.target.checked ? "1" : "0"); set("only")(e.target.checked); };
  draw();
}
/* ---------- Historik ---------- */
const money = u => { const v = Math.round(u * stake() * 100) / 100, z = Math.abs(v) < .005; return `${z ? "" : v > 0 ? "+" : "−"}${num(Math.abs(v), v % 1 ? 2 : 0)} kr.`; };
const past = {show: "", shown: 40};
/* Slutodds: det tidligste tegn på, om forslagene er gode. */
function closing(rows) {
  const c = rows[0], verdict = c.lo == null ? `${c.games ? `Kun ${num(c.games)} ${c.games === 1 ? "kamp" : "kampe"} er målt. ` : "Ingen kamp er målt endnu. "}Der skal mindst 30 til, før tallene siger noget.` : c.lo > 0 ? "Forslagene slår slutodds med god sikkerhed. Det er et godt tegn, men ingen garanti for gevinst." : c.hi < 0 ? "Forslagene klarer sig dårligere end slutodds. Det tyder på, at metoden ikke giver gevinst." : "Det er endnu ikke sikkert, om forslagene slår slutodds.";
  return `<section id="close"><h2>Slår forslagene slutodds?</h2><p class="note">${verdict}</p>
    ${table(["", "Målt", "Værdi", "Bedre"], rows.map(r => [esc(r.name), `${num(r.n)} af ${num(r.begun)}`, r.n ? signed(r.mean, "%") : "–", r.n ? pct(r.beat) : "–"]))}
    ${fold("Hvad betyder det?", `<p>Lige før kampstart er Pinnacles odds markedets bedste bud på den sande chance. Appen regner forslagets værdi igen med den chance. Er værdien stadig over 0, fik du et bedre odds end det, markedet endte på.</p><p>Det viser sig langt hurtigere end gevinst og tab, som kræver flere hundrede spil.</p><p>Odds hentes cirka hver time. Kun målinger fra de sidste 3 timer før kampstart tæller. Et forslag kan mangle en måling, hvis Pinnacle har flyttet grænsen. "Målt" viser hvor mange af de begyndte kampes forslag, der har en. Modellen er enig, når dens egen chance også gav værdi, da forslaget opstod. Det ændrer ikke units. "Bedre" er andelen, der fik højere odds end slutodds svarer til.</p>`)}</section>`;
}
const closeLine = i => i.close != null ? ` Slutodds gav en chance på ${pct(i.close_p, 1)}, altså ${signed(i.close, "%")} værdi.` : i.close_p && i.status === "afventer" && i.start > new Date().toISOString() ? ` Pinnacles chance er nu ${pct(i.close_p, 1)}.` : i.start && i.start <= new Date().toISOString() ? " Slutodds er ikke tilgængelige." : "";
async function historyPage() {
  const d = await api("history"), t = d.total, src = await sourceLine("propline", "nflverse", "openfootball", "openligadb", "wikipedia"), roi = x => x.staked ? signed(x.profit / x.staked, "%") : "–";
  const rows = {"": "Alle", afventer: "Afventer", afgjort: "Afgjorte"};
  app.innerHTML = `<h1>Historik</h1><p class="sub">Appen gemmer selv alle udfald med mindst ${d.least} ${d.least === 1 ? "unit" : "units"} som forslag og henter resultatet. Odds og units er låst fra første gang, forslaget kom frem.${d.old ? ` Tallene gælder den nye metode, som sammenligner bookmakere. ${num(d.old)} forslag fra den gamle metode, hvor modellen gav units, er mærket og tælles for sig.` : ""}</p>
  <section><dl class="stats">${[["Hitrate", t.settled ? pct(t.hits / t.settled) : "–", t.settled ? `${num(t.hits)} af ${num(t.settled)}. ${pct(t.need)} giver nul` : "Ingen afgjort endnu"],
    ["Resultat", t.settled ? money(t.profit) : "–", `Ved ${num(stake(), stake() % 1 ? 2 : 0)} kr. pr. unit`], ["Afkast", roi(t), t.settled ? `Af ${money(t.staked).replace("+", "")} i indsats` : "Gevinst i forhold til indsats"], ["Afventer", num(d.items.filter(i => i.status === "afventer" && i.method === "marked").length), `Af ${num(t.saved)} forslag i alt`]]
    .map(([k, v, s]) => `<div><dt>${k}</dt><dd><b>${v}</b><small>${s}</small></dd></div>`).join("")}</dl>
  ${t.settled < 200 ? `<p class="note" style="margin-top:14px">${t.settled ? `Kun ${num(t.settled)} forslag er afgjort. ` : ""}Tallene siger først noget sikkert efter mindst 200 afgjorte forslag. Før det kan held og uheld fylde det meste.</p>` : ""}</section>
  ${d.items.length ? fold("Fordelt på units, sport og type", d.groups.map(g => `<h3>${esc(g.title)}</h3>${table(["", "Forslag", "Afgjort", "Hitrate", "Giver nul", "Resultat", "Afkast"], g.rows.map(r => [esc(r.name), num(r.saved), num(r.settled), r.settled ? pct(r.hits / r.settled) : "–", r.settled ? pct(r.need) : "–", r.settled ? money(r.profit) : "–", roi(r)]))}`).join("")
    + `<p class="small muted">"Giver nul" er den hitrate, der skulle til for hverken at vinde eller tabe til de gemte odds.</p>`) : ""}
  ${closing(d.close)}
  <div id="which">${chips("Vis", rows, past.show)}</div><div id="tips"></div>
  <p class="small muted">Gevinst og tab er beregnet, som om du havde spillet alle forslag. Der gemmes højst ét forslag pr. marked i en kamp. Ved annullering går indsatsen retur. Tallene er estimater og ikke garantier. Spil er for personer over 18 år.</p>${src}`;
  const draw = () => {
    const list = d.items.filter(i => !past.show || (past.show === "afventer") === (i.status === "afventer"));
    const wait = list.filter(i => i.status === "afventer").reverse();  // næste kamp først, derefter de nyeste resultater
    list.splice(0, list.length, ...wait, ...list.filter(i => i.status !== "afventer"));
    const res = i => i.status === "afventer" ? "Afventer" : i.status === "annulleret" ? `Annulleret (${esc(i.actual)}), 0 kr.` : `${i.status === "ramt" ? "Ramt" : "Ikke ramt"} (${esc(i.actual)}), ${money(i.units * (i.status === "ramt" ? i.odds - 1 : -1))}`;
    $("#tips").innerHTML = list.length ? `<div class="cards">${list.slice(0, past.shown).map(i => `<section class="card"><div class="row"><div><strong>${esc(i.text)}</strong><div class="small">${link("kamp", i.match_id, versus(i))}<span class="muted">, ${esc(i.league)}, ${day(localDay(i))}</span></div></div><b class="pbig">${pct(i.p)}</b></div>
      <p class="small muted">${i.units} ${i.units === 1 ? "unit" : "units"} (${num(i.units * stake(), stake() % 1 ? 2 : 0)} kr.) til odds ${num(i.odds, 2)} hos ${esc(i.book)}, gemt ${stamp(i.created_at)}.${i.method === "model" ? " Gammel metode." : ""}${Math.abs(i.last_odds - i.odds) > .004 ? ` Senest hentede odds: ${num(i.last_odds, 2)}.` : ""}${closeLine(i)}${i.agree == null ? "" : ` Modellen var ${i.agree ? "enig" : "uenig"} (${pct(i.model_p, 1)}).`}</p>
      <span class="state ${{ramt: "hit", "ikke ramt": "miss"}[i.status] || ""}">${res(i)}</span></section>`).join("")}</div>${list.length > past.shown ? `<button id="more" class="wide-btn">Vis flere</button>` : ""}`
      : `<section class="empty"><p>${d.items.length ? "Ingen forslag her endnu." : "Der er ingen forslag endnu."}</p><p class="muted">Nye forslag gemmes automatisk, når appen opdaterer.</p></section>`;
    if ($("#more")) $("#more").onclick = () => { past.shown += 40; draw(); };
  };
  bindChips($("#which"), v => { past.show = v; past.shown = 40; draw(); });
  draw();
}
async function more() {
  const bad = (await upkeep(await api("status"))).filter(c => !c.ok).length;
  app.innerHTML = `<h1>Mere</h1><section class="list menu">
    <a class="fix two" href="#/guide"><span class="t"><span>Sådan bruger du appen</span><span class="muted small">Din plan til og med 10. marts 2027</span></span><span class="go" aria-hidden="true">›</span></a>
    <a class="fix two" href="#/kilder"><span class="t"><span>Status og kilder</span><span class="muted small">${bad ? `⚠ ${bad === 1 ? "Én ting kræver" : `${bad} ting kræver`} din opmærksomhed` : "Alt er i orden"}</span></span><span class="go" aria-hidden="true">›</span></a>
    <a class="fix two" href="#/nytaarstale"><span class="t"><span>Kongens nytårstale</span><span class="muted small">Hvilke ord og temaer nævner kongen?</span></span><span class="go" aria-hidden="true">›</span></a>
    ${WEB ? `<a class="fix two" href="#/alarm"><span class="t"><span>Alarm</span><span class="muted small">Få besked på telefonen, når der er et forslag</span></span><span class="go" aria-hidden="true">›</span></a>` : ""}
    <a class="fix two" href="#/favoritter"><span class="t"><span>Favoritter</span><span class="muted small">Dine hold og spillere</span></span><span class="go" aria-hidden="true">›</span></a>
    <a class="fix two" href="#/mine-spil"><span class="t"><span>Mine spil</span><span class="muted small">Spil, du selv har markeret som spillet, med gevinst eller tab</span></span><span class="go" aria-hidden="true">›</span></a>
    <a class="fix two" href="#/historik"><span class="t"><span>Historik</span><span class="muted small">Appens forslag med resultat, hitrate og gevinst eller tab</span></span><span class="go" aria-hidden="true">›</span></a>
    <a class="fix two" href="#/model"><span class="t"><span>Modelkvalitet</span><span class="muted small">Se, hvor godt modellen har ramt i test og i praksis</span></span><span class="go" aria-hidden="true">›</span></a>
    ${WEB ? `<a class="fix two" href="#/min-liste"><span class="t"><span>Sikkerhedskopi</span><span class="muted small">Gem eller indlæs din liste og dine favoritter</span></span><span class="go" aria-hidden="true">›</span></a>` : ""}</section>`;
}

/* ---------- Alarm ---------- */
// Koden indeholder telefonens private nøgle. Den vises én gang og gemmes ikke her, kun dens fingeraftryk.
const b64 = b => btoa(String.fromCharCode(...new Uint8Array(b))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
const mark = async code => [...new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(code)))].map(x => x.toString(16).padStart(2, "0")).join("").slice(0, 16);
const standing = p => p.then(r => r.pushManager.getSubscription()).catch(() => null);
async function alarmState() {
  const code = JSON.parse(localStorage.getItem("alarm") || "null");
  if (!code) return {};
  const [site, sub] = await Promise.all([fetch("data/start.json", {cache: "no-cache"}).then(r => r.json()).catch(() => null), "PushManager" in window ? standing(navigator.serviceWorker.ready) : null]), got = site?.alarm;
  const least = `mindst ${code.min} ${code.min === 1 ? "unit" : "units"}`, state = (ok, text) => ({code, got, ok, text});
  if (Notification.permission !== "granted" || !sub) return state(false, "Telefonen tager ikke længere imod beskeder. Lav en ny kode.");
  if (!site) return state(true, "Status er ikke tilgængelig uden net.");
  if (!got || got.id !== code.id && got.ok) return state(false, "Venter på, at koden bliver gemt på GitHub, og at appen opdateres.");
  return got.id === code.id && got.ok ? state(true, `Alarmen er slået til ved ${least}.`) : state(false, "Koden på GitHub kan ikke læses. Lav en ny, og kopiér den hele.");
}
async function makeCode(min) {
  if (await Notification.requestPermission() !== "granted") throw new Error("Telefonen har ikke givet lov til beskeder. Slå dem til for appen i telefonens indstillinger, og prøv igen.");
  const reg = await navigator.serviceWorker.ready, old = await reg.pushManager.getSubscription();
  if (old) await old.unsubscribe();
  const key = await crypto.subtle.generateKey({name: "ECDSA", namedCurve: "P-256"}, true, ["sign"]);
  const sub = await reg.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: new Uint8Array(await crypto.subtle.exportKey("raw", key.publicKey))});
  const code = b64(new TextEncoder().encode(JSON.stringify({min, endpoint: sub.endpoint, p256dh: b64(sub.getKey("p256dh")), auth: b64(sub.getKey("auth")), d: (await crypto.subtle.exportKey("jwk", key.privateKey)).d})));
  localStorage.setItem("alarm", JSON.stringify({id: await mark(code), min}));
  return code;
}
async function alarmPage() {
  const intro = `<h1>Alarm</h1><p class="sub">Få besked på telefonen, når der er et forslag med units. Appen behøver ikke at være åben.</p>`;
  if (!WEB) { app.innerHTML = `${intro}<section class="empty"><p>Alarmen findes kun i telefonudgaven.</p></section>`; return; }
  if (!("PushManager" in window && "Notification" in window && "serviceWorker" in navigator)) {
    app.innerHTML = `${intro}<section><h2>Åbn appen fra hjemmeskærmen</h2><p>På iPhone virker beskeder kun, når appen ligger på hjemmeskærmen, og telefonen har iOS 16.4 eller nyere.</p><ol><li>Åbn siden i Safari.</li><li>Tryk på Del og derefter Føj til hjemmeskærm.</li><li>Åbn appen fra det nye ikon, og gå til Mere og Alarm.</li></ol></section>`; return; }
  const s = await alarmState(), project = (await engine.start)?.project?.url, secrets = `${project}/settings/secrets/actions`;
  app.innerHTML = `${intro}${s.code ? `<div class="note"><p><strong>${s.ok ? "" : "Ikke klar: "}${s.text}</strong></p></div>` : ""}
  <section><h2>${s.code ? "Lav en ny kode" : "Slå alarmen til"}</h2><div class="fields"><label>Giv besked ved<select id="min">${[1, 2, 3, 4, 5].map(n => `<option value="${n}">${n === 5 ? "Kun 5 units" : `Mindst ${n} ${n === 1 ? "unit" : "units"}`}</option>`).join("")}</select></label></div>
    <p class="small muted">De fleste forslag er på 1 unit. Vælger du mindst 3, kan der gå længe mellem beskederne.${s.code ? " Vil du ændre grænsen, skal du lave en ny kode og gemme den på GitHub igen. Den gamle holder op med at virke med det samme." : ""}</p>
    <p><button id="make">${s.code ? "Lav ny kode" : "Lav min kode"}</button></p><div id="code" role="status"></div></section>
  ${s.code ? `<section><h2>Prøv eller slå fra</h2><p>Prøven viser kun, om telefonen må vise beskeder. Den første rigtige besked hedder "Alarmen er slået til" og kommer fra GitHub.</p><p><button id="try">Vis en prøve</button> <button id="off">Slå alarmen fra</button></p><p id="said" role="status"></p></section>` : ""}
  ${fold("Sådan virker alarmen", `<p>GitHub henter odds cirka hver time, men kan være forsinket. Beskeden sendes, når appen er opdateret, så forslaget ligger klar under Forslag.</p>
    <p>Du får én besked pr. kamp. Du får kun en til, hvis kampens bedste forslag får flere units. Er telefonen slukket i over 2 timer, bliver beskeden ikke leveret, fordi oddset kan være forældet.</p>
    <p>Beskeden går gennem telefonens egen beskedtjeneste, fx Apples, og er krypteret, så kun din telefon kan læse den. Koden indeholder nøglen til at sende dig beskeder. Den findes kun på din telefon, indtil du gemmer den som en hemmelighed på GitHub. Del den ikke med andre.</p>
    <p>Vil du have ro om natten, så brug telefonens egen indstilling, fx Forstyr ikke.</p>`)}
  <p class="small muted">Et forslag er et estimat og ikke en garanti. Tjek altid oddset, før du spiller. Du behøver ikke at spille, fordi du får en besked. Spil er for personer over 18 år.</p>`;
  $("#min").value = s.code?.min || 1;
  $("#make").onclick = async () => {
    const box = $("#code"); $("#make").disabled = true; box.innerHTML = `<p class="muted">Laver koden…</p>`;
    try {
      const code = await makeCode(+$("#min").value), again = s.got;
      box.innerHTML = `<ol><li><p>Kopiér koden. Den vises kun nu.</p><p><textarea id="secret" readonly rows="3" aria-label="Din kode">${code}</textarea></p><p><button id="copy">Kopiér koden</button></p></li>
        <li><p>${project ? `<a href="${esc(again ? `${secrets}/ALARM` : `${secrets}/new`)}" target="_blank" rel="noreferrer">Åbn siden på GitHub</a>, og log ind, hvis du bliver bedt om det.` : "Åbn appens projekt på GitHub, og gå til Settings, Secrets and variables, Actions."}</p></li>
        <li><p>${again ? "" : `Skriv <strong>ALARM</strong> i feltet Name. `}Sæt koden ind i feltet ${again ? "Value" : "Secret"}, og tryk på <strong>${again ? "Update secret" : "Add secret"}</strong>.</p></li>
        <li><p>Vent på beskeden "Alarmen er slået til". Den kommer ved næste opdatering, typisk inden for 1-2 timer.${project ? ` Vil du ikke vente, så <a href="${esc(project)}/actions/workflows/opdater.yml" target="_blank" rel="noreferrer">åbn opdateringen</a>, og tryk på Run workflow.` : ""}</p></li></ol>`;
      $("#copy").onclick = async () => { try { await navigator.clipboard.writeText(code); $("#copy").textContent = "Kopieret"; } catch { $("#secret").focus(); $("#secret").select(); $("#copy").textContent = "Markeret. Vælg Kopiér"; } };
    } catch (e) { box.innerHTML = `<p>${esc(e.message)}</p>`; }
    $("#make").disabled = false;
  };
  if (s.code) {
    $("#try").onclick = async () => { try { await (await navigator.serviceWorker.ready).showNotification("Prøve fra Sportsanalytikeren", {body: "Telefonen må vise beskeder.", icon: "static/icon-192.png", tag: "prøve"}); $("#said").textContent = "Prøven er sendt. Ser du den ikke, så tjek beskeder for appen i telefonens indstillinger."; } catch { $("#said").textContent = "Telefonen kan ikke vise beskeder. Slå dem til i telefonens indstillinger."; } };
    $("#off").onclick = async () => { const sub = await standing(navigator.serviceWorker.ready); await sub?.unsubscribe(); localStorage.removeItem("alarm"); await alarmPage(); app.querySelector(".sub").insertAdjacentHTML("afterend", `<div class="note"><p>Alarmen er slået fra. Du kan også <a href="${esc(secrets)}" target="_blank" rel="noreferrer">slette ALARM på GitHub</a>.</p></div>`); };
  }
}

/* ---------- Kongens nytårstale ---------- */
const talk = {group: "", q: ""};
// Samme regnestykke som chance() i app/tale.py, uden skønnet over 2026.
const spoken = (counts, years) => { let a = .3, b = .7; years.forEach((y, n) => { const w = y >= 2024 ? 1 : .35; +counts[n] ? a += w : b += w; });
  const p = a / (a + b), sd = Math.sqrt(a * b / (a + b) ** 2 / (a + b + 1)), cut = x => Math.min(.97, Math.max(.02, x)); return [cut(p), cut(p - 1.28 * sd), cut(p + 1.28 * sd)]; };
async function speech() {
  const d = await fetch("static/tale.json", {cache: "no-cache"}).then(r => r.json()), years = d.speeches.map(s => s.year), over = Date.now() >= +new Date(d.start);
  const mine = JSON.parse(localStorage.getItem("tale") || "{}"), groups = [...new Set(d.items.map(i => i.group))];
  const past = i => { const all = Object.keys(i.counts), hit = all.filter(y => i.counts[y]), of = `${all.length}${all.length < years.length ? " af kongens egne" : ""} taler`; return !hit.length ? `Ikke nævnt i ${of}` : `Nævnt i ${hit.length === all.length ? `alle ${of}` : `${hit.length} af ${of}: ${hit.join(", ")}`}`; };
  const worth = i => { const o = parseFloat(String(mine[i.text] ?? "").replace(",", ".")); return o > 1 ? `Værdi ifølge skønnet: <b>${signed(i.p * o - 1, "%")}</b>. ${i.p * o > 1.15 ? "Så stor en forskel betyder som regel, at skønnet er forkert, ikke at oddset er godt." : i.lo * o > 1 ? "Der er også værdi i den lave ende af usikkerheden." : i.p * o > 1 ? "I den lave ende af usikkerheden er der ingen værdi." : "Ingen værdi."}` : ""; };
  app.innerHTML = `<h1>Kongens nytårstale</h1><p class="sub">${over ? "Talen er holdt. Skønnene er fra før talen." : `Talen begynder ${nice(new Date(d.start).toLocaleDateString("sv-SE")).toLowerCase()} kl. ${kick({kickoff_utc: d.start})}.`} Beregnet ${stamp(d.made)}.</p>
  <div class="note"><p><strong>Kun for sjov.</strong> Kong Frederik har kun holdt ${num(years.filter(y => y >= 2024).length)} nytårstaler, så tallene er meget usikre. ${d.trial ? `I en prøve på dem ramte metoden kun ${num(d.trial.right / d.trial.n * 100, 0)} %.` : ""} De giver ikke units, og appen anbefaler ikke at spille på dem.</p></div>
  <label class="find">Søg efter et ord<input type="search" id="word" autocomplete="off" autocapitalize="off" placeholder="fx klima eller soldat" value="${esc(talk.q)}"></label><div id="found" role="status"></div>
  <div id="group">${chips("Vis", {"": "Alle", ...Object.fromEntries(groups.map(g => [g, g]))}, talk.group)}</div><div id="out"></div>
  ${d.outline.length ? `<section><h2>Bud på talens opbygning</h2><p class="small muted">Et skøn ud fra de tidligere taler og året 2026. Det er ikke kongens ord.</p><ol>${d.outline.map(s => `<li>${esc(s)}</li>`).join("")}</ol></section>` : ""}
  ${d.style.length ? `<section><h2>Sådan plejer talen at være</h2><ul>${d.style.map(s => `<li>${esc(s)}</li>`).join("")}</ul></section>` : ""}
  ${fold("Sådan er det beregnet", `<p>Appen har talt ordene i ${years.length} tidligere nytårstaler. Kong Frederiks tæller næsten tre gange så meget som dronning Margrethes.</p><p>Derefter er chancen flyttet op eller ned efter, hvad der har fyldt i 2026. Den del er et skøn og ikke målt. Ved hvert ord kan du se, hvad optællingen alene siger.</p>
    ${d.trial ? `<p>Optællingen er prøvet på kongens egne taler, med kun de tidligere som grundlag. Den ramte rigtigt i ${num(d.trial.right)} af ${num(d.trial.n)} tilfælde. Det er kun lidt bedre end plat eller krone, og ordene er endda valgt med kendskab til talerne.</p>` : ""}
    <p>Bøjninger og sammensatte ord tæller med, fx "Grønlands" og "grønlandske". Søgningen finder alle ord, der begynder med det, du skriver, og kan derfor også ramme andre ord. Bookmakerne kan have andre regler, så læs dem, før du spiller.</p>`)}
  <section><h2>Kilder</h2><p class="small">${d.speeches.map(s => `<a href="${esc(s.url)}" rel="noreferrer">${s.year}</a> (${num(s.words)} ord)`).join(", ")}</p></section>
  <p class="small muted">Tallene er estimater og ikke garantier. Spil er for personer over 18 år.</p>`;
  const parts = s => s.toLowerCase().split(/[^\p{L}-]+/u).filter(Boolean);
  const fits = i => { const q = parts(talk.q), t = parts(i.text).filter(w => !["eller", "min", "kong", "prins", "prinsesse", "dronning"].includes(w) || q.includes(w)); return q.every(x => t.some(w => w.startsWith(x) || (w.length > 3 && x.startsWith(w)))); };
  const lookup = listed => {
    const q = parts(talk.q);
    if (!q.length || q.join("").length < 2) return "";
    if (q.length > 1) return listed ? "" : `<p>Udtrykket er ikke på listen. Søg på ét ord ad gangen for at se, om det er brugt før.</p>`;
    const forms = Object.keys(d.words).filter(w => w.startsWith(q[0])), sums = years.map((_, n) => forms.reduce((s, w) => s + +d.words[w][n], 0)), hit = years.filter((_, n) => sums[n]), [p, lo, hi] = spoken(sums, years);
    return `<p><strong>${hit.length ? `Ord, der begynder med "${esc(q[0])}", er brugt i ${hit.length} af ${years.length} taler.` : `Ingen af de ${years.length} taler har ord, der begynder med "${esc(q[0])}".`}</strong></p>
      ${hit.length ? `<p class="small">${years.map((y, n) => sums[n] ? `${y}: ${num(sums[n])}` : "").filter(Boolean).join(", ")}</p><p class="small muted">Fundet: ${forms.slice(0, 12).map(esc).join(", ")}${forms.length > 12 ? ` og ${num(forms.length - 12)} andre` : ""}</p>` : ""}
      ${listed ? "" : over ? "" : `<p class="small">Optællingen alene giver ${pct(p)}, fair odds ${num(1 / p, 2)}. Usikkerhed ${pct(lo)} til ${pct(hi)}. Den ved intet om 2026.</p>`}`; };
  const draw = () => { const rows = d.items.filter(i => (talk.q.trim() ? fits(i) : !talk.group || i.group === talk.group)), text = lookup(rows.length);
    $("#group").hidden = !!talk.q.trim(); $("#found").innerHTML = text ? `<section>${text}</section>` : "";
    $("#out").innerHTML = !rows.length ? "" : `<ol class="rank">${rows.map((i, n) => `<li><div class="word"><span class="no">${n + 1}</span><span class="t"><strong>${esc(i.text)}</strong><span class="muted small">${past(i)}</span></span><span class="p"><b>${pct(i.p)}</b><span class="muted small">fair odds ${num(1 / i.p, 2)}</span></span>
      <span class="wide small">${i.why ? `${esc(i.why)}${i.url ? ` <a href="${esc(i.url)}" rel="noreferrer">Kilde</a>` : ""} ` : ""}<span class="muted">${i.step ? `Optællingen alene: ${pct(i.base)}. ` : ""}Usikkerhed ${pct(i.lo)} til ${pct(i.hi)}.</span></span>
      ${over ? "" : `<label class="wide small">Dit odds<input inputmode="decimal" size="6" data-word="${esc(i.text)}" value="${esc(mine[i.text] ?? "")}"></label><span class="wide small" role="status">${worth(i)}</span>`}</div></li>`).join("")}</ol>`;
    $("#out").querySelectorAll("[data-word]").forEach(x => x.oninput = () => { mine[x.dataset.word] = x.value; localStorage.setItem("tale", JSON.stringify(mine)); x.closest(".word").querySelector("[role=status]").innerHTML = worth(d.items.find(i => i.text === x.dataset.word)); }); };
  $("#word").oninput = e => { talk.q = e.target.value; draw(); };
  bindChips($("#group"), v => { talk.group = v; draw(); });
  draw();
}

/* ---------- Guide ---------- */
async function guide() {
  const {games} = (await api("history")).close[0], unit = `${num(stake(), stake() % 1 ? 2 : 0)} kr.`, points = (title, items) => `<section><h2>${title}</h2><ul>${items.map(i => `<li>${i}</li>`).join("")}</ul></section>`;
  app.innerHTML = `<h1>Sådan bruger du appen</h1><p class="sub">Planen gælder til og med 10. marts 2027. Formålet er at finde ud af, om forslagene holder, ikke at tjene penge.</p>
  <section><h2>Så langt er vi</h2><p><strong>${num(games)} af 100 kampe er målt mod slutodds.</strong></p><progress max="100" value="${Math.min(games, 100)}" aria-label="Målte kampe"></progress><p class="small muted">Appen måler selv, også når du ikke spiller. <a href="#/historik">Se resultatet</a></p></section>
  ${points("Før du starter", [`Vælg kroner pr. unit under <a href="#/topliste">Topliste</a> og "Flere filtre". Lige nu er 1 unit ${unit}`, "Sæt et beløb af, som du har råd til at tabe helt, fx 100 units. Fyld det ikke op undervejs.", "Du behøver ikke at spille. Appen samler de samme data uden dine penge."])}
  ${points("Når du vil spille", ['Åbn <a href="#/forslag">Forslag</a> højst 1-2 gange om dagen. Er listen tom, så spil ikke.', "Tag højst ét spil pr. kamp.", "Tjek skader og nyheder.", 'Find oddset hos din bookmaker. Er det lavere end "Spil kun til mindst", så lad være.', "Spil det beløb, der står ved units, og aldrig mere.", 'Tryk på "Spillet", og ret odds og beløb, hvis de var anderledes.'])}
  ${points("En gang om ugen", ['<a href="#/historik">Historik</a>: Se, om forslagene slår slutodds.', '<a href="#/kilder">Status og kilder</a>: Tjek, at alt er i orden.', '<a href="#/mine-spil">Mine spil</a>: Tjek, at dine spil er afgjort rigtigt.', ...(WEB ? ['<a href="#/min-liste">Sikkerhedskopi</a>: Gem en ny kopi.'] : [])])}
  ${points("Undgå", ["At sætte indsatsen op efter en god eller dårlig uge.", "At spille på noget, alene fordi det står højt på Topliste eller Spillere. Følg kun units.", 'At spille på udfald under "Mistænkeligt høje odds".', "At dømme appen på hitraten. Den svinger for meget på så få spil."])}
  <section><h2>10. marts: Hvad så?</h2><p>Se på værdien mod slutodds under <a href="#/historik">Historik</a>.</p><ul><li><strong>Over 2 %:</strong> Overvej næste skridt.</li><li><strong>0 til 2 %:</strong> Fortsæt på gratisudgaven, og saml mere.</li><li><strong>Under 0 %:</strong> Stop med at spille efter forslagene.</li><li><strong>Under 100 målte kampe:</strong> Vent med at konkludere.</li></ul>
  ${WEB ? `<p class="small muted">Midt i februar kan appen bede dig om at forny tidsplanen på GitHub. Følg da linket under <a href="#/kilder">Status og kilder</a>.</p>` : ""}</section>
  <p class="small muted">Tallene er estimater og ikke garantier. Spil er for personer over 18 år. Holder det op med at være sjovt, så tag en pause. Du finder hjælp hos StopSpillet og kan udelukke dig selv via ROFUS nederst på siden.</p>`;
}

/* ---------- Kamp ---------- */
const wdl = s => s.n ? `${s.v}-${s.u}-${s.t} <span class="muted">(${s.gf}:${s.ga})</span>` : NA;
const per = (s, k) => k === "g" ? (s.n ? `${num(s.gf / s.n, 1)} : ${num(s.ga / s.n, 1)}` : NA) : NA;
function formTable(fs, sport) {
  const goals = sport === "fodbold" ? "Mål" : "Point", f = fs[0];
  const rows = [["Seneste 5", ...fs.map(x => wdl(x.last5))], ["Seneste 10", ...fs.map(x => wdl(x.last10))], [`Sæson ${f.season}`, ...fs.map(x => wdl(x.current))], ["Hjemme", ...fs.map(x => wdl(x.home))], ["Ude", ...fs.map(x => wdl(x.away))],
    [`${goals} pr. kamp i sæsonen (for : imod)`, ...fs.map(x => per(x.current, "g"))],
    [`Til sammenligning: sæson ${f.previous}`, ...fs.map(x => wdl(x.last_season))]];
  return table(["Sejre-uafgjorte-nederlag (score)", ...fs.map(x => esc(x.team))], rows);
}
const place = r => r ? `nr. ${r}` : "uden placering";
async function race(d, preselect, market) {
  const m = d.match, src = await sourceLine(...d.sources), rider = r => link("spiller", r.id, r.name), when = m.date === d.end ? day(m.date) : `${day(m.date, {day: "numeric", month: "short"})} til ${day(d.end)}`;
  app.innerHTML = `<h1>${esc(m.home)}</h1><p class="sub">WorldTour ${esc(m.season)}. ${d.race_kind}. ${when}.</p>
  ${d.result.length ? `<section><h2>Resultat</h2>${table(["Nr.", "Rytter"], d.result.map(r => [r.rank, rider(r)]), 2)}</section>` : d.riders.length ? `<section id="calc"></section>
  <section><h2>Startliste med chancer</h2><p class="muted small">${d.field} ryttere. Vælg en procent for at vurdere markedet. Modellen kender ikke rutens profil, så vurdér selv, om løbet passer til rytteren.</p><div id="rows"></div></section>`
    : `<section><h2>Vurderinger er ikke tilgængelige</h2><p class="info">${esc(d.reason || "Løbet er begyndt, eller resultatet er ikke kommet endnu")}.</p></section>`}
  ${fold("Tidligere udgaver", `${d.previous.length ? table(["Nr.", ...d.previous.map(p => link("kamp", p.id, p.season))], [...Array(10)].map((_, i) => [i + 1, ...d.previous.map(p => { const r = p.top.find(r => r.rank === i + 1); return r ? rider(r) : "–"; })]), 9) : `<p>Ingen tidligere udgaver i databasen.</p>`}`)}${src}`;
  if (!$("#calc")) return;
  const el = $("#calc"), byName = [...d.riders].sort((a, b) => a.name.localeCompare(b.name, "da"));
  el.innerHTML = `<h2>Vurdér et udfald</h2><form><div class="fields"><label>Rytter<select id="subject">${byName.map(r => `<option value="${esc(r.id)}">${esc(r.name)}</option>`).join("")}</select></label>
    <label>Marked<select id="market">${Object.entries(d.markets).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join("")}</select></label>
    <label>Odds<input id="odds1" inputmode="decimal" size="8" placeholder="valgfri"></label></div></form><div id="res" aria-live="polite"></div>`;
  let seq = 0;
  const run = async () => {
    const mine = ++seq, o = dec($("#odds1").value), b = {match_id: m.id, subject: $("#subject").value, market: $("#market").value, odds: o ? [o, null] : null};
    let html, ev;
    try {
      if (Number.isNaN(o)) throw new Error("Skriv tal, fx 6,5");
      const e = await api("estimate", b);
      if (!e.unavailable) ev = e;
      html = e.unavailable ? `<p class="info">Vurdering ikke tilgængelig. ${esc(e.unavailable)}.</p>` : result(e, [], undefined, d.own);
    } catch (err) { html = `<p class="note">${esc(err.message)}</p>`; }
    if (mine !== seq || !$("#res")) return;
    $("#res").innerHTML = html;
    if (ev) bindSave(el, b, ev, [], new Map(), d.own);
  };
  const shown = n => {
    $("#rows").innerHTML = table(["Rytter", "Vinder", "Top 3", "Top 10", "Løb i databasen"], d.riders.slice(0, n).map(r => [rider(r), ...Object.keys(d.markets).map((k, i) => `<button class="linkbtn" data-p="${esc(r.id)}" data-m="${k}" aria-label="Vurdér ${esc(r.name)}, ${esc(d.markets[k])}">${chance(r.p[i])}</button>`), r.races]))
      + (n < d.riders.length ? `<button id="all">Vis alle ${d.riders.length} ryttere</button>` : "");
    if ($("#all")) $("#all").onclick = () => shown(999);
    $("#rows").querySelectorAll("[data-m]").forEach(b => b.onclick = () => { $("#subject").value = b.dataset.p; $("#market").value = b.dataset.m; $("#odds1").value = ""; run(); toCalc(); });
  };
  el.querySelector("form").onsubmit = e => { e.preventDefault(); run(); };
  $("#subject").onchange = $("#market").onchange = () => { $("#odds1").value = ""; run(); };
  $("#odds1").onchange = run;
  $("#subject").value = d.riders.some(r => r.id === preselect) ? preselect : d.riders[0].id;
  if (market in d.markets) $("#market").value = market;
  shown(25); run();
}
const toCalc = () => $("#calc").scrollIntoView({behavior: matchMedia("(prefers-reduced-motion:reduce)").matches ? "auto" : "smooth"});
function bindSave(el, b, e, offers, sure, own) {
  el.querySelectorAll("[data-play]").forEach(s => s.onclick = () => {
    const o = e.options.find(o => o.selection === s.dataset.play), top = offerFor(e, o, offers);
    betForm(el.querySelector(".opts + .betbox"), {...b, selection: o.selection}, {title: o.label + lineText(e), odds: top?.odds || o.odds, book: top?.book, q: sure.get(outcomeKey(b.match_id, e.subject, e.market, e.line, o.selection)), own});
    });
  el.querySelectorAll("[data-save]").forEach(s => s.onclick = async () => {
    s.disabled = true;
    try { const r = await api("list", {...b, selection: s.dataset.save}); if (r.unavailable) throw 0; s.textContent = "Gemt"; }
    catch { s.disabled = false; s.textContent = "Kunne ikke gemme. Prøv igen"; }
  });
}
async function match(id, preselect, market, line) {
  const [d, books, own] = await Promise.all([api("match?id=" + encodeURIComponent(id)), offers(), api("list")]);
  d.own = own.items.filter(i => i.match_id === id);
  if (d.kind === "cykling") return race(d, preselect, market);
  // Bookmakernes egen grænse bruges, når de ikke har appens.
  d.sure = books.sure;
  d.offers = [...books.values()].flat().filter(o => o.mid === id);
  for (const t of d.team_markets) { const o = d.offers.filter(o => o.subject === "hold" && o.market === t.key); if (o.length && !o.some(x => x.line === t.line)) { t.line = o[0].line; t.odds = null; } }
  const m = d.match, nfl = m.sport === "nfl", src = await sourceLine(...d.sources, ...(d.offers.length ? ["propline"] : []));
  const missing = d.form.filter(f => f.missing);
  app.innerHTML = `<div class="hero"><p>${esc(m.league)}${m.round ? `, ${nfl ? "uge" : "runde"} ${m.round}` : ""}</p><h1>${d.only ? esc(m.home) : teamLink(m.league, m.home)}<span class="vs"> – </span>${d.only ? esc(m.away) : teamLink(m.league, m.away)}</h1>
  <p>${[nice(localDay(m)), kick(m)].filter(Boolean).join(" kl. ")}${d.info.stadium ? `. ${esc(d.info.stadium)}` : ""}</p></div>
  ${!d.open ? `<section><h2>Resultat</h2><p>${m.home_goals != null ? `${esc(m.home)} ${m.home_goals}-${m.away_goals} ${esc(m.away)}` : NA}</p></section>` : d.team_markets.length ? `<section id="calc"></section>` : `<section><h2>Vurderinger er ikke tilgængelige</h2>${d.reasons.slice(0, 1).map(r => `<p class="info">${esc(r)}.</p>`).join("")}${nfl ? "" : '<p><a href="#/kilder">Se, hvad kilderne dækker</a></p>'}</section>`}
  ${d.only ? `<p class="info small">Appen har ingen model for ${esc(m.league)}. Chancen er bookmakernes midterste bud uden margin, og units gives som i de andre ligaer, når Pinnacle og mindst to andre er med. Form, spillere og holdsider er ikke tilgængelige.</p>${src}` : ""}
  ${d.only ? "" : `${d.open && m.sport === "fodbold" ? scorerSection(d) + propSection(d) : ""}${d.open && m.sport === "nba" ? nbaSection(d) : ""}
  ${nfl && d.players.length ? `<section><h2>Spillere: forventede tal i denne kamp</h2><p class="muted small">Vælg et tal for at vurdere markedet. Spillerne er dem med en rolle i sæsonen, ikke en bekræftet opstilling.${d.injury_report ? "" : " Skadesrapporten for denne uge er ikke offentliggjort hos kilden endnu."}</p>${[m.home, m.away].map((t, i) => playerTable(d, t, !i)).join("")}</section>` : ""}
  ${fold("Form og hviledage", `${formTable(d.form, m.sport)}
  <dl class="kv"><dt>Hviledage</dt><dd>${d.form.map(f => `${esc(f.team)} ${num(f.rest_days)}`).join(", ")}</dd><dt>Rejseafstand og vejr</dt><dd>${NA}</dd>${nfl ? "" : `<dt>Skader, karantæner, opstilling</dt><dd>${NA}</dd>`}</dl>
  ${missing.length ? `<p class="note small">Kilden mangler resultater for ${missing.map(f => `${f.missing} af ${esc(f.team)}s kampe`).join(" og ")}. Formen er derfor ikke opdateret.</p>` : ""}`, missing.length > 0)}
  ${d.form.some(f => f.undated) ? `<p class="info small">Nogle resultater har ingen kendt dato i kilden. Derfor kan de seneste kampe og hviledage ikke vises.</p>` : ""}
  ${fold("Indbyrdes opgør", `${d.h2h.length ? table(["Dato", "Kamp", "Resultat"], d.h2h.map(h => [day(h.date), `${esc(h.home)} – ${esc(h.away)}`, `${h.home_goals}-${h.away_goals}`]), 2) : `<p>Ingen kampe mellem holdene i databasen.</p>`}`)}${src}`}`;
  if (!$("#calc")) return;
  const pick = calculator($("#calc"), d, preselect, market, line);
  app.querySelectorAll("[data-m]").forEach(b => b.onclick = () => { pick(b.dataset.p, b.dataset.m); toCalc(); });
}
function scorerSection(d) {
  const m = d.match, r = d.player_reasons || [], scored = d.players.filter(p => p.markets.maal != null);
  if (!d.team_markets.length || (!scored.length && !r.length)) return "";
  return `<section><h2>Målscorere: chance for mindst ét mål</h2><p class="muted small">Spillere, der har scoret i ligaen i denne sæson. Kilden har ingen opstillinger, så tjek selv, om spilleren er med. Vælg en procent for at vurdere markedet.</p>
  ${[m.home, m.away].map(t => { const ps = scored.filter(p => p.team === t); return ps.length ? `<h3>${esc(t)}</h3>${table(["Spiller", "Chance", "Mål", "Kampe med mål", "Senest"], ps.slice(0, 12).map(p => [link("spiller", p.player_id, p.name), `<button class="linkbtn" data-p="${esc(p.player_id)}" data-m="maal" aria-label="Vurdér ${esc(p.name)}, antal mål">${pct(p.p)}</button>`, p.goals, `${p.scored} af ${p.games}`, day(p.last, {day: "numeric", month: "short"})]))}` : ""; }).join("")}
  ${r.map(x => `<p class="info small">${esc(x)}. Holdets målscorere kan ikke vurderes.</p>`).join("")}</section>`;
}
function propSection(d) {
  const m = d.match, all = d.players.filter(p => p.props), top = p => Math.max(...Object.values(p.props).map(x => x.p));
  if (!all.length) return `<section><h2>Kort og assists</h2><p class="info small">${esc(d.props_reason)}.</p></section>`;
  const odd = (p, k) => { const o = d.offers.filter(o => o.subject === p.player_id && o.market === k); return o.length ? `<br><span class="muted small">odds ${num(bestOffer(o).odds, 2)}</span>` : ""; };
  const cell = (p, k) => p.props[k] ? `<button class="linkbtn" data-p="${esc(p.player_id)}" data-m="${k}" aria-label="Vurdér ${esc(p.name)}, ${esc(d.player_markets[k])}">${pct(p.props[k].p)}</button>${odd(p, k)}` : NA;
  const rows = ps => table(["Spiller", "Får kort", "Laver assist", "Kampe med kort", "Kampe med assist", "Seneste 5"], ps.map(p => { const {kort, assist} = p.props, x = kort || assist;
    return [link("spiller", p.player_id, p.name), cell(p, "kort"), cell(p, "assist"), kort ? `${kort.hits} af ${kort.games}` : "–", assist ? `${assist.hits} af ${assist.games}` : "–", `med i ${x.recent}`]; }));
  return `<section><h2>Kort og assists</h2><p class="muted small">Chancen gælder, hvis spilleren kommer på banen. Kort er gult eller rødt. Appen kender ikke opstillingen, så tjek selv, om spilleren er med. Vælg en procent for at se hvorfor. Odds på de spil indeholder typisk en stor margin.</p>
  ${[m.home, m.away].map(t => { const ps = all.filter(p => p.team === t).sort((a, b) => top(b) - top(a)); return ps.length ? `<h3>${esc(t)}</h3>${rows(ps.slice(0, 12))}${ps.length > 12 ? fold(`Vis ${ps.length - 12} spillere mere`, rows(ps.slice(12))) : ""}` : ""; }).join("")}</section>`;
}
/* NBA-spillere: kun bookmakernes egne grænser, da appen ingen model har. */
const isNba = subject => subject.startsWith("nb|");
function nbaSection(d) {
  if (!d.players.length) return `<section><h2>Spillere</h2><p class="info small">Spillerodds er ikke tilgængelige for denne kamp endnu. De kommer typisk dagen før.</p></section>`;
  const keys = Object.keys(d.player_markets).filter(k => d.players.some(p => p.lines?.[k]));
  const rows = ps => table(["Spiller", ...keys.map(k => esc(d.player_markets[k]))], ps.map(p => [esc(p.name), ...keys.map(k => p.lines[k] ? `<button class="linkbtn" data-p="${esc(p.player_id)}" data-m="${k}" aria-label="Vurdér ${esc(p.name)}, ${esc(d.player_markets[k])}">${num(p.markets[k], 1)}</button><br><span class="muted small">over ${pct(p.lines[k].p)}</span>` : "–")]));
  return `<section><h2>Spillere: bookmakernes grænser</h2><p class="muted small">Chancen er den midterste hos mindst 3 andre bookmakere, uden margin. Appen har ingen egen model for NBA-spillere. Vælg et tal for at vurdere det.</p>${rows(d.players.slice(0, 12))}${d.players.length > 12 ? fold(`Vis ${d.players.length - 12} spillere mere`, rows(d.players.slice(12))) : ""}</section>`;
}
const PROPS = ["kort", "assist"];
const SHORT = {passing_yards: "Pass. yards", passing_tds: "Pass. TD", attempts: "Pass. att.", rushing_yards: "Rush. yards", carries: "Rush. att.", receiving_yards: "Rec. yards", receptions: "Rec.", targets: "Targets", tds: "TD"};
function playerTable(d, t, open) {
  const ps = d.players.filter(p => p.team === t), ok = ps.filter(p => p.available), out = ps.filter(p => !p.available);
  const keys = Object.keys(SHORT);
  return fold(esc(t), `${table(["Spiller", "Snaps", ...keys.map(k => SHORT[k])], ok.map(p => [`${link("spiller", p.player_id, p.name)} <span class="muted">${p.pos}</span>${p.note ? `<br><span class="small">⚠ ${esc(p.note)}</span>` : ""}`, pct(p.snap),
    ...keys.map(k => p.markets[k] == null ? "–" : `<button class="linkbtn" data-p="${esc(p.player_id)}" data-m="${k}" aria-label="Vurdér ${esc(p.name)}, ${esc(d.player_markets[k])}">${num(p.markets[k], 1)}</button>`)]))}
  ${out.length ? `<p class="small muted">Ikke til rådighed: ${out.map(p => `${esc(p.name)} (${esc(p.note.toLowerCase())})`).join(", ")}.</p>` : ""}`, open);
}

function calculator(el, d, preselect, market, wanted) {
  const m = d.match, ps = d.players.filter(p => p.available), names = {home: m.home, away: m.away, draw: "Uafgjort", over: "Over", under: "Under"};
  el.innerHTML = `<h2>Vurdér et udfald</h2><form>
    <div class="fields"><label>Hold eller spiller<select id="subject"><option value="hold">Kampen og holdene</option>${[m.home, m.away, ""].map(t => { const l = ps.filter(p => p.team === t); return l.length ? `<optgroup label="${esc(t || "Spillere")}">${l.map(p => `<option value="${esc(p.player_id)}">${esc(p.name)}${p.pos ? ` (${p.pos})` : ""}</option>`).join("")}</optgroup>` : ""; }).join("")}</select></label>
    <label>Statistik<select id="market"></select></label><label id="lw">Grænse<input id="line" inputmode="text" size="7"></label>
    </div><details class="filter" id="extra"><summary>Sammenlign med odds</summary><div class="fields" id="books"></div><div class="fields" id="odds"></div>
    <div class="fields"><label id="sw">Spilletid: snaps i % (valgfri)<input id="snap" type="number" min="1" max="100" placeholder="auto"></label></div></details></form><div id="res" aria-live="polite"></div>`;
  const player = () => ps.find(p => p.player_id === $("#subject").value);
  const tm = () => d.team_markets.find(x => x.key === $("#market").value);
  let seq = 0;
  const body = () => ({match_id: m.id, subject: $("#subject").value, market: $("#market").value, line: PROPS.includes($("#market").value) ? .5 : $("#lw").hidden ? null : dec($("#line").value),
    snap: player() && dec($("#snap").value) ? dec($("#snap").value) / 100 : null, odds: [...el.querySelectorAll("[data-o]")].map((i, n) => {
    const exact = !player() && tm()?.odds?.[n];  // feltet viser to decimaler, men der regnes med kildens præcise odds
    return exact && i.value === i.defaultValue ? exact : dec(i.value); })});
  const run = async () => {
    const mine = ++seq, b = body();
    if (!b.odds.some(Boolean)) b.odds = null;
    let html, ev;
    try {
      if ([b.line, b.snap, ...(b.odds || [])].some(Number.isNaN)) throw new Error("Skriv tal, fx 65,5");
      const e = await api("estimate", b);
      if (!e.unavailable) ev = e;
      html = e.unavailable ? `<p class="info">Vurdering ikke tilgængelig. ${esc(e.unavailable)}.</p>` : result(e, d.offers, d.sure, d.own);
    } catch (err) { html = `<p class="note">${esc(err.message)}</p>`; }
    if (mine !== seq) return;
    $("#res").innerHTML = html;
    if (ev) bindSave(el, b, ev, d.offers, d.sure, d.own);
  };
  const onMarket = () => {
    const p = player(), k = $("#market").value, t = tm();
    $("#lw").hidden = !p && t.line == null;
    $("#sw").hidden = !p || k === "maal" || PROPS.includes(k) || isNba(p.player_id);
    if (p && PROPS.includes(k)) $("#lw").hidden = true;
    const offer = p && d.offers.find(o => o.subject === p.player_id && o.market === k && o.line != null);  // bookmakernes grænse, når de har spilleren
    const line = p ? offer ? offer.line : (["tds", "maal", ...PROPS].includes(k) ? .5 : Math.floor(p.markets[k]) + .5) : t.line;
    $("#line").value = line == null ? "" : String(line).replace(".", ",");
    const sel = p ? ["over", "under"] : t.selections;
    $("#odds").innerHTML = sel.map((s, i) => `<label>Odds: ${esc(names[s])}<input data-o inputmode="decimal" size="8" placeholder="valgfri" value="${!p && t.odds ? t.odds[i].toFixed(2).replace(".", ",") : ""}"></label>`).join("") + (!p && t.odds ? `<span class="small muted">Odds og linje er hentet fra kilden. Ret dem til din egen bookmakers.</span>` : "");
    showBooks(k, line, sel);
    if (!p && t.odds) $("#extra").open = true;
    el.querySelectorAll("[data-o]").forEach(i => i.onchange = run);
    run();
  };
  const showBooks = (k, line, sel) => {
    const offer = {};
    for (const o of d.offers) if (o.subject === $("#subject").value && o.market === k && o.line === (line ?? null)) (offer[o.book] ||= {})[o.sel] = o.odds;
    const fill = o => el.querySelectorAll("[data-o]").forEach((i, n) => i.value = o[sel[n]] ? o[sel[n]].toFixed(2).replace(".", ",") : "");
    const full = Object.entries(offer).filter(([, o]) => sel.every(s => o[s]));
    $("#books").innerHTML = Object.entries(offer).map(([b, o]) => sel.every(s => o[s]) ? `<button type="button" data-book="${esc(b)}">${esc(b)}: ${sel.map(s => num(o[s], 2)).join(" / ")}</button>` : `<span class="small">${esc(b)}: ${sel.filter(s => o[s]).map(s => `${esc(names[s])} ${num(o[s], 2)}`).join(" / ")}</span>`).join("");
    if (full.length) { $("#extra").open = true; fill(full[0][1]); }
    $("#books").querySelectorAll("[data-book]").forEach(b => b.onclick = () => { fill(offer[b.dataset.book]); run(); });
  };
  const onSubject = key => {
    const p = player();
    $("#market").innerHTML = p ? Object.keys(p.markets).map(k => `<option value="${k}">${esc(d.player_markets[k])}</option>`).join("") : d.team_markets.map(t => `<option value="${t.key}">${esc(t.label)}</option>`).join("");
    if (typeof key === "string") $("#market").value = key;
    $("#snap").value = "";
    onMarket();
  };
  el.querySelector("form").onsubmit = e => { e.preventDefault(); run(); };
  $("#subject").onchange = () => onSubject();
  $("#market").onchange = onMarket;
  // Ny linje gør kildens odds ugyldige, da de hører til den oprindelige linje.
  $("#line").onchange = () => { el.querySelectorAll("[data-o]").forEach(i => i.value = ""); showBooks($("#market").value, dec($("#line").value), player() ? ["over", "under"] : tm().selections); run(); };
  $("#snap").onchange = run;
  if (ps.some(p => p.player_id === preselect)) $("#subject").value = preselect;
  // Et link fra toplisten vælger marked og grænse på forhånd.
  const p0 = player(), known = p0 ? market in p0.markets : preselect === "hold" && d.team_markets.some(x => x.key === market);
  onSubject(known ? market : undefined);
  if (known && wanted && !$("#lw").hidden && dec($("#line").value) !== +wanted) { $("#line").value = wanted.replace(".", ","); $("#line").onchange(); }
  return (p, k) => { $("#subject").value = p; onSubject(k); };
}

/* Bedste odds til et udfald: bookmakernes, medmindre brugeren har tastet sine egne. */
const offerFor = (e, o, offers) => {
  const all = offers.filter(x => x.subject === e.subject && x.market === e.market && (x.line ?? null) === (e.line ?? null) && x.sel === o.selection);
  return all.length && (!o.odds || all.some(x => Math.abs(x.odds - o.odds) < .005)) ? bestOffer(all) : null;
};
const lineText = e => e.line == null || e.options[0].selection === "home" || PROPS.includes(e.market) ? "" : " " + num(e.line, e.line % 1 ? 1 : 0);
function result(e, offers = [], sure = new Map(), own = []) {
  // Samme odds som på toplisten: de bedste, medmindre brugeren har tastet sine egne.
  const quote = o => {
    const b = offerFor(e, o, offers);
    const q = sure.get(outcomeKey(e.match.id, e.subject, e.market, e.line, o.selection)), odds = b ? b.odds : o.odds;
    return unitLine(units(odds, q?.chance, q?.books)) + (q ? `<div class="small muted">Markedets chance: ${pct(q.chance, 1)}</div>` : "") + (b ? `<div class="small muted">Til odds ${num(b.odds, 2)} hos ${esc(b.book)}</div>` : "");
  };
  const eff = e.factors.some(f => f.effect != null);
  const L = lineText(e), odds = e.margin != null;
  return `<p class="muted">${esc(e.label)}: ${esc(e.title)}</p>
  <div class="opts">${e.options.map(o => `<div><div>${esc(o.label)}${L}</div><div class="big">${["ja", "nej"].includes(o.selection) ? chance(o.p) : pct(o.p)}</div>
    <div class="range" aria-hidden="true"><i style="left:${o.lo * 100}%;width:${(o.hi - o.lo) * 100}%"></i><b style="left:${o.p * 100}%"></b></div>
    <div class="small muted">Usikkerhed: ${o.selection === "ja" ? `${chance(o.lo)} til ${chance(o.hi)}` : `${pct(o.lo)} til ${pct(o.hi)}`}</div>${quote(o)}${playedLine(played(own, e.match.id, e.subject, e.market, e.line, o.selection))}<div class="acts"><button type="button" data-play="${o.selection}" aria-label="Spillet: ${esc(o.label)}">Spillet</button><button type="button" data-save="${o.selection}">Gem i min liste</button></div></div>`).join("")}</div><div class="betbox"></div>
  ${e.warnings.length ? `<div class="note">${e.warnings.map(w => `<p>${esc(w)}</p>`).join("")}</div>` : ""}
  <p>${conf(e.confidence)}</p><dl class="kv"><dt>Bygger på</dt><dd>${esc(e.sample_label)}</dd><dt>${e.subject.startsWith("cy|") ? "Alle markeder" : PROPS.includes(e.market) ? "Forbehold" : "Middelværdi"}</dt><dd>${esc(e.mean_label)}</dd></dl>
  ${fold("Hvorfor? Se de vigtigste faktorer", `${table(["Faktor", "Værdi", ...(eff ? ["Effekt"] : [])], e.factors.map(f => [`${esc(f.name)}<br><span class="muted small">${esc(f.note)}</span>`, esc(f.value), ...(eff ? [f.effect == null ? "–" : signed(f.effect, "%", 0)] : [])]))}
    <p class="small muted">Ikke medregnet: ${e.missing.map(esc).join(", ")}.</p>`)}
  ${fold("Sammenligning med odds", `${odds ? table(["", ...e.options.map(o => esc(o.label))], [["Odds", ...e.options.map(o => num(o.odds, 2))],
      ["Bookmaker uden margin", ...e.options.map(o => pct(o.fair, 1))], [noModel(e.subject, e.match.league) ? "Alle bookmakere" : "Model", ...e.options.map(o => pct(o.p, 1))], ["Forskel", ...e.options.map(o => signed(o.diff, "pp"))], ["Forventet værdi", ...e.options.map(o => signed(o.ev, "%"))]])
      + `<p class="small muted">Bookmakerens margin: ${pct(e.margin, 1)}.${e.line != null && e.line % 1 === 0 ? " Ender det præcis på grænsen, får du indsatsen retur. Procenterne gælder, når det ikke sker." : ""} ${noModel(e.subject, e.match.league) ? "" : "En positiv forventet værdi skyldes ofte, at modellen mangler viden, som bookmakeren har."}</p>`
    : e.options[0].odds ? `${table(["", "Ja"], [["Odds", num(e.options[0].odds, 2)], ["Bookmaker, inkl. margin", pct(1 / e.options[0].odds, 1)], ["Model", pct(e.options[0].p, 1)], ["Forventet værdi", signed(e.options[0].ev, "%")]])}<p class="small muted">Bookmakerens margin kan ikke fjernes, når der kun er odds på den ene side. En positiv forventet værdi skyldes ofte, at modellen mangler viden, som bookmakeren har.</p>`
    : e.options[0].selection === "ja" ? `<p class="muted">Indtast odds for at se forventet værdi. Der findes ingen gratis, åben kilde til cykelodds.</p>`
    : `<p class="muted">Indtast odds for alle udfald for at fjerne marginen og se forventet værdi.</p>`}`, odds || !!e.options[0].odds)}
  <p class="small muted">${noModel(e.subject, e.match.league) ? "Usikkerheden går fra den laveste til den højeste bookmaker" : "Usikkerheden er et 80 %-interval"}. Kilde: ${esc(e.source)}.</p>`;
}

/* ---------- Hold og spiller ---------- */
async function favButton(kind, key, label) {
  const on = (await api("favorites")).some(f => f.kind === kind && f.key === key);
  return `<button id="fav" data-fav="${esc(JSON.stringify({kind, key, label}))}" aria-pressed="${on}">${on ? "★ Favorit" : "☆ Tilføj favorit"}</button>`;
}
document.addEventListener("click", async e => {
  const b = e.target.closest("#fav");
  if (!b) return;
  try { const r = await api("favorites", JSON.parse(b.dataset.fav)); b.textContent = r.favorite ? "★ Favorit" : "☆ Tilføj favorit"; b.setAttribute("aria-pressed", r.favorite); }
  catch { b.textContent = "Kunne ikke gemme. Prøv igen"; }
});
async function team(key) {
  const [league, name] = key.split("|"), d = await api("team?" + new URLSearchParams({name, league})), points = ["NFL", "NBA"].includes(league), sport = league === "NFL" ? "nfl" : league === "NBA" ? "nba" : "fodbold";
  const [fav, src] = await Promise.all([favButton("hold", key, name), sourceLine(...d.sources)]);
  const goals = [...d.results].reverse().map(m => { const h = m.home === name; return {v: h ? m.home_goals : m.away_goals, tip: `${day(m.date)}: ${m.home} – ${m.away}\n${m.home_goals}-${m.away_goals}`, date: m.date}; });
  app.innerHTML = `<div class="head"><div><h1>${esc(name)}</h1><p class="sub">${esc(league)}, sæson ${esc(d.season)}</p></div>${fav}</div>
  <div class="cols"><section><h2>Kommende kampe</h2>${d.upcoming.map(m => `<a class="fix dated" href="${esc(url("kamp", m.id))}"><span class="k">${day(localDay(m), {day: "numeric", month: "short"})}</span><span class="t"><span>${esc(m.home)} – ${esc(m.away)}</span></span></a>`).join("") || "Ingen kendte kommende kampe."}</section>
  <section><h2>Form</h2>${formTable([d.form], sport)}${d.form.missing ? `<p class="note small">Kilden mangler ${d.form.missing} resultater.</p>` : ""}</section></div>
  ${goals.length ? `<section><h2>${points ? "Point" : "Mål"} pr. kamp i sæsonen</h2><div class="scroll"><div class="wide">${columns(goals)}</div></div></section>` : ""}
  ${d.players.length ? `<section><h2>Spillere, gennemsnit pr. kamp i ${esc(d.season)}</h2>${table(["Spiller", "Kampe", "Snaps", ...Object.values(SHORT)], d.players.map(p => [`${link("spiller", p.player_id, p.name)} <span class="muted">${p.pos}</span>`, p.games, pct(p.snap), ...Object.keys(SHORT).map(k => num(p[k], 1))]))}</section>` : ""}
  <section><h2>Resultater i sæsonen</h2>${d.results.length ? table(["Dato", "Kamp", "Resultat"], d.results.map(m => [day(m.date), `${esc(m.home)} – ${esc(m.away)}`, `${m.home_goals}-${m.away_goals}`]), 2) : NA}</section>${src}`;
}
async function scorer(d, id) {
  const p = d.player, known = d.games.filter(g => g.known), sum = (gs, k) => gs.reduce((a, g) => a + g[k], 0);
  const [fav, src] = await Promise.all([favButton("spiller", id, p.name), sourceLine(...d.sources)]);
  const line = (n, gs) => [n, gs.length, sum(gs, "goals"), gs.filter(g => g.goals).length, sum(gs, "n") ? pct(sum(gs, "goals") / sum(gs, "n")) : "–"];
  app.innerHTML = `<div class="head"><div><h1>${esc(p.name)}</h1><p class="sub">${teamLink(d.league, p.team)}, ${esc(d.league)}. Sæson ${esc(d.season)}.</p></div>${fav}</div>
  <p class="info small">Målkilden har kun målscorere, så 0 mål kan også betyde, at spilleren ikke var med. Skud og opstillinger er ikke tilgængelige.</p>
  ${d.next ? `<section><h2>Næste kamp</h2><p>${day(d.next.date)}: ${esc(d.next.home)} – ${esc(d.next.away)}</p><a href="${esc(url("kamp", d.next.id))}/${esc(encodeURIComponent(id))}">Vurdér et marked i kampen</a></section>` : ""}
  <section><h2>Kort og assists i næste kamp</h2>${d.props.length ? `${table(["Marked", "Chance", "I sæsonen", "Minutter pr. kamp"], d.props.map(r => [esc(r.label), pct(r.p), `${r.hits} af ${r.games} kampe`, num(r.minutes)]))}<p class="small muted">Chancen gælder, hvis spilleren kommer på banen.</p>` : NA}</section>
  <section><h2>Mål pr. kamp i sæsonen</h2><div class="scroll"><div class="wide">${columns(known.map(g => ({v: g.goals, date: g.date, tip: `${day(g.date)} mod ${g.opponent}\nMål: ${g.goals}`})))}</div></div></section>
  <section><h2>Form</h2>${table(["Periode", "Holdets kampe", "Mål", "Kampe med mål", "Andel af holdets mål"], [line("Seneste 5", known.slice(-5)), line("Seneste 10", known.slice(-10)), line(`Sæson ${esc(d.season)}`, known), line("Hjemme", known.filter(g => g.home)), line("Ude", known.filter(g => !g.home))])}</section>
  <section><h2>Alle holdets kampe</h2>${table(["Dato", "Modstander", "Spillerens mål", "Holdets mål"], [...d.games].reverse().map(g => [day(g.date), `${esc(g.opponent)} (${g.home ? "h" : "u"})`, g.known ? g.goals : NA, g.n]), 2)}</section>${src}`;
}
async function riderPage(d, id) {
  const p = d.player, [fav, src] = await Promise.all([favButton("spiller", id, p.name), sourceLine(...d.sources)]);
  app.innerHTML = `<div class="head"><div><h1>${esc(p.name)}</h1><p class="sub">Cykelrytter, WorldTour</p></div>${fav}</div>
  ${d.next.length ? `<section><h2>På startlisten til</h2>${d.next.map(r => `<p>${day(r.date)}: <a href="${esc(url("kamp", r.id))}/${esc(encodeURIComponent(id))}">${esc(r.name)}</a></p>`).join("")}</section>` : ""}
  <section><h2>Form</h2>${table(["Periode", "Løb", "Sejre", "Top 3", "Top 10"], d.summary.map(s => [esc(s.label), s.n, s.wins, s.top3, s.top10]))}</section>
  <section><h2>Resultater i databasen</h2>${d.results.length ? table(["Dato", "Løb", "Type", "Placering", "Startende"], d.results.map(r => [day(r.date), link("kamp", r.id, r.name), r.kind, place(r.rank), r.field]), 3) : NA}<p class="small muted">Etapeløb vises med den samlede placering. Etapesejre indgår ikke. Uden placering betyder oftest, at rytteren udgik.</p></section>${src}`;
}
async function player(id) {
  const d = await api("player?id=" + encodeURIComponent(id));
  if (d.kind === "cykling") return riderPage(d, id);
  if (d.kind === "fodbold") return scorer(d, id);
  const p = d.player, keys = Object.keys(d.markets);
  const [fav, src] = await Promise.all([favButton("spiller", id, p.name), sourceLine("nflverse")]);
  app.innerHTML = `<div class="head"><div><h1>${esc(p.name)}</h1><p class="sub">${p.team ? teamLink("NFL", p.team) : "Uden hold"}, ${p.pos}. Sæson ${d.season}.</p></div>${fav}</div>
  ${d.note ? `<p class="note">${esc(d.note)}.</p>` : ""}
  ${d.next ? `<section><h2>Næste kamp</h2><p>${day(d.next.date)}: ${esc(d.next.home)} – ${esc(d.next.away)}</p><a href="${esc(url("kamp", d.next.id))}/${esc(encodeURIComponent(id))}">Vurdér et marked i kampen</a></section>` : ""}
  ${d.games.length ? `<section><h2>Kamp for kamp i ${d.season}</h2><div class="fields"><label>Statistik<select id="st">${keys.map(k => `<option value="${k}"${k === d.main ? " selected" : ""}>${esc(d.markets[k])}</option>`).join("")}</select></label></div><div class="scroll"><div class="wide" id="ch"></div></div></section>` : ""}
  <section><h2>Aktuel form mod sidste sæson, gennemsnit pr. kamp</h2>${table(["Periode", "Kampe", "Snaps", ...keys.map(k => SHORT[k])], d.summary.map(([k, s]) => [k, s.n, pct(s.snap), ...keys.map(x => num(s[x], 1))]))}</section>
  <section><h2>Alle kampe i ${d.season}</h2>${table(["Uge", "Modstander", "Snaps", ...keys.map(k => SHORT[k])], [...d.games].reverse().map(g => [g.round, `${esc(g.opponent)} (${g.home ? "h" : "u"})`, pct(g.snap), ...keys.map(k => num(g[k]))]), 2)}</section>${src}`;
  if (!d.games.length) return;
  const draw = () => { const k = $("#st").value; $("#ch").innerHTML = columns(d.games.map(g => ({v: g[k], date: g.date, tip: `Uge ${g.round} mod ${g.opponent}\n${d.markets[k]}: ${g[k]}`}))); };
  $("#st").onchange = draw; draw();
}

/* ---------- Grafer ---------- */
function columns(gs) {
  const W = 760, H = 210, L = 36, B = 26, avg = gs.reduce((a, g) => a + g.v, 0) / gs.length, raw = Math.max(3, ...gs.map(g => g.v));
  const unit = [1, 2, 5, 10, 20, 25, 50, 100, 200].find(u => raw / u <= 5), max = Math.ceil(raw / unit) * unit, step = (W - L) / gs.length, w = Math.min(24, step - 2), y = v => H - B - Math.max(v, 0) * (H - B - 12) / max;
  const ticks = []; for (let t = 0; t <= max; t += unit) ticks.push(t);
  return `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Søjlediagram pr. kamp. Tallene står i tabellen nedenfor.">
  ${ticks.map(t => `<line x1="${L}" x2="${W}" y1="${y(t)}" y2="${y(t)}" stroke="var(--line)"/><text x="${L - 8}" y="${y(t) + 4}" text-anchor="end">${t}</text>`).join("")}
  ${gs.map((g, i) => { const x = L + i * step + (step - w) / 2, h = y(0) - y(g.v), r = Math.min(4, h);
    return `<g data-tip="${esc(g.tip)}"><rect x="${L + i * step}" y="0" width="${step}" height="${H - B}" fill="transparent"/>${h > 0 ? `<path fill="var(--series)" d="M${x} ${y(0)}v${-(h - r)}q0 ${-r} ${r} ${-r}h${w - 2 * r}q${r} 0 ${r} ${r}v${h - r}z"/>` : ""}</g>`; }).join("")}
  <line x1="${L}" x2="${W}" y1="${y(avg)}" y2="${y(avg)}" stroke="var(--muted)" stroke-width="1.5" stroke-dasharray="6 4" pointer-events="none"/>
  <text x="${L}" y="${H - 6}">${day(gs[0].date)}</text><text x="${(L + W) / 2}" y="${H - 6}" text-anchor="middle">Stiplet: gennemsnit ${num(avg, 1)}</text>${gs.length > 1 ? `<text x="${W}" y="${H - 6}" text-anchor="end">${day(gs.at(-1).date)}</text>` : ""}</svg>`;
}
function calib(bins) {
  const W = 460, H = 340, L = 64, B = 44, T = 10, hi = Math.min(1, Math.ceil(Math.max(...bins.flatMap(b => [b.predicted, b.ci[1]])) * 5) / 5);
  const x = v => L + v / hi * (W - L - 12), y = v => H - B - v / hi * (H - B - T), ticks = [0, 1, 2, 3, 4].map(i => i * hi / 4);
  return `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Kalibrering: forudsagt mod faktisk hyppighed. Tallene står i tabellen.">
  ${ticks.map(t => `<line x1="${L}" x2="${W - 12}" y1="${y(t)}" y2="${y(t)}" stroke="var(--line)"/><text x="${L - 8}" y="${y(t) + 4}" text-anchor="end">${pct(t)}</text><text x="${x(t)}" y="${H - B + 18}" text-anchor="middle">${pct(t)}</text>`).join("")}
  <line x1="${x(0)}" y1="${y(0)}" x2="${x(hi)}" y2="${y(hi)}" stroke="var(--muted)" stroke-width="1.5" stroke-dasharray="6 4"/><text x="${x(hi * .74)}" y="${y(hi * .9)}" text-anchor="end">Perfekt kalibrering</text>
  ${bins.map(b => `<g data-tip="${esc(`Model ${pct(b.predicted, 1)}, faktisk ${pct(b.actual, 1)}\n${b.hits} af ${b.n} vurderinger`)}"><line x1="${x(b.predicted)}" x2="${x(b.predicted)}" y1="${y(b.ci[0])}" y2="${y(b.ci[1])}" stroke="var(--series)" stroke-width="2" opacity=".5"/><circle cx="${x(b.predicted)}" cy="${y(b.actual)}" r="5" fill="var(--series)" stroke="var(--surface)" stroke-width="2"/><circle cx="${x(b.predicted)}" cy="${y(b.actual)}" r="14" fill="transparent"/></g>`).join("")}
  <text x="${(L + W) / 2}" y="${H - 4}" text-anchor="middle">Modellens sandsynlighed</text><text transform="translate(10 ${(H - B) / 2}) rotate(-90)" text-anchor="middle">Faktisk hyppighed</text></svg>`;
}
const tip = $("#tip");
document.addEventListener("pointermove", e => {
  const t = e.target.closest?.("[data-tip]");
  tip.hidden = !t;
  if (!t) return;
  tip.textContent = t.dataset.tip;
  tip.style.left = Math.min(e.clientX + 12, innerWidth - tip.offsetWidth - 8) + "px";
  tip.style.top = Math.max(8, e.clientY - tip.offsetHeight - 12) + "px";
});

/* ---------- Modelkvalitet ---------- */
async function model() {
  const d = await api("backtest"), groups = {};
  for (const r of d.reports) (groups[r.group] ||= []).push(r);
  const verdict = b => b.ci[0] > 0 ? "bedre" : b.ci[1] < 0 ? "dårligere" : "ingen sikker forskel";
  const cell = b => b ? `${num(b.brier, 4)}<br><span class="muted small">${signed(b.gain, "%")}, ${verdict(b)}</span>` : NA;
  app.innerHTML = `<h1>Modelkvalitet</h1><p class="sub">Brier score er den gennemsnitlige kvadrerede fejl. Lavere er bedre.</p>
  <p class="info">Indstillinger er valgt på den ældste sæson og målt på de nyere. Kort og assists findes kun for denne sæson, så de er valgt på første halvdel og målt på anden. Hver vurdering bruger kun tidligere kampdage i samme sæson. Spillertesten bruger grænser omkring spillerens gennemsnit, fordi historiske odds på spillermarkeder ikke er gratis. Den viser derfor ikke, om modellen kan slå en bookmaker.</p>
  ${Object.entries(groups).map(([g, rs]) => { const names = [...new Set(rs.flatMap(r => Object.keys(r.baselines)))];
    return `<section><h2>${esc(g)}</h2>${table(["Marked", "Model", ...names.map(n => `Mod ${esc(n)}`), "Kalibreringsfejl", "Vurderinger"], rs.map(r => [`${esc(r.label)}<br><span class="muted small">${day(r.start)} til ${day(r.end)}</span>`, `<strong>${num(r.brier, 4)}</strong>`, ...names.map(n => cell(r.baselines[n])), signed(r.ece, "pp").replace("+", ""), num(r.n)]))}</section>`; }).join("") || `<section>Backtest er ikke kørt endnu. Kør <code>python -m app.cli backtest</code>.</section>`}
  ${d.reports.length ? `<section><h2>Kalibrering</h2><div class="fields"><label>Marked<select id="cl">${d.reports.map((r, i) => `<option value="${i}">${esc(r.group)}: ${esc(r.label)}</option>`).join("")}</select></label></div><div class="cols" id="cal"></div><p class="small muted">Lodrette streger er 95 %-intervaller. Grupper under 10 vurderinger vises ikke.</p></section>` : ""}
  <section><h2>Løbende kontrol af kommende kampe</h2><p>Appen gemmer selv vurderinger af de næste 7 dages kampe og holder dem op mod resultaterne.</p>${d.units?.length ? `<h3>Units</h3>${table(["Units", "Gemt", "Afgjort", "Ramt", "Skal ramme for at gå i nul (ca.)", "Markedets chance"], d.units.map(u => [u.units || "Intet spil", num(u.saved), num(u.settled), ...["hit_rate", "need", "mean_p"].map(k => u.settled ? pct(u[k], 1) : "–")]))}<p class="small muted">Virker skalaen, rammer spil med mange units oftere, end der skal til for at gå i nul. Vent med at konkludere, til der er mindst 200 afgjorte i en gruppe.</p><h3>Modellens chancer</h3>` : ""}${d.live.length ? table(["Type", "Gemt", "Afgjort", "Model i gennemsnit", "Faktisk", "Brier score"], d.live.map(l => [l.group, num(l.saved), num(l.settled), l.settled ? pct(l.mean_p, 1) : "–", l.settled ? pct(l.hit_rate, 1) : "–", l.settled ? num(l.brier, 4) : "–"])) : "Ingen gemte vurderinger endnu."}</section>${await sourceLine("nflverse", "openfootball", "openligadb", "wikipedia", "wikidata")}`;
  if (!d.reports.length) return;
  const draw = () => { const b = d.reports[$("#cl").value].bins; $("#cal").innerHTML = `<div>${calib(b)}</div>${table(["Model", "Faktisk", "Ramt", "Antal"], b.map(x => [pct(x.predicted, 1), pct(x.actual, 1), num(x.hits), num(x.n)]))}`; };
  $("#cl").onchange = draw; draw();
}

/* ---------- Lister og kilder ---------- */
async function list(view) {
  const [d, {sure}] = await Promise.all([api("list"), offers()]);
  const bets = d.items.filter(i => i.stake != null), saved = d.items.filter(i => i.stake == null), mine = typeof view === "string" ? view === "spil" : bets.length > 0;
  const st = i => i.status === "afventer" ? "Afventer" : `${i.status[0].toUpperCase() + i.status.slice(1)} (${esc(i.actual)})`;
  const head = (i, right) => `<div class="row"><div>${i.subject === "hold" ? "" : `<div>${isNba(i.subject) ? esc(i.label) : link("spiller", i.subject, i.label)}</div>`}<strong>${esc(i.text)}</strong><div class="small">${link("kamp", i.match_id, versus(i))}<span class="muted">, ${day(localDay(i))}</span></div></div><b class="pbig">${right}</b></div>`;
  const state = (i, text) => `<span class="state ${{ramt: "hit", "ikke ramt": "miss"}[i.status] || ""}">${text}</span>`;
  const plusKr = v => `${v > .004 ? "+" : v < -.004 ? "−" : ""}${kr(Math.abs(Math.round(v * 100) / 100))}`, gain = i => i.status === "ramt" ? i.stake * (i.odds - 1) : i.status === "ikke ramt" ? -i.stake : 0;
  const savedView = () => `<p class="sub">Vurderinger afgøres automatisk, når resultatet er hentet.${d.brier != null ? ` Brier score for ${d.settled} afgjorte: ${num(d.brier, 3)}.` : ""}</p>
  ${saved.length ? `<div class="cards">${saved.map(i => `<section class="card">${head(i, chance(i.p))}
    <p class="small muted">Usikkerhed ${chance(i.lo)} til ${chance(i.hi)}. ${i.odds ? `Odds ${num(i.odds, 2)}, forventet værdi ${signed(i.p * i.odds - 1, "%")}.` : "Ingen odds indtastet."}</p>${i.status === "afventer" ? unitLine((q => units(i.odds, q?.chance, q?.books))(sure.get(outcomeKey(i.match_id, i.subject, i.market, i.line, i.selection)))) : ""}
    <div class="row"><span>${state(i, st(i))} ${conf(i.confidence)}</span><button data-del="${i.id}" aria-label="Fjern ${esc(i.text)}">Fjern</button></div></section>`).join("")}</div>` : '<section class="empty"><p>Listen er tom.</p><p class="muted">Åbn en <a href="#/">kommende kamp</a> eller <a href="#/topliste">toplisten</a>, og vælg "Gem i min liste" ved et udfald.</p></section>'}`;
  const betView = () => { const t = d.bets.total, roi = x => x.staked ? signed(x.profit / x.staked, "%") : "–";
    return `<p class="sub">De spil, du selv har markeret som spillet. Resultatet hentes automatisk.</p>${bets.length ? `<section><dl class="stats">${[["Resultat", t.settled ? plusKr(t.profit) : "–", t.settled ? `Af ${kr(t.staked)} i afgjorte spil` : "Ingen afgjort endnu"],
    ["Hitrate", t.settled ? pct(t.hits / t.settled) : "–", t.settled ? `${num(t.hits)} af ${num(t.settled)}. ${pct(t.need)} giver nul` : "Ingen afgjort endnu"], ["Afkast", roi(t), "Resultat i forhold til indsats"], ["Afventer", num(t.waiting), `${kr(t.open)} på spil`]]
    .map(([k, v, s]) => `<div><dt>${k}</dt><dd><b>${v}</b><small>${s}</small></dd></div>`).join("")}</dl>${t.settled < 200 ? `<p class="note" style="margin-top:14px">Hitrate og afkast siger først noget sikkert efter mindst 200 afgjorte spil. Før det kan held og uheld fylde det meste.</p>` : ""}</section>
    ${fold("Fordelt på units, sport og bookmaker", d.bets.groups.map(g => `<h3>${esc(g.title)}</h3>${table(["", "Spil", "Afgjort", "Hitrate", "Giver nul", "Resultat", "Afkast"], g.rows.map(r => [esc(r.name), num(r.saved), num(r.settled), r.settled ? pct(r.hits / r.settled) : "–", r.settled ? pct(r.need) : "–", r.settled ? plusKr(r.profit) : "–", roi(r)]))}`).join("") + `<p class="small muted">"Giver nul" er den hitrate, der skulle til for hverken at vinde eller tabe til dine odds.</p>`)}
    <div class="cards">${bets.map(i => `<section class="card" data-id="${i.id}">${head(i, i.status === "afventer" ? kr(i.stake) : plusKr(gain(i)))}
    <p class="small muted">${kr(i.stake)} til odds ${num(i.odds, 2)}${i.book ? ` hos ${esc(i.book)}` : ""}, gemt ${stamp(i.created_at)}. ${i.status === "afventer" ? `Mulig gevinst: ${plusKr(i.stake * (i.odds - 1))} ` : ""}${noModel(i.subject, i.league) ? "Bookmakernes" : "Modellens"} chance ${chance(i.p)}${i.units ? `, appen gav ${i.units} unit${i.units > 1 ? "s" : ""}` : i.units === 0 ? ", appen foreslog intet spil" : ""}.</p>
    <div class="row">${state(i, i.status === "annulleret" ? `${st(i)}, indsats retur` : st(i))}<button data-del="${i.id}" aria-label="Slet ${esc(i.text)}">Slet</button></div>
    <details class="filter"><summary>Ret resultat</summary><div class="fields"><label>Resultat<select data-result="${i.id}">${Object.entries({afventer: "Lad appen afgøre", ramt: "Vundet", "ikke ramt": "Tabt", annulleret: "Annulleret, indsats retur"}).map(([k, v]) => `<option value="${k}"${(i.actual === "rettet af dig" ? i.status : "afventer") === k ? " selected" : ""}>${v}</option>`).join("")}</select></label></div><p class="small muted">Brug det, hvis bookmakeren har afgjort anderledes. Mange giver fx indsatsen retur, når en målscorer ikke kommer på banen. Det kan appen ikke se for målscorere.</p></details></section>`).join("")}</div>`
    : '<section class="empty"><p>Du har ikke markeret nogen spil endnu.</p><p class="muted">Tryk "Spillet" ved et udfald på <a href="#/topliste">toplisten</a> eller en <a href="#/">kommende kamp</a>, før kampen begynder.</p></section>'}
    <p class="small muted">Tallene er estimater og ikke garantier. Spil er for personer over 18 år.</p>`; };
  app.innerHTML = `<h1>Min liste</h1><div id="view">${chips("Vis", {spil: `Mine spil (${bets.length})`, gemt: `Gemte udfald (${saved.length})`}, mine ? "spil" : "gemt")}</div>${mine ? betView() : savedView()}${WEB ? `<section><h2>Sikkerhedskopi</h2><p>Dine spil, listen og favoritterne findes kun i denne browser. Gem en kopi, hvis du vil flytte dem eller være sikker på ikke at miste dem.</p><p><button id="backup">Gem kopi</button> <button id="restore">Indlæs kopi</button><input id="file" type="file" accept=".json,application/json" hidden></p><p id="note" role="status"></p></section>` : ""}`;
  const here = mine ? "spil" : "gemt";
  bindChips($("#view"), v => list(v).catch(fail));
  app.querySelectorAll("[data-result]").forEach(s => s.onchange = async () => { await api("result", {id: +s.dataset.result, status: s.value}); await list(here); });
  if (WEB) {
    $("#backup").onclick = async () => {
      const a = document.createElement("a");
      a.href = URL.createObjectURL(new Blob([await engine.ask({backup: true})], {type: "application/json"}));
      a.download = `sportsanalytikeren-${new Date().toLocaleDateString("sv-SE")}.json`;
      a.click();
      localStorage.setItem("kopi", Date.now());
      setTimeout(() => URL.revokeObjectURL(a.href), 60e3);
    };
    $("#restore").onclick = () => $("#file").click();
    $("#file").onchange = async e => {
      let text;
      try { await stay(engine.ask({restore: await e.target.files[0].text()})); await list(); text = "Kopien er indlæst."; } catch (err) { text = err.message; }
      if ($("#note")) $("#note").textContent = text;
    };
  }
  app.querySelectorAll("[data-del]").forEach(b => b.onclick = async () => { if (mine && !confirm("Slet spillet? Det forsvinder også fra dit resultat.")) return; await api("list/" + b.dataset.del, null, "DELETE"); await list(here); });
}
async function favorites() {
  const f = await api("favorites");
  app.innerHTML = `<h1>Favoritter</h1>${f.length ? `<section class="list">${f.map(x => `<a class="fix two" href="${esc(url(x.kind, x.key))}"><span class="t"><span>${esc(x.label)}</span><span class="muted small">${x.kind === "hold" ? "Hold" : "Spiller"}</span></span><span class="go" aria-hidden="true">›</span></a>`).join("")}</section>` : `<section class="empty"><p>Du har ingen favoritter endnu.</p><p class="muted">Søg efter et hold eller en spiller øverst, og tryk på "Tilføj favorit".</p></section>`}`;
}
async function sourcesPage() {
  const s = await api("status"), care = await upkeep(s), bad = care.filter(c => !c.ok).length;
  app.innerHTML = `<h1>Status og kilder</h1><p class="sub">Appen henter selv alle data fra gratis kilder og ${WEB ? 'samler dem på GitHub flere gange i døgnet. Beregningerne sker på din telefon, og din liste, dine favoritter og dine odds forlader den ikke. <a href="data/sport.db.gz" download>Hent hele databasen</a>.' : "gemmer dem lokalt på din computer."}</p>
  <section><h2>Vedligeholdelse</h2><p>${bad ? `<strong>${bad === 1 ? "Én ting kræver" : `${bad} ting kræver`} din opmærksomhed.</strong>` : "Alt er i orden. Du skal ikke gøre noget."}</p>
  <ul class="checks">${care.sort((a, b) => a.ok - b.ok).map(c => `<li class="${c.ok ? "ok" : "act"}"><strong>${c.ok ? "✓ I orden" : "⚠ Gør noget"}: ${esc(c.title)}</strong><span>${c.html}</span></li>`).join("")}</ul></section>
  ${fold("Dækning i den aktuelle sæson", `${table(["Liga", "Kilder", "Sæson", "Resultater", "Nyeste resultat", "Mangler", "Uden dato", "Målscorere"], s.coverage.map(c => [esc(c.league), c.sources.map(i => esc(s.sources.find(x => x.id === i)?.name || i)).join(", "), esc(c.season), num(c.played), c.latest ? day(c.latest) : NA, c.stale ? `⚠ ${num(c.missing)}` : num(c.missing), num(c.undated), c.scorers == null ? "–" : pct(c.scorers)]), 3)}
  <p class="small muted">Et resultat mangler, når kampen er spillet, men kilden ikke har det endnu, eller når to sider i Wikipedia er uenige. I Superligaen har nogle resultater ingen kendt dato, og kommende kampe uden dato vises ikke. Målscorere viser, hvor stor en del af målene der har kendt målscorer.</p>`)}
  ${s.sources.map(x => fold(`${esc(x.name)} <span class="muted small">${x.status === "ok" ? "✓ tjekket" : "⚠ fejl"} ${stamp(x.last_checked)}</span>`, `<p><a href="${esc(x.url)}" rel="noreferrer">Åbn ${esc(x.name)}</a></p><dl class="kv"><dt>Indhold</dt><dd>${esc(x.description)}</dd><dt>Vilkår</dt><dd>${esc(x.terms)}</dd><dt>Seneste nye data</dt><dd>${stamp(x.last_updated)}</dd><dt>Senest tjekket</dt><dd>${stamp(x.last_checked)}</dd><dt>Status</dt><dd>${esc(x.status)}</dd></dl>`)).join("")}
  ${fold("Ikke dækket", `<p>Der er ingen åben kilde, som klart må bruges, til skud på mål, hjørnespark, opstillinger og spillerstatistik i NBA. I fodbold er mål, kort og assists de eneste spillerstatistikker, og kort og assists mangler i Superligaen. Skader i NBA og fodbold er heller ikke med. I cykling mangler etaper, rutens profil og løb uden for WorldTour.</p>`)}${WEB ? fold("Program", `<p>Beregningerne kører med <a href="https://github.com/pyodide/pyodide" rel="noreferrer">Pyodide</a> (MPL-2.0) og <a href="https://numpy.org" rel="noreferrer">NumPy</a> (BSD).</p>`) : ""}`;
}

/* ---------- Ruter, søgning og tema ---------- */
const fail = e => { app.innerHTML = `<h1>Noget gik galt</h1><p class="note">${esc(e.message)}</p><p><a href="#/">Til forsiden</a></p>`; };
const pages = {"": home, kamp: match, hold: team, spiller: player, "min-liste": () => list(), "mine-spil": () => list("spil"), favoritter: favorites, topliste: toplist, guide, nytaarstale: speech, alarm: alarmPage, forslag: suggestions, spillerodds: playerOdds, mere: more, model, historik: historyPage, kilder: sourcesPage};
const TAB = {favoritter: "mere", "mine-spil": "min-liste", kamp: "", hold: "", spiller: "", model: "mere", historik: "mere", kilder: "mere", guide: "mere", alarm: "mere", nytaarstale: "mere"};
async function route() {
  const [p, ...args] = location.hash.replace(/^#\/?/, "").split("/").map(decodeURIComponent);
  document.querySelectorAll("nav a").forEach(a => a.getAttribute("href") === "#/" + (TAB[p] ?? p) ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
  tip.hidden = true;
  turn++;
  app.innerHTML = `<p class="muted">${WEB && !engine.ready ? "Gør beregningerne klar. Første gang hentes ca. 20 MB, så det kan tage lidt tid…" : "Henter…"}</p>`;
  scrollTo(0, 0);
  try { await (pages[p] || home)(...args); } catch (e) { fail(e); }
}
addEventListener("hashchange", route);
const q = $("#q"), hits = $("#hits");
let timer;
q.oninput = () => { clearTimeout(timer); timer = setTimeout(async () => {
  const v = q.value;
  if (v.trim().length < 2) { hits.hidden = true; return; }
  const r = await api("search?q=" + encodeURIComponent(v));
  if (v !== q.value) return;
  hits.innerHTML = r.map(x => `<a href="${esc(url(x.kind, x.key))}">${esc(x.label)}<small>${esc(x.sub)}</small></a>`).join("") || "<p>Ingen resultater</p>";
  hits.hidden = false;
}, 200); };
document.addEventListener("click", e => { if (e.target.closest("#hits a")) q.value = ""; if (e.target !== q) hits.hidden = true; });
const root = document.documentElement, dark = () => root.dataset.theme ? root.dataset.theme === "dark" : matchMedia("(prefers-color-scheme:dark)").matches;
$("#theme").onclick = () => { root.dataset.theme = dark() ? "light" : "dark"; localStorage.setItem("tema", root.dataset.theme); };
route();
