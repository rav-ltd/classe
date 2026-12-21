// Texteract web: Pyodide con gdocs.py, docx.py e ponte.py (gli stessi file dell'app del Mac).
self.TEXV = new URL(location.href).searchParams.get('v') || '';
importScripts('https://cdn.jsdelivr.net/pyodide/v0.27.2/full/pyodide.js');
const pronto = (async () => {
  const py = await loadPyodide();
  for (const f of ['gdocs.py', 'docx.py', 'matrice.py', 'ponte.py']) {
    const t = await (await fetch(f + '?v=' + self.TEXV)).text();
    py.FS.writeFile('/home/pyodide/' + f, t);
  }
  py.runPython('import sys; sys.path.insert(0, "/home/pyodide"); import ponte');
  return py;
})();
self.onmessage = async e => {
  const { id, fn, args } = e.data;
  try {
    const py = await pronto;
    const ponte = py.pyimport('ponte');
    let r = ponte[fn](...args);
    if (r && r.toJs) { const b = r.toJs(); r.destroy(); self.postMessage({ id, ok: b }, [b.buffer]); return; }
    self.postMessage({ id, ok: r });
  } catch (err) {
    self.postMessage({ id, error: String(err && err.message || err).split('\n').filter(Boolean).slice(-1)[0] });
  }
};
