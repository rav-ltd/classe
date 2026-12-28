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
        <li>Your texts are files in a <b>Texteract</b> folder of your Google Drive.</li>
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

  async function giroDoc(name, fn) {
    let c; try { c = await datiAttuali(name); } catch (e) { return { esce: { offline: true } }; }
    const dati = c.dati;
    if (!dati.gdocs) return { esce: { collegato: false } };
    if (inAttesa) return { esce: { occupato: true } };
    if (!inLinea()) return { esce: { offline: true } };
    // senza token (chiesto solo quando c'è da mandare) la rete c'è: niente «Doc: offline», il giro riprova da solo
    // (RAV, 22/12: «non capisco perche di fianco all'icona doc appare la scritta doc offline»)
    if (senzaRete) return { esce: { occupato: true } };
    let r;
    try { r = JSON.parse(await py(fn, await tok(), JSON.stringify(dati.gdocs), JSON.stringify(dati.project || {}))); }
    catch (e) { return { esce: /offline/.test(e.message) ? { offline: true } : { errore: e.message } }; }
    return r.offline || r.errore ? { esce: r } : { r, dati };
  }

  const API = {
    async bootstrap() {
      await pronto; try { await cart(); } catch (e) { }      // senza rete: la cartella si trova dopo
      setTimeout(manda, 2000);
      setTimeout(() => py('pronto').catch(() => { }), 3000);     // scalda Pyodide in sottofondo
      return { file: localStorage.getItem(LS('ultimo')), remoto: true, ia: { on: false }, dati: 'Drive › Texteract' };
    },
    async list(tutti) {
      const n = nascosti();
      let l = [];
      try { l = await elenco(); } catch (e) { if (!/offline/.test(e.message)) throw e; }
      const visti = new Set(l.map(f => f.name));
      for (const m of mNomi()) if (!visti.has(m)) {          // testi solo su questo dispositivo (senza rete, o non ancora inviati)
        const x = mLeggi(m) || {}; const d = x.dati || {};
        l.push({ name: m, title: d.title || m, mtime: d.salvato ? d.salvato + 'Z' : '' });
      }
      return l.filter(f => tutti ? n.has(f.name) : !n.has(f.name)).map(f => ({ name: f.name, title: f.title, mtime: f.mtime ? dataBreve(f.mtime) : '' }));
    },
    async nascondi(name, togli = true) { const n = nascosti(); togli ? n.add(name) : n.delete(name); localStorage.setItem(LS('nascosti'), JSON.stringify([...n])); return true; },
    async create(title) {
      title = String(title || '').trim() || 'Senza titolo';
      const base = title.replace(/[\\/\x00]+/g, '-').replace(/^[ .]+|[ .]+$/g, '').slice(0, 80) || 'Senza titolo';
      const nomi = new Set(mNomi());
      try { (await elenco()).forEach(f => nomi.add(f.name)); } catch (e) { if (!/offline/.test(e.message)) throw e; }
      let nome = base, k = 2;
      while (nomi.has(nome)) nome = `${base} (${k++})`;
      return { name: nome, title };
    },
    async load(name) {
      const x = mLeggi(name);
      let id = null, r = null;
      try { id = (x && x.id) || await idDi(name); if (id) r = await leggiFile(id); }
      catch (e) { if (!x || !/offline/.test(e.message)) throw e; }     // senza rete: la copia locale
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
      const d = { v: 1, title: opts.title || vecchio.title || name, tabLevel: opts.tabLevel || 0, doc: vecchio.doc || null, project, salvato: new Date().toISOString().slice(0, 19) };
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
      const nomeFile = name + '.' + formato;
      scarica(b, nomeFile, formato === 'pdf' ? 'application/pdf' : 'application/vnd.openxmlformats-officedocument.wordprocessingml.document');
      return { ok: true, file: nomeFile, drive: null };
    },
    async docCollega(name, docId) {
      const c = await datiAttuali(name); await codaScritture;
      const r = JSON.parse(await py('collega', await tok(), docId));
      await copia(name, 'prima del collegamento al Doc', c.dati);
      const vecchio = cache[name].dati;
      for (const k of ['lingua', 'obiettivo', 'appunti']) if (vecchio.project && vecchio.project[k] && !(k in r.project)) r.project[k] = vecchio.project[k];
      const d = { ...vecchio, project: r.project, gdocs: r.stato, salvato: new Date().toISOString().slice(0, 19) };
      metti(name, d); await manda();
      return API.load(name);
    },
    async docScollega(name) {
      const c = await datiAttuali(name);
      if (c.dati.gdocs) { const d = { ...c.dati }; delete d.gdocs; metti(name, d); }
      return { ok: true };
    },
    async ripresa(name) {               // il telefono riprende l'app rimasta in sottofondo: il Drive ha una versione più nuova?
      const x = mLeggi(name); if (!x || x.sporco || !x.id || senzaRete || !inLinea() || !(token && Date.now() < scade - 60000)) return { cambiato: false };
      const rv = revDi(await g('GET', `${D}/${x.id}?fields=appProperties,version`));
      return { cambiato: !!x.fuso || rv !== x.base };
    },
    async docSync(name) {               // Texteract → Doc, e basta: il testo aperto non cambia mai (RAV, 28/12)
      const c = await giroDoc(name, 'giro'); if (c.esce) return c.esce;
      const r = c.r;
      if (r.sostituiti && r.sostituiti.length) await copia(name, 'versione del Doc sostituita', r.sostituiti);
      if (r.stato) metti(name, { ...cache[name].dati, gdocs: r.stato });   // solo lo stato del collegamento, sul testo com'è adesso
      return { ora: ora(), scritto: r.scritto, livelli: r.livelli || [], bloccati: r.bloccati || [] };
    },
    async docApri(name) {               // Doc → Texteract, una volta sola all'apertura: propone, decide la pagina
      const c = await giroDoc(name, 'apri'); if (c.esce) return c.esce;
      if (c.r.project) await copia(name, "prima dell'aggiornamento dal Doc", c.dati);
      return { project: c.r.project || null };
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
    async apriDaLink(link) {             // un testo nuovo, con il nome del Doc, collegato al Doc
      const a = await API.accessoDoc(link); if (!a) return null;
      const nome = (await API.create(a.name)).name;
      const d = { v: 1, title: a.name, tabLevel: 0, doc: null, project: { sections: [] }, salvato: new Date().toISOString().slice(0, 19) };
      cache[nome] = { id: null, dati: d, revision: null };       // nel Drive solo se il collegamento riesce
      try { await API.docCollega(nome, a.id); }
      catch (e) { delete cache[nome]; localStorage.removeItem(MK(nome)); throw e; }
      return nome;
    },
    // «Save as Google Doc» (RAV, 22/12: «salvare come doc e associarlo perennemente»): Doc nuovo nella cartella
    // Texteract, nella forma delle matrici, collegato subito; da lì il giro lo tiene uguale al testo
    async salvaComeDoc(name) {
      await manda();
      const c = await datiAttuali(name); await codaScritture;
      if (c.dati.gdocs) throw new Error('This text is already linked to a Google Doc.');
      if (!inLinea()) throw new Error('offline');
      const titolo = String((c.dati.project && c.dati.project.titolo) || c.dati.title || name).trim() || name;
      const r = JSON.parse(await py('salvaComeDoc', await tok(), JSON.stringify(c.dati.project || {}), titolo, await cart()));
      const att = cache[name];
      metti(name, { ...att.dati, gdocs: r.stato }); await manda();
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
    scarica(new TextEncoder().encode(JSON.stringify(d, null, 1)), name + '.json', 'application/json');
    return name + '.json';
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

  window.TEXWEB = {
    API,
    async chiama(fn, args) {
      await pronto;                       // il modo (Google o locale) si sa solo dopo la prima schermata
      const k = fn.replace(/^api_/, '');
      const f = (modo === 'locale' && LOC[k]) || API[k];
      if (!f) return Promise.reject(new Error('Not available in the web version.'));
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
