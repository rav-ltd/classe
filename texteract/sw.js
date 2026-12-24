// Texteract installata (Android, Chrome WebAPK): service worker per aprire l'app anche senza rete.
// Sta in /texteract/sw.js, ambito /texteract/. La versione 83ace2e571 la scrive costruisci.py (stessa V dei ?v= della pagina).
const V = '83ace2e571';
const GUSCIO = 'tex-guscio-' + V;          // pagina e file dell'app: si rinnovano a ogni versione
const PYODIDE = 'tex-pyodide-0.27.2';       // Pyodide da jsDelivr: fisso, cambia solo con la sua versione
const FILE = ['./', 'index.html', 'config.js', 'texweb.js', 'worker.js', 'gdocs.py', 'docx.py', 'matrice.py', 'ponte.py',
  'correttore-fr.json', 'correttore-it.json', 'correttore-en.json',
  'manifest.webmanifest', 'icona-192-v3.png', 'icona-512-v3.png', 'icona-maskable-512-v3.png'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(GUSCIO).then(c => c.addAll(FILE.map(f => new Request(f, { cache: 'reload' })))).then(() => self.skipWaiting()));
});

self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k.startsWith('tex-') && k !== GUSCIO && k !== PYODIDE).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});

// Google (accesso, Drive, Docs, Picker) non passa mai dalla cache: i dati vivono lì.
const maiInCache = u => /(^|\.)google(apis)?\.com$|(^|\.)gstatic\.com$|(^|\.)googleusercontent\.com$/.test(u.hostname);

self.addEventListener('fetch', e => {
  const r = e.request; if (r.method !== 'GET') return;
  const u = new URL(r.url);
  if (maiInCache(u)) return;
  if (u.hostname === 'cdn.jsdelivr.net' && u.pathname.startsWith('/pyodide/')) {
    // Pyodide: dalla cache se c'è, altrimenti dalla rete e poi in cache (circa 10 MB la prima volta).
    // importScripts chiede in modo no-cors: la risposta può essere opaca, e cache.add la rifiuterebbe; put la accetta.
    e.respondWith(caches.open(PYODIDE).then(async c => (await c.match(r)) || fetch(r).then(res => {
      if (res.ok || res.type === 'opaque') c.put(r, res.clone()); return res; })));
    return;
  }
  if (u.origin !== location.origin || !u.pathname.startsWith('/texteract/')) return;
  if (u.pathname.startsWith('/texteract/privacy/')) return;
  // File dell'app: prima la rete (versione fresca), senza rete la cache; i ?v= si ignorano nel confronto.
  // La pagina si chiede con no-cache: GitHub Pages la tiene 10 minuti nella cache HTTP, e il 21/12 il Pixel
  // ha riaperto la versione vecchia dopo una pubblicazione.
  const fresca = r.mode === 'navigate' ? new Request(r, { cache: 'no-cache' }) : r;
  e.respondWith(fetch(fresca).then(res => {
    if (res.ok) { const copia = res.clone(); caches.open(GUSCIO).then(c => c.put(r, copia)); }
    return res;
  }).catch(async () => (await caches.match(r, { ignoreSearch: true }))
    || (r.mode === 'navigate' ? caches.match('index.html', { ignoreSearch: true }) : Response.error())));
});
