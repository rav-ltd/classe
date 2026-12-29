/* Texteract web (rav.ltd/texteract): l'interfaccia è la stessa dell'app del Mac; questo file prende il posto di
   server.py. I testi sono file JSON nella cartella «Texteract» del Drive di chi usa la pagina; l'accesso è con
   l'ambito drive.file (solo i file creati da Texteract o scelti nel selettore di Google). Il ponte con i Google Doc
   e l'Export girano in un Web Worker con Pyodide e gli stessi gdocs.py e docx.py del Mac (worker.js, ponte.py). */
(function () {
  const C = window.TEX_WEB, V = window.TEX_WEB_V || '';
  const LS = k => 'texweb.' + k;
  let token = null, scade = 0, tokenClient = null, attesaToken = null;
  let cartella = null, copie = null;
  const cache = {};               // name -> {id, dati (contenuto del file), revision}
  let codaScritture = Promise.resolve(), inAttesa = 0, ultima = null, errore = null;
  let sbloccaPronto; const pronto = new Promise(r => sbloccaPronto = r);
  // modo «locale» (RAV, 21/12: «alla prima schermata proponi di provare senza google docs, in tal caso crei il tuo
  // file e poi lo salvi in locale o lo esporti»): i testi stanno nel browser (localStorage), si scaricano come .json
  // o si esportano in DOCX; niente Drive, niente Doc, niente PDF (lo fa Google).
  let modo = localStorage.getItem(LS('modo')) || '';

  /* ---------------- accesso a Google ---------------- */
  function caricaScript(src) {
    return new Promise((ok, ko) => { const s = document.createElement('script'); s.src = src; s.async = true; s.onload = ok; s.onerror = () => ko(new Error('Could not load ' + src)); document.head.appendChild(s); });
  }
  // senza rete lo script di Google non si carica: si riprova quando la rete torna (caricaGis)
  function caricaGis() { return caricaScript('https://accounts.google.com/gsi/client').then(() => {
    tokenClient = google.accounts.oauth2.initTokenClient({
      client_id: C.clientId, scope: C.scope, callback: r => {
        const a = attesaToken; attesaToken = null;
        if (r.error || !r.access_token) { a && a.ko(new Error(r.error_description || r.error || 'access refused')); return; }
        if (!google.accounts.oauth2.hasGrantedAllScopes(r, C.scope)) { a && a.ko(new Error('Drive access was not granted.')); return; }
        token = r.access_token; scade = Date.now() + (r.expires_in || 3599) * 1000;
        localStorage.setItem(LS('tok'), JSON.stringify({ token, scade }));
        localStorage.setItem(LS('connesso'), '1');
        ricordaAccount();
        a && a.ok(token);
      },
      error_callback: e => { const a = attesaToken; attesaToken = null; a && a.ko(new Error(e && e.type === 'popup_closed' ? 'The Google window was closed.' : (e && e.message) || 'Google sign-in failed.')); }
    });
  }); }
  let gisPronto = caricaGis();
  // senza rete (app installata sul telefono, RAV 21/12): i testi si aprono e si scrivono dalla copia locale;
  // senzaRete vale finché, partiti senza rete e senza token, la rete non torna
  let senzaRete = false;
  const inLinea = () => navigator.onLine !== false;
  // l'indirizzo dell'ultimo account resta in questo browser e va a Google come login_hint: al rientro niente scelta
  // fra gli account (prova sul Pixel del 22/12: a ogni avvio e ogni ora Google chiedeva quale dei sei account usare)
  function chiediToken(prompt) {      // da chiamare dentro un clic: apre la finestra di Google
    const o = { prompt }, em = localStorage.getItem(LS('account'));
    if (em && !prompt) o.login_hint = em;
    return new Promise((ok, ko) => { attesaToken = { ok, ko }; tokenClient.requestAccessToken(o); });
  }
  function ricordaAccount() {
    fetch('https://www.googleapis.com/drive/v3/about?fields=user(emailAddress)', { headers: { Authorization: 'Bearer ' + token } })
      .then(r => r.ok ? r.json() : null).then(j => { const em = j && j.user && j.user.emailAddress; if (em) localStorage.setItem(LS('account'), em); }).catch(() => { });
  }
  // il token resta in questo browser fino alla scadenza (un'ora): riaprendo l'app entro l'ora niente finestra di Google
  // (chat Android, 22/12: in sessionStorage si perdeva ogni volta che Android chiude l'app)
  try { sessionStorage.removeItem(LS('tok')); const t = JSON.parse(localStorage.getItem(LS('tok')) || 'null'); if (t && t.scade > Date.now() + 120000) { token = t.token; scade = t.scade; } else localStorage.removeItem(LS('tok')); } catch (e) { }

  async function tok() {
    if (token && Date.now() < scade - 60000) return token;
    if (!inLinea()) throw new Error('offline');
    if (senzaRete) {                 // nessun token ancora: solo un'azione dell'utente (aprire un Doc, Save as Google Doc…) chiede Google
      if (!gestoVivo() || !tokenClient) throw new Error('offline');
      await chiediToken(''); senzaRete = false; errore = null; setTimeout(manda, 300); return token;
    }
    await pronto;                    // se scaduto: velo «Continue» e un clic dell'utente
    if (token && Date.now() < scade - 60000) return token;
    if (localStorage.getItem(LS('account'))) {
      if (gestoVivo() && tokenClient) { try { await chiediToken(''); return token; } catch (e) { } }
      else { try { await aspettaGesto(); if (token) return token; } catch (e) { } }
    }
    await chiediDiNuovo();
    return token;
  }
  // RAV, 22/12: «Quando chiudo e riapro la app deve ricordarsi del mio account google». Senza un server il token
  // si chiede soltanto dentro un gesto dell'utente: con un account già noto niente velo, la richiesta parte al primo
  // tocco nell'app (login_hint, nessun prompt: il consenso c'è già, la finestra di Google si apre e si chiude da sola).
  // Se la richiesta fallisce (finestra chiusa, consenso revocato) torna il velo «Continue with Google».
  // RAV, 22/12 (a caselle, chat Android): la finestra di Google solo quando serve. Il tocco che la apre è il primo tocco
  // fuori dai campi di testo dopo che una modifica aspetta di partire (Done della nota, fine di un trascinamento, la
  // nuvoletta); un tocco che guarda soltanto (scorrere, triangolo, pressione lunga senza modifiche) non la apre mai.
  // Il controllo si fa poco dopo il tocco, perché il salvataggio che quel tocco provoca arriva subito dopo: l'attivazione
  // dell'utente in Chrome vale ancora qualche secondo, e la finestra si può aprire.
  const gestoVivo = () => !!(navigator.userActivation && navigator.userActivation.isActive);
  let attesaGesto = null;
  function aspettaGesto() {
    if (attesaGesto) return attesaGesto;
    attesaGesto = new Promise((ok, ko) => {
      let fatto = false;
      const via = () => { document.removeEventListener('click', su, true); document.removeEventListener('pointerup', su, true); document.removeEventListener('touchend', su, true); };
      const utile = () => sporchi().length && !(document.body && document.body.classList.contains('telnota-on'));
      const chiedi = () => {
        if (fatto || !inLinea() || !tokenClient || !utile() || !gestoVivo()) return false;
        fatto = true; via();
        chiediToken('').then(() => { attesaGesto = null; senzaRete = false; errore = null; ok(); setTimeout(manda, 300); },
                             e => { attesaGesto = null; ko(e); });
        return true;
      };
      const su = e => {
        const t = e.target;
        if (t && t.closest && t.closest('textarea, input, [contenteditable="true"], #texweb-velo')) return;   // si sta scrivendo
        [60, 400, 1000].forEach(ms => setTimeout(chiedi, ms));
      };
      document.addEventListener('click', su, true); document.addEventListener('pointerup', su, true); document.addEventListener('touchend', su, true);
    });
    return attesaGesto;
  }

  function velo(html) {
    let v = document.getElementById('texweb-velo');
    if (!v) { v = document.createElement('div'); v.id = 'texweb-velo'; document.body.appendChild(v); }
    v.innerHTML = html; v.hidden = false; return v;
  }
  function togliVelo() { const v = document.getElementById('texweb-velo'); if (v) v.hidden = true; }

  function accoglienza(errMsg) {
    const gia = localStorage.getItem(LS('connesso'));
    const v = velo(`<div class="tw-box">
      <canvas width="150" height="150" class="tw-logo"></canvas>
      <h1>Texteract</h1>
      <p class="tw-sub">A writing desk for long texts: an outline on the left, the text of each section on the right, and a live bridge with Google Docs.</p>
      <ul>
        <li>Your texts are Google Docs, or files in a <b>Texteract</b> folder of your Google Drive.</li>
        <li>Texteract only sees the files it creates and the Google Docs you choose: nothing else in your Drive.</li>
        <li>Link a Doc whose titles are a numbered list and whose section texts are footnotes: Texteract and the Doc stay the same.</li>
        <li>Export to PDF or DOCX; autocorrect for French, Italian and English accents.</li>
      </ul>
      <button class="tw-go">${gia ? 'Continue with Google' : 'Sign in with Google'}</button>
      <div><button class="tw-loc">Try without Google</button></div>
      <p class="tw-small tw-locinfo">Without Google your texts stay in this browser: you can download them as a file, open them again later, and export them to DOCX.</p>
      ${errMsg ? `<p class="tw-err">${errMsg}</p>` : ''}
      <p class="tw-small">Made by Raffaele Alberto Ventura with Claude · <a href="privacy/">Privacy</a></p></div>`);
    try { if (typeof texLogo === 'function') texLogo(v.querySelector('canvas')); } catch (e) { }
    v.querySelector('.tw-loc').onclick = () => { modo = 'locale'; localStorage.setItem(LS('modo'), 'locale'); document.body.classList.add('twloc'); togliVelo(); sbloccaPronto(); };
    v.querySelector('.tw-go').onclick = async () => {
      try { await chiediToken(gia ? '' : 'consent'); modo = 'google'; localStorage.setItem(LS('modo'), 'google'); togliVelo(); sbloccaPronto(); }
      catch (e) { accoglienza(esc(e.message)); }
    };
  }
  let attesaVelo = null;
  function chiediDiNuovo() {           // un solo velo anche se più chiamate aspettano il token
    if (attesaVelo) return attesaVelo;
    attesaVelo = new Promise(ok => {
      const v = velo(`<div class="tw-box"><h1>Texteract</h1><p class="tw-sub">${sporchi().length ? 'Your changes are saved on this device. Continue with Google to send them to Drive.' : 'The Google session has expired. Your text is safe in this window.'}</p><button class="tw-go">Continue with Google</button></div>`);
      v.querySelector('.tw-go').onclick = async () => { try { await gisPronto; await chiediToken(''); togliVelo(); attesaVelo = null; ok(); } catch (e) { } };
    });
    return attesaVelo;
  }
  const esc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

  /* ---------------- Drive ---------------- */
  async function g(metodo, url, corpo, opz = {}) {
    const t = await tok();
    const h = { Authorization: 'Bearer ' + t };
    if (corpo !== undefined && !(corpo instanceof Blob) && typeof corpo !== 'string') { corpo = JSON.stringify(corpo); h['Content-Type'] = 'application/json'; }
    if (opz.ctype) h['Content-Type'] = opz.ctype;
    let r;
    try { r = await fetch(url, { method: metodo, headers: h, body: corpo }); }
    catch (e) { throw new Error('offline'); }
    if (r.status === 401) { token = null; localStorage.removeItem(LS('tok')); return g(metodo, url, corpo, opz); }
    if (!r.ok) { let m = ''; try { m = (await r.json()).error.message; } catch (e) { } throw new Error('Drive ' + r.status + (m ? ': ' + m : '')); }
    if (opz.testo) return r.text();
    return r.status === 204 ? {} : r.json();
  }
  const D = 'https://www.googleapis.com/drive/v3/files', U = 'https://www.googleapis.com/upload/drive/v3/files';
  const q = s => encodeURIComponent(s);

  async function trovaCartella(nome, madre) {
    const k = LS('cart.' + (madre || 'root') + '.' + nome);
    const id = localStorage.getItem(k);
    if (id) { try { const f = await g('GET', `${D}/${id}?fields=id,trashed`); if (!f.trashed) return id; } catch (e) { } }
    const cond = `name='${nome}' and mimeType='application/vnd.google-apps.folder' and trashed=false` + (madre ? ` and '${madre}' in parents` : ` and 'root' in parents`);
    const l = await g('GET', `${D}?q=${q(cond)}&fields=files(id)&spaces=drive`);
    let nid = l.files && l.files[0] && l.files[0].id;
    if (!nid) nid = (await g('POST', `${D}?fields=id`, { name: nome, mimeType: 'application/vnd.google-apps.folder', parents: madre ? [madre] : ['root'] })).id;
    localStorage.setItem(k, nid); return nid;
  }
  async function cart() { if (!cartella) cartella = await trovaCartella('Texteract'); return cartella; }
  async function cartCopie() { if (!copie) copie = await trovaCartella('Copie', await cart()); return copie; }

  async function elenco() {
    const c = await cart();
    const l = await g('GET', `${D}?q=${q(`'${c}' in parents and trashed=false and mimeType='application/json'`)}&fields=files(id,name,modifiedTime,version,appProperties)&orderBy=modifiedTime desc&pageSize=500&spaces=drive`);
    return (l.files || []).filter(f => f.name.endsWith('.json')).map(f => ({ id: f.id, name: f.name.slice(0, -5), title: (f.appProperties && f.appProperties.titolo) || f.name.slice(0, -5), mtime: f.modifiedTime, version: f.version }));
  }
  async function idDi(name) {
    if (cache[name] && cache[name].id) return cache[name].id;
    const f = (await elenco()).find(x => x.name === name);
    return f ? f.id : null;
  }
  async function leggiFile(id) {
    const [meta, testo] = await Promise.all([g('GET', `${D}/${id}?fields=appProperties,version`), g('GET', `${D}/${id}?alt=media`, undefined, { testo: true })]);
    let dati = {}; try { dati = JSON.parse(testo); } catch (e) { }
    return { dati, revision: revDi(meta) };
  }
  // revisione: un contrassegno scritto da Texteract nelle proprietà del file, nella stessa richiesta del contenuto
  // (la «version» del Drive cresce anche dopo, da sola, e darebbe falsi conflitti)
  const revDi = m => (m.appProperties && m.appProperties.rev) || ('v' + m.version);
  async function scriviFile(name, dati, id, revScelta) {
    const corpo = JSON.stringify(dati, null, 1);
    const rev = revScelta || Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
    const meta = { appProperties: { titolo: String(dati.title || name).slice(0, 100), rev, texteract: '1' } };
    if (!id) Object.assign(meta, { name: name + '.json', mimeType: 'application/json', parents: [await cart()] });
    const b = 'texweb' + Date.now();
    const multi = `--${b}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n${JSON.stringify(meta)}\r\n--${b}\r\nContent-Type: application/json\r\n\r\n${corpo}\r\n--${b}--`;
    const r = await g(id ? 'PATCH' : 'POST', `${U}${id ? '/' + id : ''}?uploadType=multipart&fields=id`, multi, { ctype: 'multipart/related; boundary=' + b });
    return { id: r.id, revision: rev };
  }
  async function copia(name, etichetta, dati) {
    try {
      name = etich(name);
      const d = new Date(), p = n => String(n).padStart(2, '0');
      const nome = `${name} ${etichetta} ${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}.json`;
      const meta = { name: nome, mimeType: 'application/json', parents: [await cartCopie()] };
      const b = 'texweb' + Date.now();
      await g('POST', `${U}?uploadType=multipart&fields=id`, `--${b}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n${JSON.stringify(meta)}\r\n--${b}\r\nContent-Type: application/json\r\n\r\n${JSON.stringify(dati, null, 1)}\r\n--${b}--`, { ctype: 'multipart/related; boundary=' + b });
    } catch (e) { console.warn('copia', e); }
  }
  function inCoda(f) {                  // le scritture sul Drive una alla volta, nell'ordine
    inAttesa++;
    const p = codaScritture.then(f);
    codaScritture = p.then(() => { inAttesa--; ultima = new Date(); errore = null; }, e => { inAttesa--; errore = e.message; });
    return p;
  }
  /* ---------------- copia locale e coda verso il Drive (modo Google) ----------------
     Come la coda del Mac (RAV, 21/12, app installata sul telefono): ogni testo aperto o salvato ha una copia nel
     browser (localStorage, chiavi texweb.ofl.<nome>: {id, dati, rev, base, baseP, fuso, sporco}); il salvataggio scrive
     subito la copia e il Drive la riceve dopo, in coda, riprovando con attese crescenti. «base» è la revisione del
     Drive dell'ultimo scambio riuscito: se al momento dell'invio il Drive ne ha un'altra, il testo è cambiato su un
     altro dispositivo e le due versioni si uniscono (`fondi`), senza domande e senza toccare il testo aperto. */
  const MK = n => LS('ofl.' + n);
  const mLeggi = n => { try { return JSON.parse(localStorage.getItem(MK(n)) || 'null'); } catch (e) { return null; } };
  function mScrivi(n, x) {
    try { localStorage.setItem(MK(n), JSON.stringify(x)); }
    catch (e) { throw new Error('The browser storage is full: the text could not be kept on this device.'); }
  }
  const mNomi = () => Object.keys(localStorage).filter(k => k.startsWith(LS('ofl.'))).map(k => k.slice(LS('ofl.').length));
  const sporchi = () => mNomi().filter(n => { const x = mLeggi(n); return x && x.sporco; });
  const nuovoRev = () => Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
  /* Niente conflitti (RAV, 28/12: «idem per android dove ricevo continuamente messaggi di conflitti di versioni»). Il Drive
     si legge solo all'apertura; all'invio, se vi si trova una versione altrui, si uniscono le due a partire dall'ultima
     comune («baseP», il progetto che la pagina conosceva all'ultimo scambio): di ogni sezione, titolo o Abstract vale chi
     l'ha cambiato; se l'hanno cambiato tutti e due vale questo dispositivo, e la versione del Drive resta in Copie. Il
     testo aperto non si tocca: «fuso» ricorda che il Drive ha qualcosa in più, che la pagina prende alla prossima apertura.
     Le revisioni nostre si riconoscono da «inviando», scelta prima dell'invio (24/12: risposta persa con la rete che cade). */
  const stessiDati = (a, b) => !!a && !!b && (a.title || '') === (b.title || '') && JSON.stringify(a.project || {}) === JSON.stringify(b.project || {});
  /*FONDI*/
  function fondi(base, mia, altra) {
    const ug = (a, b) => JSON.stringify(a === undefined ? null : a) === JSON.stringify(b === undefined ? null : b);
    const tre = (b, m, a) => ug(m, b) || (b === undefined && !m) ? a : m;                      // non cambiata qui: vale l'altra
    const tit = s => String(s.title || '').trim();
    function coppie(b, x) {                                         // per ogni sezione di b, quella di x: stesso titolo in ordine, poi per posto
      const n = b.length, k = x.length, L = Array.from({ length: n + 1 }, () => new Array(k + 1).fill(0));
      for (let i = n - 1; i >= 0; i--) for (let j = k - 1; j >= 0; j--) L[i][j] = tit(b[i]) === tit(x[j]) ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
      const out = new Array(n).fill(-1); let i = 0, j = 0, i0 = 0, j0 = 0;
      const buco = (i1, j1) => { if (i1 - i0 === j1 - j0) for (let q = 0; q < i1 - i0; q++) out[i0 + q] = j0 + q; };   // rinominate
      while (i < n && j < k) {
        if (tit(b[i]) === tit(x[j])) { buco(i, j); out[i] = j; i++; j++; i0 = i; j0 = j; }
        else if (L[i + 1][j] >= L[i][j + 1]) i++; else j++;
      }
      buco(n, k); return out;
    }
    function campi(b, m, a, salta) {
      const out = {};
      for (const c of new Set([...Object.keys(m), ...Object.keys(a)])) if (!salta.includes(c)) { const v = tre(b[c], m[c], a[c]); if (v !== undefined) out[c] = v; }
      return out;
    }
    function lista(B, M, A) {
      if (ug(M, B)) return A; if (ug(A, B) || ug(A, M)) return M;
      const bm = coppie(B, M), ba = coppie(B, A), diM = new Map(), diA = new Map();
      bm.forEach((j, i) => { if (j >= 0) diM.set(j, i); }); ba.forEach((j, i) => { if (j >= 0) diA.set(j, i); });
      const out = [];                                               // {s, b: posto in B, a: posto in A}
      M.forEach((m, j) => {
        const i = diM.get(j);
        if (i === undefined) {                                      // nuova qui; se è nuova e uguale anche di là, una sola volta
          const q = A.findIndex((x, y) => !diA.has(y) && ug(x, m) && !out.some(o => o.a === y));
          out.push({ s: m, a: q < 0 ? undefined : q }); return;
        }
        const a = ba[i] >= 0 ? A[ba[i]] : null;
        if (!a) { if (!ug(m, B[i])) out.push({ s: m }); return; }   // tolta di là: resta solo se cambiata qui
        out.push({ a: ba[i], s: { ...campi(B[i], m, a, ['sections']), sections: lista(B[i].sections || [], m.sections || [], a.sections || []) } });
      });
      A.forEach((a, y) => {
        if (out.some(o => o.a === y)) return;
        const i = diA.get(y);
        if (i !== undefined && (bm[i] >= 0 || ug(a, B[i]))) return; // tolta qui e intatta di là (o già trattata sopra)
        let p = -1; for (let z = y - 1; z >= 0 && p < 0; z--) p = out.findIndex(o => o.a === z);
        out.splice(p + 1, 0, { s: a, a: y });                       // nuova di là, dopo quella che le sta prima
      });
      return out.map(o => o.s);
    }
    base = base || {}; altra = altra || {};
    return { ...campi(base, mia, altra, ['sections']), sections: lista(base.sections || [], mia.sections || [], altra.sections || []) };
  }
  /*FINE FONDI*/
  const avviso = t => { try { window.TEXTEL && window.TEXTEL.avvisa(t); } catch (e) { } };
  function unisci(x, altra) {              // x: copia locale; altra: dati del Drive. Senza una base comune vale la versione locale
    const d = { ...x.dati, project: x.baseP ? fondi(x.baseP, x.dati.project || {}, altra.project || {}) : (x.dati.project || {}) };
    const mio = x.dati.gdocs, suo = altra.gdocs;                    // stato del collegamento al Doc: il giro più recente
    if (mio && suo && mio.docId === suo.docId && String(suo.ora || '') > String(mio.ora || '')) d.gdocs = suo;
    return d;
  }
  function ricorda(name, id, dati, rev) {   // dopo una lettura dal Drive: copia pulita
    mScrivi(name, { id, dati, rev, base: rev, sporco: false });
    cache[name] = { id, dati, revision: rev };
  }
  function metti(name, dati) {        // ogni scrittura passa da qui: copia locale, poi coda
    const x = mLeggi(name) || {}, rev = nuovoRev();
    if (dDoc(name)) {                 // il testo vive nel Google Doc: qui la copia per lavorare, e il giro la manda
      if (x.rev && cache[name] && cache[name].revision && x.rev !== cache[name].revision && !stessiDati(x.dati, dati)) copia(name, "versione di un'altra scheda", x.dati);
      mScrivi(name, { ...x, dati, rev, sporco: true }); cache[name] = { id: null, dati, revision: rev };
      clearTimeout(tManda); tManda = setTimeout(manda, 2500);
      return rev;
    }
    const id = x.id || (cache[name] && cache[name].id) || null;
    // un'altra scheda dello stesso browser ha scritto nel frattempo: vale questa, l'altra versione resta in Copie
    if (x.rev && cache[name] && cache[name].revision && x.rev !== cache[name].revision && !stessiDati(x.dati, dati)) copia(name, "versione di un'altra scheda", x.dati);
    // «baseP»: il progetto dell'ultimo scambio, da cui si uniscono le versioni; resta quello finché l'invio non riesce
    const baseP = x.sporco || x.fuso ? x.baseP : x.dati && x.dati.project;
    mScrivi(name, { id, dati, rev, base: x.base || null, baseP, fuso: !!x.fuso, sporco: true, inviando: x.inviando || null, fusoInvio: !!x.fusoInvio });
    cache[name] = { id, dati, revision: rev };
    clearTimeout(tManda); tManda = setTimeout(manda, 2500);
    return rev;
  }
  /* ---------------- il Google Doc è l'unico testo (RAV, 29/12: «Sì, solo il Doc») ----------------
     Un testo collegato a un Doc non ha più un .json nel Drive: si chiama «doc:<id>», ha per titolo il nome del Google Doc e
     il browser ne tiene solo la copia per lavorare senza rete (texweb.ofl.doc:<id>: {dati, rev, sporco, extra, idExtra}).
     Ciò che cambia qui va nel Doc con il giro; ciò che cambia nel Doc, da qualunque dispositivo, arriva all'apertura con il
     confronto a tre sulla base di questo dispositivo (dati.gdocs). Colori, lingua, obiettivo, blocchi con note e sezioni
     senza titolo, che il Doc non sa tenere, stanno in un piccolo file «Texteract/Extra/<id>.json». I Doc di Texteract si
     riconoscono dalla proprietà texteract=1. I testi non collegati restano file .json. */
  const dDoc = n => String(n).startsWith('doc:'), idD = n => String(n).slice(4), collegato = d => !!(d && d.gdocs && d.gdocs.docId);
  const conToken = () => inLinea() && !senzaRete && !!token && Date.now() < scade - 60000;
  const leggiJ = (k, v) => { try { return JSON.parse(localStorage.getItem(LS(k)) || 'null') || v; } catch (e) { return v; } };
  const scriviJ = (k, v) => localStorage.setItem(LS(k), JSON.stringify(v));
  const vero = n => { const a = leggiJ('alias', {}); for (let k = 0; k < 5 && a[n]; k++) n = a[n]; return n; };   // nome di prima -> nome di adesso
  function alias(da, a) { const l = leggiJ('alias', {}); delete l[a]; if (da && da !== a) l[da] = a; scriviJ('alias', l); if (da && localStorage.getItem(LS('ultimo')) === da) localStorage.setItem(LS('ultimo'), a); }
  function etich(n) {                  // nome leggibile, per i file scaricati e le copie
    if (!dDoc(n)) return n;
    const x = mLeggi(n), d = (x && x.dati) || (cache[n] && cache[n].dati) || {};
    return String((d.gdocs && d.gdocs.titoloDoc) || d.title || 'Google Doc').replace(/[\\/\x00]+/g, '-').slice(0, 80);
  }
  const metaDoc = id => g('GET', `${D}/${id}?fields=id,name,appProperties,trashed`);
  const segnaDoc = (id, si) => g('PATCH', `${D}/${id}?fields=id`, { appProperties: { texteract: si ? '1' : null } });
  let cartellaExtra = null;
  async function leggiExtra(docId) {   // {id, dati} o null
    const l = await g('GET', `${D}?q=${q(`appProperties has { key='extraDi' and value='${docId}' } and trashed=false`)}&fields=files(id)&spaces=drive`);
    const id = l.files && l.files[0] && l.files[0].id; if (!id) return null;
    let dati = null; try { dati = JSON.parse(await g('GET', `${D}/${id}?alt=media`, undefined, { testo: true })); } catch (e) { if (/offline/.test(e.message)) throw e; }
    return { id, dati };
  }
  async function scriviExtra(docId, id, dati) {
    const meta = { appProperties: { extraDi: docId } };
    if (!id) { if (!cartellaExtra) cartellaExtra = await trovaCartella('Extra', await cart()); Object.assign(meta, { name: docId + '.json', mimeType: 'application/json', parents: [cartellaExtra] }); }
    const b = 'texweb' + Date.now();
    return (await g(id ? 'PATCH' : 'POST', `${U}${id ? '/' + id : ''}?uploadType=multipart&fields=id`, `--${b}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n${JSON.stringify(meta)}\r\n--${b}\r\nContent-Type: application/json\r\n\r\n${JSON.stringify(dati)}\r\n--${b}--`, { ctype: 'multipart/related; boundary=' + b })).id;
  }
  async function prendi(docId) {       // il testo intero dal Google Doc: prima apertura su questo dispositivo
    const r = JSON.parse(await py('collega', await tok(), docId)), ex = await leggiExtra(docId);
    if (ex && ex.dati) r.project = JSON.parse(await py('conExtra', JSON.stringify(r.project), JSON.stringify(ex.dati)));
    const n = 'doc:' + docId, rev = nuovoRev();
    const dati = { v: 1, title: r.stato.titoloDoc || 'Google Doc', tabLevel: (ex && ex.dati && ex.dati.tabLevel) || 0, doc: null, project: r.project, gdocs: r.stato, salvato: new Date().toISOString().slice(0, 19) };
    mScrivi(n, { id: null, dati, rev, sporco: false, extra: (ex && ex.dati) || null, idExtra: (ex && ex.id) || null });
    cache[n] = { id: null, dati, revision: rev }; alias(null, n);
    return n;
  }
  const passaggi = {}, copiati = new Set();
  function passa(name) { return passaggi[name] || (passaggi[name] = passa1(name).finally(() => { delete passaggi[name]; })); }
  async function passa1(name) {        // da un testo collegato con il suo .json (fino al 29/12) al solo Doc; il .json va in Copie
    const x = mLeggi(name), id = (x && x.id) || await idDi(name);
    let altro = null;
    if (id) { try { altro = await leggiFile(id); } catch (e) { if (!/404/.test(e.message)) throw e; } }
    const dati0 = x && x.sporco ? x.dati : (altro && altro.dati) || (x && x.dati), docId = dati0.gdocs.docId, n = 'doc:' + docId;
    const m = await metaDoc(docId), fatto = !!(m.appProperties && m.appProperties.texteract);
    const pulito = async d => ({ ...d, title: m.name, project: JSON.parse(await py('pulisci', JSON.stringify(d.project || {}))) });
    if (fatto) {                       // un altro dispositivo l'ha già passato: vale il Doc, più ciò che qui non era ancora partito
      if (!mLeggi(n)) {
        if (x && x.sporco) mScrivi(n, { id: null, dati: await pulito(x.dati), rev: nuovoRev(), sporco: true, extra: null, idExtra: null });
        else await prendi(docId);
      }
    } else {
      let d = dati0;
      if (x && x.sporco && altro && altro.revision !== x.base && altro.revision !== x.inviando && !stessiDati(altro.dati, x.dati)) d = unisci(x, altro.dati);
      if (!copiati.has(name)) { await copia(name, 'prima del passaggio al solo Google Doc', d); copiati.add(name); }
      d = await pulito(d); d.gdocs = { ...d.gdocs, titoloDoc: m.name, imponi: true };    // i livelli del testo passano nel Doc
      mScrivi(n, { id: null, dati: d, rev: nuovoRev(), sporco: true, extra: null, idExtra: null });
      try { await segnaDoc(docId, true); } catch (e) { localStorage.removeItem(MK(n)); throw e; }      // non riuscito: resta com'era
      // da qui vale il Doc; se il .json non si sposta resta dov'è, fuori dall'elenco
      if (id) try { await g('PATCH', `${D}/${id}?addParents=${await cartCopie()}&removeParents=${await cart()}&fields=id`, { name: name + ' (.json prima del solo Google Doc).json' }); } catch (e) { console.warn(e.message); }
    }
    delete cache[n]; localStorage.removeItem(MK(name)); delete cache[name];
    const nn = nascosti(); if (nn.has(name)) { nn.delete(name); nn.add(n); scriviJ('nascosti', [...nn]); }
    alias(name, n);
    return n;
  }
  let codaGiri = Promise.resolve();
  function giroD(name) { const p = codaGiri.then(() => giro1(name)); codaGiri = p.catch(() => { }); return p; }
  async function giro1(name) {         // Texteract → Doc, un giro alla volta; ciò che si scrive intanto resta da mandare
    const x = mLeggi(name); if (!x || !collegato(x.dati)) return { collegato: false };
    const st = x.dati.gdocs;
    if (!x.sporco && !st.verifica && !st.imponi && st.livelli_ok !== false && !(st.vuote_chiavi || []).length) return { scritto: 0 };
    let r;
    try {
      r = JSON.parse(await py('giro', await tok(), JSON.stringify(st), JSON.stringify(x.dati.project || {}), JSON.stringify(x.extra || null)));
      if (r.offline || r.errore) return r;
      if (r.sostituiti && r.sostituiti.length) await copia(name, 'versione del Doc sostituita', r.sostituiti);
      let y = mLeggi(name) || x, idExtra = x.idExtra, extra = x.extra;
      if (r.stato) {                   // subito su disco: la base di ciò che nel Doc è già scritto
        y = { ...y, dati: { ...y.dati, gdocs: r.stato } }; mScrivi(name, y); if (cache[name]) cache[name].dati = y.dati;
      }
      if (r.extra) {
        const ora = await leggiExtra(idD(name)), di = (ora && ora.dati) || null;
        const u = JSON.parse(await py('extraUnito', JSON.stringify(x.dati.project || {}), JSON.stringify(di), JSON.stringify(x.extra || null)));
        u.tabLevel = x.dati.tabLevel || 0;
        idExtra = await scriviExtra(idD(name), ora && ora.id, u); extra = r.extra;
      }
      y = mLeggi(name) || y;
      mScrivi(name, { ...y, extra, idExtra, sporco: y.rev !== x.rev }); ultima = new Date();
      return r;
    } catch (e) { return /offline/.test(e.message) ? { offline: true } : { errore: e.message }; }
  }

  let mandando = false, tManda = null, prove = 0;
  async function manda() {
    clearTimeout(tManda); tManda = null;
    if (mandando || modo !== 'google') return;
    if (!sporchi().length) { errore = null; return; }
    if (!inLinea()) { errore = 'offline'; return; }
    if (senzaRete || !(token && Date.now() < scade - 60000) && localStorage.getItem(LS('account'))) {
      senzaRete = true; errore = 'offline';           // nuvoletta in attesa; il token al primo tocco utile
      aspettaGesto().catch(() => { chiediDiNuovo().then(() => { senzaRete = false; errore = null; manda(); }); });
      return;
    }
    mandando = true;
    try {
      for (let giro = 0; giro < 5; giro++) {
        const lista = sporchi();
        if (!lista.length) break;
        for (const n of lista) {
          const x = mLeggi(n); if (!x || !x.sporco) continue;
          if (dDoc(n) || collegato(x.dati)) {      // testo collegato: niente .json, va dritto nel Google Doc
            const r = await giroD(dDoc(n) ? n : await passa(n));
            if (r.offline) throw new Error('offline'); if (r.errore) throw new Error(r.errore);
            continue;
          }
          inAttesa++;
          try {
            const id = x.id || await idDi(n);
            let invio = x.dati, fuso = false;
            if (id) {
              const m = await g('GET', `${D}/${id}?fields=appProperties,version,modifiedTime,lastModifyingUser(displayName)`), rv = revDi(m);
              const nostra = rv === x.base || rv === x.inviando;
              if (!nostra || x.fuso || (rv === x.inviando && x.fusoInvio)) {   // il Drive ha qualcosa che la pagina non conosce
                const altra = await leggiFile(id);
                if (!stessiDati(altra.dati, x.dati)) {
                  if (!nostra) {
                    console.info('Texteract: «' + n + '» cambiato altrove (base ' + x.base + ', Drive ' + rv + ', ' + m.modifiedTime + '): versioni unite');
                    await copia(n, 'versione di un altro dispositivo', altra.dati);
                  }
                  invio = unisci(x, altra.dati);
                  fuso = !stessiDati(invio, x.dati);
                  if (fuso && !nostra) avviso('This text was also changed on another device: the changes were merged, and you will see them when you reopen it.');
                }
              }
            }
            const revNuova = nuovoRev();
            mScrivi(n, { ...(mLeggi(n) || x), inviando: revNuova, fusoInvio: fuso });   // se la risposta si perde, il giro dopo la riconosce
            const w = await scriviFile(n, invio, id, revNuova);
            const y = mLeggi(n) || x, fatto = { id: w.id, base: w.revision, baseP: fuso || y.rev !== x.rev ? x.dati.project : undefined, fuso, inviando: null, fusoInvio: false };
            if (y.rev === x.rev) mScrivi(n, { dati: x.dati, rev: x.rev, sporco: false, ...fatto });
            else mScrivi(n, { ...y, ...fatto });   // salvato di nuovo durante l'invio: resta in coda
            if (cache[n]) cache[n].id = w.id;
            ultima = new Date();
          } finally { inAttesa--; }
        }
      }
      prove = 0;
      errore = null;
    } catch (e) {
      errore = /offline/.test(e.message) ? 'offline' : e.message;
      prove++; tManda = setTimeout(manda, Math.min(120000, 10000 * 2 ** Math.min(prove - 1, 4)));
    } finally { mandando = false; }
  }
  addEventListener('online', () => {
    if (modo !== 'google') return;
    if (token && Date.now() < scade - 60000) senzaRete = false;
    if (!tokenClient) gisPronto = caricaGis();
    gisPronto.then(() => manda(), () => { });
  });
  addEventListener('offline', () => { if (modo === 'google') errore = 'offline'; });

  async function datiAttuali(name) {
    if (!cache[name]) { const x = mLeggi(name); if (x) cache[name] = { id: x.id, dati: x.dati, revision: x.rev }; }
    if (!cache[name] && dDoc(name)) await prendi(idD(name));
    if (!cache[name]) { const id = await idDi(name); if (!id) throw new Error('The text «' + name + '» is not in Drive.'); const r = await leggiFile(id); cache[name] = { id, ...r }; }
    return cache[name];
  }
  const hm = d => String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
  const ora = () => hm(new Date());

  /* ---------------- Picker ---------------- */
  let pickerPronto = null;
  function picker(tipo, fileId) {
    if (!pickerPronto) pickerPronto = caricaScript('https://apis.google.com/js/api.js').then(() => new Promise(ok => gapi.load('picker', ok)));
    return pickerPronto.then(() => tok()).then(t => new Promise(ok => {
      const P = google.picker;
      const vista = fileId ? new P.DocsView(P.ViewId.DOCS).setFileIds(fileId).setMode(P.DocsViewMode.LIST)
        : tipo === 'doc' ? new P.DocsView(P.ViewId.DOCUMENTS).setMode(P.DocsViewMode.LIST)
        : new P.DocsView(P.ViewId.DOCS).setMimeTypes('application/json').setMode(P.DocsViewMode.LIST);
      new P.PickerBuilder().addView(vista).setOAuthToken(t).setDeveloperKey(C.apiKey).setAppId(C.appId)
        .setTitle(fileId ? 'Allow Texteract to open this Doc: select it and click Select' : tipo === 'doc' ? 'Choose the Google Doc to link' : 'Choose a Texteract file (.json)')
        .setCallback(d => { if (d.action === P.Action.PICKED) ok(d.docs[0]); else if (d.action === P.Action.CANCEL) ok(null); })
        .build().setVisible(true);
    }));
  }

  /* ---------------- il Worker con Pyodide ---------------- */
  let worker = null, wid = 0; const wAttese = {};
  function py(fn, ...args) {
    if (!worker) {
      worker = new Worker('worker.js?v=' + V);
      worker.onmessage = e => { const a = wAttese[e.data.id]; delete wAttese[e.data.id]; if (!a) return; e.data.error !== undefined ? a.ko(new Error(e.data.error)) : a.ok(e.data.ok); };
      worker.onerror = e => { Object.values(wAttese).forEach(a => a.ko(new Error('Python worker: ' + (e.message || 'error')))); };
    }
    return new Promise((ok, ko) => { const id = ++wid; wAttese[id] = { ok, ko }; worker.postMessage({ id, fn, args }); });
  }
  function scarica(byte, nome, tipo) {
    const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([byte], { type: tipo })); a.download = nome;
    document.body.appendChild(a); a.click(); setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 4000);
  }

  /* ---------------- le funzioni di server.py ---------------- */
  const nascosti = () => { try { return new Set(JSON.parse(localStorage.getItem(LS('nascosti')) || '[]')); } catch (e) { return new Set(); } };
  const dataBreve = iso => { const d = new Date(iso), p = n => String(n).padStart(2, '0'); return `${p(d.getDate())}/${p(d.getMonth() + 1)} ${p(d.getHours())}:${p(d.getMinutes())}`; };

  const API = {
    async bootstrap() {
      await pronto; try { await cart(); } catch (e) { }      // senza rete: la cartella si trova dopo
      setTimeout(manda, 2000);
      setTimeout(() => py('pronto').catch(() => { }), 3000);     // scalda Pyodide in sottofondo
      return { file: localStorage.getItem(LS('ultimo')), remoto: true, ia: { on: false }, dati: 'Drive › Texteract' };
    },
    async list(tutti) {
      const n = nascosti(), mappa = leggiJ('docDi', {});          // mappa: file .json -> Doc a cui è collegato ('' se nessuno)
      let l = [], docs = [], inRete = false;
      try {
        let j;
        [j, docs] = await Promise.all([elenco(), g('GET', `${D}?q=${q("appProperties has { key='texteract' and value='1' } and mimeType='application/vnd.google-apps.document' and trashed=false")}&fields=files(id,name,modifiedTime)&orderBy=modifiedTime desc&pageSize=500&spaces=drive`).then(r => r.files || [])]);
        inRete = true;
        await Promise.all(j.map(async f => { if (mappa[f.id] === undefined) { const d = (await leggiFile(f.id)).dati; mappa[f.id] = (d.gdocs && d.gdocs.docId) || ''; } }));
        scriviJ('docDi', Object.fromEntries(j.map(f => [f.id, mappa[f.id]])));
        const gia = new Set(docs.map(d => d.id));
        for (const f of j) {
          const d = mappa[f.id]; if (d && gia.has(d)) continue;      // già passato al solo Doc
          if (d) try { f.title = (await metaDoc(d)).name; } catch (e) { }
          l.push(f);
        }
        l = docs.map(d => ({ name: 'doc:' + d.id, title: d.name, mtime: d.modifiedTime })).concat(l).sort((a, b) => String(b.mtime).localeCompare(String(a.mtime)));
      } catch (e) { if (!/offline/.test(e.message)) throw e; }
      const visti = new Set(l.map(f => f.name));
      for (const m of mNomi()) if (!visti.has(m)) {          // testi solo su questo dispositivo (senza rete, o non ancora inviati)
        const x = mLeggi(m) || {}; const d = x.dati || {};
        if (inRete && dDoc(m) && !x.sporco) continue;         // Doc tolto dal Drive o non più collegato
        l.push({ name: m, title: (d.gdocs && d.gdocs.titoloDoc) || d.title || m, mtime: d.salvato ? d.salvato + 'Z' : '' });
      }
      return l.filter(f => tutti ? n.has(f.name) : !n.has(f.name)).map(f => ({ name: f.name, title: f.title, mtime: f.mtime ? dataBreve(f.mtime) : '' }));
    },
    async nascondi(name, togli = true) { const n = nascosti(); togli ? n.add(name) : n.delete(name); localStorage.setItem(LS('nascosti'), JSON.stringify([...n])); return true; },
    async create(title) {
      title = String(title || '').trim() || 'Senza titolo';
      const base = title.replace(/[\\/\x00]+/g, '-').replace(/^[ .]+|[ .]+$/g, '').slice(0, 80) || 'Senza titolo';
      const nomi = new Set([...mNomi(), ...Object.keys(leggiJ('alias', {}))]);
      try { (await elenco()).forEach(f => nomi.add(f.name)); } catch (e) { if (!/offline/.test(e.message)) throw e; }
      let nome = base, k = 2;
      while (nomi.has(nome)) nome = `${base} (${k++})`;
      return { name: nome, title };
    },
    async load(name) {
      if (dDoc(name)) {                // la copia di qui, subito; le novità del Doc le chiede la pagina con docApri
        let x = mLeggi(name);
        if (!x) { await prendi(idD(name)); x = mLeggi(name); }
        cache[name] = { id: null, dati: x.dati, revision: x.rev }; localStorage.setItem(LS('ultimo'), name);
        const d = x.dati;
        return { project: d.project || { sections: [] }, tabLevel: d.tabLevel || 0, revision: x.rev, title: d.gdocs.titoloDoc || d.title, name, doc: null, gdoc: d.gdocs.url };
      }
      const x = mLeggi(name);
      let id = null, r = null;
      // se il passaggio non riesce il testo si apre come prima, e si riprova al prossimo giro
      const prova = async () => { try { return await API.load(await passa(name)); } catch (e) { console.warn('passaggio al solo Doc rinviato: ' + e.message); return null; } };
      if (x && collegato(x.dati) && conToken()) { const p = await prova(); if (p) return p; }
      try { id = (x && x.id) || await idDi(name); if (id) r = await leggiFile(id); }
      catch (e) { if (!x || !/offline/.test(e.message)) throw e; }     // senza rete: la copia locale
      if (r && collegato(r.dati) && !(x && collegato(x.dati))) { const p = await prova(); if (p) return p; }
      if (r && x && x.sporco) {                                     // modifiche di qui non ancora inviate: si uniscono a ciò che ha il Drive
        let y = { ...x, id };
        const nostra = r.revision === x.base || r.revision === x.inviando;
        if ((!nostra || x.fuso || (r.revision === x.inviando && x.fusoInvio)) && !stessiDati(r.dati, x.dati)) {
          if (!nostra) await copia(name, 'versione di un altro dispositivo', r.dati);
          y = { ...y, dati: unisci(x, r.dati) };
        }
        y = { ...y, rev: nuovoRev(), base: r.revision, baseP: r.dati.project, fuso: false, inviando: null, fusoInvio: false };
        mScrivi(name, y);
        cache[name] = { id, dati: y.dati, revision: y.rev };
        manda();
      } else if (r) {
        ricorda(name, id, r.dati, r.revision);
      } else if (x) cache[name] = { id: x.id, dati: x.dati, revision: x.rev };
      else throw new Error('The text «' + name + '» is not in Drive.');
      localStorage.setItem(LS('ultimo'), name);
      const d = cache[name].dati;
      return { project: d.project || { sections: [] }, tabLevel: d.tabLevel || 0, revision: cache[name].revision, title: d.title || name, name, doc: d.doc || null, gdoc: d.gdocs ? d.gdocs.url : null };
    },
    async save(name, project, baseRevision, opts) {
      opts = opts || {};
      const x = mLeggi(name), c = cache[name] || (x && { id: x.id, dati: x.dati, revision: x.rev });
      const vecchio = (c && c.dati) || {};
      const d = { v: 1, title: (collegato(vecchio) && vecchio.gdocs.titoloDoc) || opts.title || vecchio.title || name, tabLevel: opts.tabLevel || 0, doc: vecchio.doc || null, project, salvato: new Date().toISOString().slice(0, 19) };
      if (vecchio.gdocs) d.gdocs = vecchio.gdocs;
      const rev = metti(name, d);
      localStorage.setItem(LS('ultimo'), name);
      return { ok: true, revision: rev };
    },
    async sync() { await manda(); await codaScritture; return { su: { ok: true }, giu: { ok: true } }; },
    async syncStato() {
      const n = sporchi().length;
      return { remoto: true, coda: Math.max(n, inAttesa), ultima: ultima && hm(ultima), errore: errore || (n && (!inLinea() || senzaRete) ? 'offline' : null) };
    },
    async batteria() {
      try { const b = await navigator.getBattery(); if (b.charging && b.level === 1 && b.chargingTime === 0 && b.dischargingTime === Infinity) return null;
        return { carica: Math.round(b.level * 100), stato: b.charging ? (b.level >= 1 ? 'Full' : 'Charging') : 'Discharging' }; } catch (e) { return null; }
    },
    async spegni() { return { sync: { ok: true, saltata: true } }; },
    async esporta(name, formato) {
      const c = await datiAttuali(name); await codaScritture;
      const titolo = (c.dati.project && c.dati.project.titolo) || c.dati.title || name;
      const b = await py('esporta', await tok(), JSON.stringify(cache[name].dati.project || {}), titolo, formato);
      const nomeFile = etich(name) + '.' + formato;
      scarica(b, nomeFile, formato === 'pdf' ? 'application/pdf' : 'application/vnd.openxmlformats-officedocument.wordprocessingml.document');
      return { ok: true, file: nomeFile, drive: null };
    },
    async docCollega(name, docId) {     // il testo prende il contenuto del Doc e da qui vive lì; quello di prima va in Copie
      const c = await datiAttuali(name), id = c.id || (dDoc(name) ? null : await idDi(name)); await codaScritture;
      await copia(name, 'prima del collegamento al Doc', c.dati);
      const n = await prendi(docId), x = mLeggi(n), v = c.dati.project || {};
      let agg = false;
      for (const k of ['lingua', 'obiettivo', 'appunti']) if (v[k] && !(k in x.dati.project)) { x.dati.project[k] = v[k]; agg = true; }
      if (agg) { mScrivi(n, x); cache[n] = { id: null, dati: x.dati, revision: x.rev }; metti(n, x.dati); }
      await segnaDoc(docId, true);
      if (id) await g('PATCH', `${D}/${id}?addParents=${await cartCopie()}&removeParents=${await cart()}&fields=id`, {});
      if (name !== n) { localStorage.removeItem(MK(name)); delete cache[name]; alias(name, n); }
      return API.load(n);
    },
    async docScollega(name) {           // il testo torna un file .json; il Doc resta nel Drive
      const c = await datiAttuali(name);
      if (!c.dati.gdocs) return { ok: true };
      const d = { ...c.dati }; delete d.gdocs;
      const nuovo = (await API.create(d.title)).name;
      metti(nuovo, d); await manda();
      if (dDoc(name)) { try { await segnaDoc(idD(name), false); } catch (e) { } }
      localStorage.removeItem(MK(name)); delete cache[name]; alias(name, nuovo);
      return { ok: true };
    },
    async ripresa(name) {               // il telefono riprende l'app rimasta in sottofondo: il Drive ha una versione più nuova?
      if (dDoc(name)) return { cambiato: false };       // ci pensa docApri
      const x = mLeggi(name); if (!x || x.sporco || !x.id || senzaRete || !inLinea() || !(token && Date.now() < scade - 60000)) return { cambiato: false };
      const rv = revDi(await g('GET', `${D}/${x.id}?fields=appProperties,version`));
      return { cambiato: !!x.fuso || rv !== x.base };
    },
    async docSync(name) {               // Texteract → Doc, e basta: il testo aperto non cambia mai (RAV, 28/12)
      const c = await datiAttuali(name); if (!collegato(c.dati)) return { collegato: false };
      if (!inLinea()) return { offline: true };
      if (!conToken()) { if (sporchi().length) manda(); return { ora: ora(), scritto: 0 }; }   // il token si chiede al primo tocco utile
      let r;
      try { r = await giroD(dDoc(name) ? name : await passa(name)); } catch (e) { return /offline/.test(e.message) ? { offline: true } : { errore: e.message }; }
      return r.offline || r.errore || r.collegato === false ? r : { ora: ora(), scritto: r.scritto, livelli: r.livelli || [], bloccati: r.bloccati || [] };
    },
    async docApri(name) {               // Doc → Texteract, una volta sola all'apertura: propone, decide la pagina
      let c = await datiAttuali(name); if (!collegato(c.dati)) return { collegato: false };
      if (!inLinea()) return { offline: true };
      if (!conToken()) return { senzaToken: true, del: c.dati.salvato ? dataBreve(c.dati.salvato + 'Z') : '' };
      try {
        if (!dDoc(name)) return { riapri: await passa(name) };
        await codaGiri;
        const x = mLeggi(name) || {}; c = { dati: x.dati };
        const ex = await leggiExtra(idD(name)), di = (ex && ex.dati) || null;
        const r = JSON.parse(await py('apri', await tok(), JSON.stringify(c.dati.gdocs), JSON.stringify(c.dati.project || {}), JSON.stringify(di), JSON.stringify(x.extra || null)));
        if (r.offline || r.errore) return r;
        if (r.titolo) { const y = mLeggi(name); y.dati.title = r.titolo; y.dati.gdocs.titoloDoc = r.titolo; mScrivi(name, y); if (cache[name]) cache[name].dati = y.dati; }
        if (r.project) { extraVisti[name] = di; await copia(name, "prima dell'aggiornamento dal Doc", c.dati); }
        return { project: r.project || null, titolo: r.titolo };
      } catch (e) { return /offline/.test(e.message) ? { offline: true } : { errore: e.message }; }
    },
    async docPreso(name) {              // la pagina ha preso ciò che docApri proponeva: gli extra dell'altro dispositivo sono anche i suoi
      const x = mLeggi(name); if (x && name in extraVisti) { x.extra = extraVisti[name]; delete extraVisti[name]; mScrivi(name, x); }
      return true;
    },
    async accedi() {                    // dal tocco su «Update from the Google Doc»
      if (!conToken()) { if (!tokenClient) await gisPronto; await chiediToken(''); senzaRete = false; errore = null; }
      await manda(); await codaGiri; return true;
    },
    // link incollato (RAV, 21/12: «permetti di aprire google docs da link copiato»). Con drive.file Texteract apre
    // un Doc solo se è suo o se è stato scelto nel selettore: se il Doc non è ancora autorizzato, il selettore si apre
    // su quel solo Doc (setFileIds) e basta un clic su «Select».
    async accessoDoc(link) {
      const s = String(link || '').trim();
      const m = s.match(/\/d\/([A-Za-z0-9_-]{20,})/) || s.match(/[?&]id=([A-Za-z0-9_-]{20,})/) || s.match(/^([A-Za-z0-9_-]{20,})$/);
      if (!m) throw new Error('This is not a Google Doc link.');
      const id = m[1];
      const prova = () => g('GET', `${D}/${id}?fields=id,name,mimeType`);
      let f; try { f = await prova(); } catch (e) {
        if (/offline/.test(e.message)) throw e;
        const p = await picker('doc', id);
        if (!p) return null;
        if (p.id !== id) throw new Error('A different file was selected.');
        f = await prova();
      }
      if (f.mimeType !== 'application/vnd.google-apps.document') throw new Error('The link is not a Google Doc.');
      return { id, name: f.name };
    },
    async apriDaLink(link) {             // un Google Doc: si apre così com'è, senza un file accanto
      const a = await API.accessoDoc(link); if (!a) return null;
      const n = 'doc:' + a.id;
      if (!mLeggi(n)) await prendi(a.id);
      await segnaDoc(a.id, true); alias(null, n);
      const nn = nascosti(); if (nn.delete(n)) scriviJ('nascosti', [...nn]);
      return n;
    },
    // «Save as Google Doc» (RAV, 22/12: «salvare come doc e associarlo perennemente»): Doc nuovo nella cartella
    // Texteract, nella forma delle matrici, collegato subito; da lì il giro lo tiene uguale al testo
    async salvaComeDoc(name) {
      await manda();
      const c = await datiAttuali(name); await codaScritture;
      name = vero(name); if (c.dati.gdocs) throw new Error('This text is already linked to a Google Doc.');
      if (!inLinea()) throw new Error('offline');
      const titolo = String((c.dati.project && c.dati.project.titolo) || c.dati.title || name).trim() || name;
      const r = JSON.parse(await py('salvaComeDoc', await tok(), JSON.stringify(c.dati.project || {}), titolo, await cart()));
      const att = cache[name], n = 'doc:' + r.stato.docId, id = (mLeggi(name) || {}).id || att.id;
      metti(n, { ...att.dati, title: r.stato.titoloDoc || titolo, gdocs: r.stato }); await segnaDoc(r.stato.docId, true);
      if (id) await g('PATCH', `${D}/${id}?addParents=${await cartCopie()}&removeParents=${await cart()}&fields=id`, {});
      localStorage.removeItem(MK(name)); delete cache[name]; alias(name, n); await manda();
      return { url: r.stato.url, uguale: r.uguale };
    },
    async scegliDoc() { const f = await picker('doc'); return f ? f.id : null; },
    async importa() {                     // un .json di Texteract scelto nel Drive (per esempio dalla cartella del Mac) diventa un testo qui
      const f = await picker('json'); if (!f) return null;
      const testo = await g('GET', `${D}/${f.id}?alt=media`, undefined, { testo: true });
      let dati; try { dati = JSON.parse(testo); } catch (e) { throw new Error('This file is not a Texteract text.'); }
      if (!dati || !dati.project) throw new Error('This file is not a Texteract text.');
      const nome = (await API.create(dati.title || f.name.replace(/\.json$/, ''))).name;
      delete dati.gdocs;
      metti(nome, dati);
      return nome;
    },
    async esci() {
      try { if (token) google.accounts.oauth2.revoke(token, () => { }); } catch (e) { }
      token = null; localStorage.removeItem(LS('tok')); localStorage.removeItem(LS('connesso')); localStorage.removeItem(LS('modo')); localStorage.removeItem(LS('account')); location.reload();
    }
  };

  /* ---------------- modo locale: i testi nel browser ---------------- */
  const LK = n => LS('loc.' + n);
  const locNomi = () => Object.keys(localStorage).filter(k => k.startsWith(LS('loc.'))).map(k => k.slice(LS('loc.').length));
  const locLeggi = n => { try { return JSON.parse(localStorage.getItem(LK(n)) || 'null'); } catch (e) { return null; } };
  function locScrivi(n, dati) {
    const rev = Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
    try { localStorage.setItem(LK(n), JSON.stringify({ dati, rev })); }
    catch (e) { throw new Error('The browser storage is full: download your texts as files and remove some from the list.'); }
    ultima = new Date(); return rev;
  }
  const soloGoogle = () => Promise.reject(new Error('This needs Google: sign in with Google from the File window.'));
  const LOC = {
    async bootstrap() { setTimeout(() => py('pronto').catch(() => { }), 3000); return { file: localStorage.getItem(LS('ultimo')), remoto: false, ia: { on: false }, dati: 'this browser' }; },
    async list(tutti) {
      const n = nascosti();
      return locNomi().map(name => { const x = locLeggi(name) || {}; const d = x.dati || {}; return { name, title: d.title || name, salvato: d.salvato || '' }; })
        .filter(f => tutti ? n.has(f.name) : !n.has(f.name)).sort((a, b) => b.salvato.localeCompare(a.salvato))
        .map(f => ({ name: f.name, title: f.title, mtime: f.salvato ? dataBreve(f.salvato + 'Z') : '' }));
    },
    nascondi: (...a) => API.nascondi(...a),
    async create(title) {
      title = String(title || '').trim() || 'Senza titolo';
      const base = title.replace(/[\\/\x00]+/g, '-').replace(/^[ .]+|[ .]+$/g, '').slice(0, 80) || 'Senza titolo';
      const nomi = new Set(locNomi()); let nome = base, k = 2;
      while (nomi.has(nome)) nome = `${base} (${k++})`;
      return { name: nome, title };
    },
    async load(name) {
      const x = locLeggi(name); if (!x) throw new Error('The text «' + name + '» is not in this browser.');
      localStorage.setItem(LS('ultimo'), name);
      const d = x.dati;
      return { project: d.project || { sections: [] }, tabLevel: d.tabLevel || 0, revision: x.rev, title: d.title || name, name, doc: null, gdoc: null };
    },
    async save(name, project, baseRevision, opts) {
      opts = opts || {};
      const x = locLeggi(name), vecchio = (x && x.dati) || {};
      if (x && baseRevision && x.rev !== baseRevision) return { conflict: true, revision: x.rev };
      const d = { v: 1, title: opts.title || vecchio.title || name, tabLevel: opts.tabLevel || 0, doc: null, project, salvato: new Date().toISOString().slice(0, 19) };
      const rev = locScrivi(name, d); localStorage.setItem(LS('ultimo'), name);
      return { ok: true, revision: rev };
    },
    async sync() { return { su: { ok: true }, giu: { ok: true } }; },
    async syncStato() { return { remoto: false }; },
    batteria: () => API.batteria(),
    spegni: () => API.spegni(),
    async esporta(name, formato) {
      if (formato !== 'docx') throw new Error('PDF is made by Google: sign in with Google, or export to DOCX.');
      const x = locLeggi(name); if (!x) throw new Error('No text open.');
      const titolo = (x.dati.project && x.dati.project.titolo) || x.dati.title || name;
      const b = await py('esporta', '', JSON.stringify(x.dati.project || {}), titolo, 'docx');
      scarica(b, name + '.docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document');
      return { ok: true, file: name + '.docx', drive: null };
    },
    async docSync() { return { collegato: false }; },
    async docApri() { return { collegato: false }; },
    async docPreso() { return true; },
    async accedi() { return true; },
    async ripresa() { return { cambiato: false }; },
    docCollega: soloGoogle, docScollega: soloGoogle, scegliDoc: soloGoogle, accessoDoc: soloGoogle, apriDaLink: soloGoogle, importa: soloGoogle, salvaComeDoc: soloGoogle
  };

  /* ---------------- file su questo computer (tutti e due i modi) ---------------- */
  async function datiPerFile(name) {
    if (modo === 'locale') { const x = locLeggi(name); if (!x) throw new Error('No text open.'); return x.dati; }
    const c = await datiAttuali(name); const d = { ...c.dati }; delete d.gdocs; return d;
  }
  API.scaricaFile = async name => {
    const d = await datiPerFile(name);
    scarica(new TextEncoder().encode(JSON.stringify(d, null, 1)), etich(name) + '.json', 'application/json');
    return etich(name) + '.json';
  };
  API.apriFileLocale = () => new Promise((ok, ko) => {
    const inp = document.createElement('input'); inp.type = 'file'; inp.accept = '.json,application/json';
    inp.onchange = async () => {
      const f = inp.files && inp.files[0]; if (!f) return ok(null);
      try {
        let dati; try { dati = JSON.parse(await f.text()); } catch (e) { throw new Error('This file is not a Texteract text.'); }
        if (!dati || !dati.project) throw new Error('This file is not a Texteract text.');
        delete dati.gdocs;
        const c = await TEXWEB.chiama('api_create', [dati.title || f.name.replace(/\.json$/i, '')]);
        dati.title = dati.title || c.title;
        if (modo === 'locale') locScrivi(c.name, dati);
        else metti(c.name, dati);
        ok(c.name);
      } catch (e) { ko(e); }
    };
    inp.click();
  });
  API.passaAGoogle = () => { localStorage.setItem(LS('modo'), 'google'); location.reload(); };
  API.modo = () => modo;

  const extraVisti = {}, SENZA_NOME = new Set(['create', 'accessoDoc', 'apriDaLink']);
  window.TEXWEB = {
    API,
    async chiama(fn, args) {
      await pronto;                       // il modo (Google o locale) si sa solo dopo la prima schermata
      const k = fn.replace(/^api_/, '');
      const f = (modo === 'locale' && LOC[k]) || API[k];
      if (!f) return Promise.reject(new Error('Not available in the web version.'));
      if (modo !== 'locale' && typeof args[0] === 'string' && !SENZA_NOME.has(k)) args = [vero(args[0]), ...args.slice(1)];
      const r = await f(...args);
      if (k === 'bootstrap' && !r.file && window.texSplashVia) window.texSplashVia();   // nessun testo da caricare: via il logo
      return r;
    }
  };
  const noai = () => document.body && document.body.classList.add('noai');   // niente IA nella versione web
  document.body ? noai() : document.addEventListener('DOMContentLoaded', noai);
  window.addEventListener('beforeunload', e => { if (inAttesa) { e.preventDefault(); e.returnValue = ''; } });

  const segnaLoc = () => document.body && document.body.classList.toggle('twloc', modo === 'locale');
  document.body ? segnaLoc() : document.addEventListener('DOMContentLoaded', segnaLoc);
  if (modo === 'locale') sbloccaPronto();
  const partiSenzaRete = () => { senzaRete = true; errore = 'offline'; sbloccaPronto(); };
  // account già noto e testi già nel dispositivo: si parte senza velo dalla copia locale, il token arriva al primo tocco
  const partiSenzaToken = () => { senzaRete = true; errore = null; sbloccaPronto(); setTimeout(manda, 500); };
  gisPronto.then(() => {
    if (modo === 'locale') return;
    if (token) sbloccaPronto();
    else if (modo === 'google' && !inLinea() && mNomi().length) partiSenzaRete();
    else if (modo === 'google' && localStorage.getItem(LS('account')) && mNomi().length) partiSenzaToken();
    else if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => accoglienza());
    else accoglienza();
  }, e => {
    if (modo === 'locale') return;
    if (modo === 'google' && mNomi().length) return partiSenzaRete();     // Google non raggiungibile: si lavora sulla copia locale
    velo(`<div class="tw-box"><h1>Texteract</h1><p class="tw-err">Google sign-in could not be loaded. Check the connection and reload the page.</p></div>`); });
})();
