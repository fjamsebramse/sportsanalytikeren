/* Webudgavens motor: kører appens egen Python-kode i browseren. */
const root = new URL("..", self.location);
let py, tag;

async function get(path) {
  const r = await fetch(new URL(path, root), {cache: "no-cache"});
  if (!r.ok) throw new Error(`${path} kunne ikke hentes (${r.status})`);
  return r;
}
async function database(mine, force) {
  const r = await get("data/sport.db.gz"), t = r.headers.get("etag") || r.headers.get("last-modified");
  if (!force && t && t === tag) return false;
  const bytes = new Uint8Array(await r.arrayBuffer());
  py.globals.set("packed", py.toPy(bytes));
  py.globals.set("mine", mine || undefined);
  py.runPython("web.load(bytes(packed), mine); packed = None");
  tag = t;
  return true;
}
const mine = () => py.runPython("web.export_mine()");

async function init({runtime, numpy, mine: saved}) {
  const dir = new URL(runtime + "/", root).href;
  const code = get("data/app.zip").then(r => r.arrayBuffer());
  code.catch(() => {});
  const {loadPyodide} = await import(dir + "pyodide.mjs");
  py = await loadPyodide({indexURL: dir, env: {SPORT_DB: "/data/sport.db", HOME: "/home/pyodide"}});
  await py.loadPackage(dir + numpy, {messageCallback: () => {}});
  py.unpackArchive(await code, "zip", {extractDir: "/kode"});
  py.runPython("import sys; sys.path.insert(0, '/kode'); from app import web");
  await database(saved, true);
}
// Én ad gangen: en ny database må ikke komme midt i en beregning.
let queue = Promise.resolve();
self.onmessage = ({data: m}) => { queue = queue.then(() => run(m)); };
async function run(m) {
  if (m.init) {
    try { await init(m.init); postMessage({ready: true, mine: mine()}); }
    catch (e) { postMessage({failed: String(e.message || e).trim().split("\n").pop().slice(0, 200)}); }
    return;
  }
  try {
    if (m.refresh) {
      const changed = await database(mine()).catch(() => false);
      return postMessage({id: m.id, ok: true, data: changed, mine: changed ? mine() : undefined});
    }
    if (m.backup) return postMessage({id: m.id, ok: true, data: mine()});
    if (m.restore != null) {
      py.globals.set("text", m.restore);
      const error = py.runPython("try:\n    web.import_mine(text); e = ''\nexcept ValueError as x:\n    e = str(x)\ne");
      return postMessage({id: m.id, ok: !error, data: error, mine: mine()});
    }
    const f = py.globals.get("web").handle, r = f(m.path, m.method, m.body ?? undefined), [ok, data] = r.toJs();
    r.destroy(); f.destroy();
    postMessage({id: m.id, ok, data, mine: m.method !== "GET" && m.path !== "estimate" ? mine() : undefined});
  } catch (e) {
    console.error(e);
    postMessage({id: m.id, ok: false, data: "Beregningen mislykkedes. Prøv igen"});
  }
}
