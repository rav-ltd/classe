"""Ponte diretto Texteract <-> Google Docs (RAV, 20/12: «vorrei potere in ogni momento intervenire su google docs»).

Forma del Doc (scelta di RAV, «come il Doc di prova»): ogni sezione è una voce dell'elenco numerato
(livello dell'elenco = livello della sezione, 0-3) e il suo testo sta nella nota a piè di pagina della voce.

- `leggi(doc)`: JSON dell'API Docs -> voci con gli indici (UTF-16) per scrivere.
- `voci_da_progetto(project)`: progetto di Texteract -> voci (livello, titolo, testo).
- `progetto_da_voci(voci)`: il contrario.
- `confronta(base, locale, remoto)`: confronto a tre; dice che cosa mandare al Doc, che cosa
  prendere dal Doc e quali sezioni sono cambiate da tutte e due le parti (conflitti).
- `richieste_*`: le richieste di `documents.batchUpdate`, calcolate dalla fine all'inizio del Doc.
- `Docs`: accesso all'API con il token di rclone (letto dal server, mai stampato).

Il testo usa i segni di Texteract: _corsivo_, **grassetto**, ==giallo==; le righe d'elenco
iniziano con «– » (quattro spazi per livello), come in doc2mds.py.
"""
import copy, json, re, difflib, urllib.request, urllib.parse, time, configparser
from datetime import datetime
from pathlib import Path

GIALLO = {'red': 1, 'green': 0.9490196, 'blue': 0.0}
LISTA_RE = re.compile(r'^( *)(–|-|•|\d{1,3}[.)]) (.*)$')


def u16(s):
    return len(s.encode('utf-16-le')) // 2


# ------------------------------------------------------------------ lettura del Doc

def _giallo(st):
    c = st.get('backgroundColor', {}).get('color', {}).get('rgbColor')
    return bool(c) and c.get('red', 0) > .9 and c.get('green', 0) > .8 and c.get('blue', 0) < .5


def _marca(pezzi):
    s = ''
    for t, it, bd, hl in pezzi:
        core = t.strip()
        if not core:
            s += t; continue
        a, z = t[:len(t) - len(t.lstrip())], t[len(t.rstrip()):]
        if it: core = '_' + core + '_'
        if bd: core = '**' + core + '**'
        if hl: core = '==' + core + '=='
        s += a + core + z
    for m in ('__', '****', '===='):
        s = s.replace(m, '')
    for m in ('==', '**'):
        s = s.replace(m + ' ' + m, ' ')
    return s


def _pezzi(p):
    out = []
    for r in p['elements']:
        if 'textRun' not in r:
            continue
        t = r['textRun']['content'].replace('\n', '')
        st = r['textRun'].get('textStyle', {})
        if t:
            out.append((t, bool(st.get('italic')), bool(st.get('bold')), _giallo(st)))
    return out


def testo_nota(contenuto):
    righe = []
    for e in contenuto:
        p = e.get('paragraph')
        if not p:
            continue
        riga = _marca(_pezzi(p)).strip()
        if not riga:
            continue
        if p.get('bullet'):
            riga = '    ' * p['bullet'].get('nestingLevel', 0) + '– ' + riga
        righe.append(riga)
    return '\n'.join(righe)


def leggi(doc):
    """Voci del Doc nell'ordine: dict con key, level, title, text, start, end, tend (fine del titolo), fid, fend."""
    if 'content' in doc and 'tabs' not in doc:
        doc = doc['content']
    tab = doc['tabs'][0]['documentTab'] if 'tabs' in doc else doc
    fns = tab.get('footnotes', {})
    voci, visti = [], {}
    for e in tab['body']['content']:
        p = e.get('paragraph')
        if not p or not p.get('bullet'):
            continue
        refs = [r for r in p['elements'] if 'footnoteReference' in r]
        titolo = ' '.join(''.join(r['textRun']['content'] for r in p['elements'] if 'textRun' in r).split())
        if not titolo:
            continue
        tend = refs[0]['startIndex'] if refs else e['endIndex'] - 1
        # il titolo finisce prima della nota o del fine paragrafo; gli spazi in coda restano fuori
        v = {'level': min(p['bullet'].get('nestingLevel', 0), 3), 'title': titolo, 'start': e['startIndex'],
             'end': e['endIndex'], 'tend': tend, 'fid': None, 'fend': None, 'text': ''}
        if refs:
            fid = refs[0]['footnoteReference']['footnoteId']
            c = fns.get(fid, {}).get('content', [])
            v.update(fid=fid, fend=c[-1]['endIndex'] if c else 1,
                     text='\n'.join(t for t in (testo_nota(fns.get(r['footnoteReference']['footnoteId'], {}).get('content', []))
                                               for r in refs) if t))
            v['key'] = 'fn:' + fid
        else:
            n = visti.get(titolo, 0); visti[titolo] = n + 1
            v['key'] = 't:%s#%d' % (titolo, n)
        voci.append(v)
    return voci


def voci_vuote(doc):
    """Le voci vuote dell'elenco dei titoli (punto senza testo né nota), che `leggi` salta. La chiave dice dove stanno: la
    voce non vuota che le precede e il loro ordine dopo di essa, così resta uguale da un giro all'altro se nessuno tocca il Doc."""
    if 'content' in doc and 'tabs' not in doc:
        doc = doc['content']
    tab = doc['tabs'][0]['documentTab'] if 'tabs' in doc else doc
    voci = leggi(doc)
    corpo = tab['body']['content']
    fine = corpo[-1]['endIndex'] if corpo else 0
    out, n, prima = [], 0, None
    for e in corpo:
        p = e.get('paragraph')
        if not p or not p.get('bullet'):
            continue
        dopo = [v for v in voci if v['start'] < e['startIndex']]
        k = dopo[-1]['key'] if dopo else '-'
        if k != prima:
            prima, n = k, 0
        testo = ''.join(r.get('textRun', {}).get('content', '') for r in p['elements'])
        if testo.strip() or any('footnoteReference' in r for r in p['elements']) or e['endIndex'] >= fine:
            continue
        out.append({'key': '%s#%d' % (k, n), 'start': e['startIndex'], 'end': e['endIndex']}); n += 1
    return out


def inizi(doc):
    """Numero di partenza dell'elenco dei titoli per i livelli 0-3 (RAV, 20/12: «se nell'elenco … i numeri iniziano da x
    (ad esempio da 0) tu rispettalo in texteract»). Dalle proprietà dell'elenco della prima voce; 1 se mancano."""
    if 'content' in doc and 'tabs' not in doc:
        doc = doc['content']
    tab = doc['tabs'][0]['documentTab'] if 'tabs' in doc else doc
    for e in tab['body']['content']:
        b = (e.get('paragraph') or {}).get('bullet')
        if b and ''.join(r.get('textRun', {}).get('content', '') for r in e['paragraph']['elements']).strip():
            liv = tab.get('lists', {}).get(b.get('listId'), {}).get('listProperties', {}).get('nestingLevels', [])
            # l'API omette i valori 0: un livello che c'è ma senza startNumber parte da 0 (visto nel Doc di RAV, 20/12)
            return [int(liv[i].get('startNumber', 0)) if i < len(liv) else 1 for i in range(4)]
    return [1, 1, 1, 1]


RANGO = {'TITLE': 0, 'HEADING_1': 1, 'HEADING_2': 2, 'HEADING_3': 3, 'HEADING_4': 4, 'HEADING_5': 5, 'HEADING_6': 6}


def intestazione(doc):
    """Il titolo generale: il paragrafo con lo stile più alto (Titolo, poi Titolo 1, 2…) fuori dall'elenco.

    RAV, 20/12: «il titolo generale e quello gia nel doc con il livello di stile piu alto».
    Senza stili di titolo: il primo paragrafo non vuoto prima dell'elenco.
    """
    if 'content' in doc and 'tabs' not in doc:
        doc = doc['content']
    tab = doc['tabs'][0]['documentTab'] if 'tabs' in doc else doc
    meglio, primo, lista = None, None, False
    for e in tab['body']['content']:
        p = e.get('paragraph')
        if not p:
            continue
        if p.get('bullet'):
            lista = True; continue
        t = ' '.join(''.join(r['textRun']['content'] for r in p['elements'] if 'textRun' in r).split())
        if not t:
            continue
        v = {'text': t, 'start': e['startIndex'], 'end': e['endIndex']}
        r = RANGO.get(p.get('paragraphStyle', {}).get('namedStyleType'))
        if r is not None and (meglio is None or r < meglio[0]):
            meglio = (r, v)
        if primo is None and not lista:
            primo = v
    return meglio[1] if meglio else primo


def richieste_intestazione(rt, testo):
    """Riscrive il titolo generale (rt = intestazione(doc) o None)."""
    if rt:
        rq = [{'insertText': {'location': {'index': rt['start']}, 'text': testo}}]
        if rt['end'] - 1 > rt['start']:
            rq.append({'deleteContentRange': {'range': {'startIndex': rt['start'] + u16(testo),
                                                        'endIndex': rt['end'] - 1 + u16(testo)}}})
        return rq
    n = u16(testo) + 1
    return [{'insertText': {'location': {'index': 1}, 'text': testo + '\n'}},
            {'deleteParagraphBullets': {'range': {'startIndex': 1, 'endIndex': 1 + n}}},
            {'updateParagraphStyle': {'range': {'startIndex': 1, 'endIndex': 1 + n},
                                      'paragraphStyle': {'namedStyleType': 'HEADING_2', 'indentStart': {'magnitude': 0, 'unit': 'PT'},
                                                         'indentFirstLine': {'magnitude': 0, 'unit': 'PT'}},
                                      'fields': 'namedStyleType,indentStart,indentFirstLine'}}]


def zona_abstract(doc):
    """L'Abstract: i paragrafi fra il titolo generale (o l'inizio del Doc) e la prima voce dell'elenco.

    RAV, 20/12: «se nel doc esiste del testo scritto prima dell'elenco, finisce in una sezione che viene definita "Abstract"».
    Restituisce {'text', 'a', 'b', 'ok'}: a e b delimitano paragrafi interi; ok è falso se la zona contiene altro
    che testo (tabelle, immagini, note, interruzioni): allora Texteract la legge ma non la riscrive. None senza elenco.
    """
    if 'content' in doc and 'tabs' not in doc:
        doc = doc['content']
    tab = doc['tabs'][0]['documentTab'] if 'tabs' in doc else doc
    corpo = tab['body']['content']
    b = next((e['startIndex'] for e in corpo if (e.get('paragraph') or {}).get('bullet')), None)
    if b is None:
        return None
    rt = intestazione(doc)
    a = rt['end'] if rt and rt['end'] <= b else 1
    righe, ok = [], True
    for e in corpo:
        if e.get('endIndex', 0) <= a or e.get('startIndex', 0) >= b:
            continue
        p = e.get('paragraph')
        if not p:
            ok = False; continue
        if any('textRun' not in r for r in p['elements']):
            ok = False
        riga = _marca(_pezzi(p)).strip()
        if riga:
            righe.append(riga)
    return {'text': '\n'.join(righe), 'a': a, 'b': b, 'ok': ok}


def richieste_abstract(za, testo):
    """Riscrive l'Abstract (za = zona_abstract(doc)): toglie i paragrafi della zona e mette il testo nuovo, in stile normale."""
    a, b = za['a'], za['b']
    rq = []
    if b > a:
        rq.append({'deleteContentRange': {'range': {'startIndex': a, 'endIndex': b}}})
    piano, stili, _ = analizza(testo, elenchi_veri=False)
    if not piano.strip():
        return rq
    n = u16(piano)
    rq.append({'insertText': {'location': {'index': a}, 'text': piano + '\n'}})
    rng = {'startIndex': a, 'endIndex': a + n}
    rq.append({'deleteParagraphBullets': {'range': rng}})
    rq.append({'updateParagraphStyle': {'range': rng, 'paragraphStyle': {'namedStyleType': 'NORMAL_TEXT',
                                        'indentStart': {'magnitude': 0, 'unit': 'PT'}, 'indentFirstLine': {'magnitude': 0, 'unit': 'PT'}},
                                        'fields': 'namedStyleType,indentStart,indentFirstLine'}})
    rq.append({'updateTextStyle': {'range': rng, 'textStyle': {'weightedFontFamily': {'fontFamily': 'Cambria'}, 'baselineOffset': 'NONE'},
                                   'fields': 'weightedFontFamily,baselineOffset'}})      # prima del grassetto, che azzera
    rq.append({'updateTextStyle': {'range': rng, 'textStyle': {}, 'fields': 'bold,italic,backgroundColor'}})
    for da, z, campo in stili:
        rq.append(_stile(None, a + da, a + z, campo))
    return rq


# ------------------------------------------------------------------ scheda «Appunti» (Scratchpad)
# RAV, 22/12: «Gli appunti dello scratchpad dove li salvi? Ti direi una scheda "Appunti" nel google doc»; scelta a caselle:
# «Sì, nei due sensi». Testo semplice (le righe «– » restano testo); la scheda si crea quando Texteract ha appunti da scrivere.

def norma_appunti(s):
    return '\n'.join(r.rstrip() for r in str(s or '').replace('\r', '').split('\n')).strip('\n')


def _schede(tabs):
    for t in tabs or []:
        yield t
        yield from _schede(t.get('childTabs'))


def scheda_appunti(doc):
    """La scheda intitolata «Appunti» (a qualsiasi livello): {'tabId', 'text', 'end'}; None se non c'è."""
    if 'content' in doc and 'tabs' not in doc:
        doc = doc['content']
    for t in _schede(doc.get('tabs')):
        pr = t.get('tabProperties') or {}
        if (pr.get('title') or '').strip().lower() == 'appunti' and 'documentTab' in t:
            corpo = t['documentTab']['body']['content']
            righe = []
            for e in corpo:
                p = e.get('paragraph')
                if not p:
                    continue
                riga = ''.join(r['textRun']['content'] for r in p['elements'] if 'textRun' in r).replace('\n', '')
                if p.get('bullet') and riga.strip():
                    riga = '    ' * p['bullet'].get('nestingLevel', 0) + '– ' + riga
                righe.append(riga)
            return {'tabId': pr['tabId'], 'text': norma_appunti('\n'.join(righe)), 'end': corpo[-1]['endIndex'] if corpo else 2}
    return None


def richieste_appunti(sa, testo):
    """Riscrive tutta la scheda: toglie il testo, mette il nuovo in stile normale, senza elenchi."""
    rq = []
    if sa['end'] - 1 > 1:
        rq.append({'deleteContentRange': {'range': {'tabId': sa['tabId'], 'startIndex': 1, 'endIndex': sa['end'] - 1}}})
    if testo:
        rq.append({'insertText': {'location': {'tabId': sa['tabId'], 'index': 1}, 'text': testo}})
        rng = {'tabId': sa['tabId'], 'startIndex': 1, 'endIndex': 1 + u16(testo)}
        rq.append({'deleteParagraphBullets': {'range': rng}})
        rq.append({'updateTextStyle': {'range': rng, 'textStyle': {}, 'fields': 'bold,italic,backgroundColor'}})
    return rq


def giro_appunti(api, doc_id, doc, base, locale):
    """Confronto a tre fra la base (ultimo giro), lo Scratchpad e la scheda «Appunti».

    Cambiato solo in Texteract → scritto nella scheda (creata se manca); cambiato solo nel Doc → torna nello Scratchpad;
    cambiato da tutte e due le parti → vale Texteract (RAV, 28/12) e la versione del Doc va nelle copie.
    Qui si scrive soltanto: ciò che è cambiato solo nel Doc arriva alla prossima apertura del testo (`novita`).
    Restituisce {'appunti': base nuova, 'scartati': testo del Doc sostituito o None, 'scritto': n richieste}."""
    sa = scheda_appunti(doc)
    rem, loc = (sa['text'] if sa else ''), norma_appunti(locale)
    if base is None:
        base = ''
    if loc == rem:
        return {'appunti': rem, 'scartati': None, 'scritto': 0}
    if loc != base:
        n = 0
        if sa is None:
            risp = api.batch(doc_id, [{'addDocumentTab': {'tabProperties': {'title': 'Appunti'}}}])
            tid = risp['replies'][0]['addDocumentTab']['tabProperties']['tabId']
            sa = {'tabId': tid, 'text': '', 'end': 2}
            n += 1
        rq = richieste_appunti(sa, loc)
        if rq:
            api.batch(doc_id, rq)
            n += len(rq)
        return {'appunti': loc, 'scartati': rem if rem != base and rem.strip() else None, 'scritto': n}
    return {'appunti': base, 'scartati': None, 'scritto': 0}


def revisione_doc(doc):
    if 'content' in doc and 'tabs' not in doc:
        doc = doc['content']
    return doc.get('revisionId')


# ------------------------------------------------------------------ Texteract

def voci_da_progetto(project):
    out = []

    def giro(ss, lv):
        for s in ss:
            testo = '\n'.join(b.get('text', '') for b in s.get('blocks', []) if b.get('text', '').strip())
            titolo = ' '.join(str(s.get('title', '')).split())
            # una sezione senza titolo (appena creata con Invio) non va nel Doc finché non ha un titolo: Docs non tiene le voci
            # vuote, e il giro dopo la credeva tolta nel Doc (22/12, sottosezioni di RAV sotto 2.2 cancellate e alzate di livello)
            if titolo:
                out.append({'level': min(lv, 3), 'title': titolo, 'text': testo.strip('\n')})
            giro(s.get('sections', []), lv + 1)
    giro(project.get('sections', []), 0)
    return out


def progetto_da_voci(voci):
    secs, pila = [], []
    for v in voci:
        s = {'title': v['title'], 'blocks': [], 'sections': [], 'collapsed': False}
        if v.get('text'):
            s['blocks'].append({'title': '', 'text': v['text'], 'collapsed': False, 'status': '', 'notes': []})
        lv = min(v['level'], len(pila))
        del pila[lv:]
        (pila[-1]['sections'] if pila else secs).append(s)
        pila.append(s)
    return {'v': 1, 'sections': secs}


def porta_colori(vecchio, nuovo):
    """Il colore dei titoli (giallo, verde, rosso) vive solo in Texteract: quando il Doc riscrive il testo, ogni sezione
    riprende il colore della sezione corrispondente di prima (stesso livello e titolo, allineati come nel confronto)."""
    def piatte(p):
        out = []
        def g(ss, lv):
            for x in ss:
                out.append((lv, ' '.join(str(x.get('title', '')).split()), x)); g(x.get('sections', []), lv + 1)
        g((p or {}).get('sections', []), 0)
        return out
    a, b = piatte(vecchio), piatte(nuovo)
    sm = difflib.SequenceMatcher(None, [x[:2] for x in a], [x[:2] for x in b], autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op in ('equal', 'replace'):
            for k in range(min(i2 - i1, j2 - j1)):
                c = a[i1 + k][2].get('colore')
                if c:
                    b[j1 + k][2]['colore'] = c
    return nuovo


# ------------------------------------------------------------------ ciò che il Doc non sa tenere (RAV, 29/12: «solo il Doc»)

_DEL_DOC = {'v', 'titolo', 'abstract', 'appunti', 'inizi', 'sections'}
_DI_PAGINA = {'title', 'blocks', 'sections', 'collapsed', 'open', 'id', 'tab'}


def _in_fila(project):
    """[(chiave, livello, sezione)]: la chiave è il titolo, con un numero se si ripete; None per le sezioni senza titolo."""
    out, visti = [], {}

    def giro(ss, lv):
        for s in ss:
            t = ' '.join(str(s.get('title', '')).split())
            if t:
                visti[t] = visti.get(t, 0) + 1
            out.append(((t if visti[t] == 1 else '%s #%d' % (t, visti[t])) if t else None, lv, s))
            giro(s.get('sections') or [], lv + 1)
    giro(project.get('sections') or [], 0)
    return out


def _testo_blocchi(bb):
    return '\n'.join(b.get('text', '') for b in bb if b.get('text', '').strip()).strip('\n')


def extra_da(project):
    """Ciò che sta in Texteract e non nel Doc: lingua, obiettivo, colori, blocchi con note o stati, sezioni senza titolo."""
    ex = {'v': 1, 'testo': {k: v for k, v in project.items() if k not in _DEL_DOC and v not in (None, '', [], {})},
          'sez': {}, 'blocchi': {}, 'senza': []}
    sopra = ''
    for k, lv, s in _in_fila(project):
        bb = s.get('blocks') or []
        if k is None:
            if _testo_blocchi(bb) or s.get('colore'):          # una sezione vuota e senza titolo non dice niente
                ex['senza'].append({'dopo': sopra, 'lv': lv, 's': {a: b for a, b in s.items() if a not in ('sections', 'id')}})
            continue
        sopra = k
        altro = {a: b for a, b in s.items() if a not in _DI_PAGINA and b not in (None, '', [], {}, False)}
        if altro:
            ex['sez'][k] = altro
        if len([b for b in bb if b.get('text', '').strip()]) > 1 or any(b.get(c) for b in bb for c in ('title', 'status', 'notes', 'ai', 'kind')):
            ex['blocchi'][k] = [{a: v for a, v in b.items() if a != 'id'} for b in bb]
    return ex


def con_extra(project, extra, prima=None):
    """Il progetto con gli extra salvati da un altro dispositivo. `prima`: gli extra dell'ultimo scambio di questo; ciò che da
    allora è cambiato qui resta com'è. Un extra senza più la sua sezione si ignora."""
    if not extra:
        return project
    project = copy.deepcopy(project)
    qui, p = extra_da(project), prima or {}
    for a in set(extra.get('testo', {})) | set(p.get('testo', {})):
        if qui['testo'].get(a) == p.get('testo', {}).get(a):
            if a in extra.get('testo', {}):
                project[a] = extra['testo'][a]
            else:
                project.pop(a, None)
    fila = _in_fila(project)
    for k, _, s in fila:
        if k is None:
            continue
        q, b, e = qui['sez'].get(k, {}), p.get('sez', {}).get(k, {}), extra.get('sez', {}).get(k, {})
        for a in set(b) | set(e):
            if q.get(a) == b.get(a):
                if a in e:
                    s[a] = e[a]
                else:
                    s.pop(a, None)
        eb = extra.get('blocchi', {}).get(k)
        if eb and qui['blocchi'].get(k) == p.get('blocchi', {}).get(k) and _testo_blocchi(eb) == _testo_blocchi(s.get('blocks') or []):
            s['blocks'] = copy.deepcopy(eb)
    # sezioni senza titolo ma con un testo: esistono solo qui, non si perdono
    lista, gia = [[lv, k, s] for k, lv, s in fila], [_testo_blocchi(s.get('blocks') or []) for k, _, s in fila if k is None]
    note = [x['s'] for x in p.get('senza', [])]
    nuove = False
    for x in extra.get('senza', []):
        if x['s'] in note or _testo_blocchi(x['s'].get('blocks') or []) in gia:
            continue
        pos = next((n for n, y in enumerate(lista) if y[1] == x['dopo']), len(lista) - 1 if x['dopo'] else -1)
        lista.insert(pos + 1, [x['lv'], None, dict(copy.deepcopy(x['s']), sections=[])]); nuove = True
    if nuove:
        secs, pila = [], []
        for lv, _, s in lista:
            s['sections'] = []
            del pila[min(lv, len(pila)):]
            (pila[-1]['sections'] if pila else secs).append(s); pila.append(s)
        project['sections'] = secs
    return project


def extra_unito(project, extra, prima):
    """Ciò che si scrive nel file degli extra: quelli di questo dispositivo, più quelli cambiati da un altro, comprese le
    sezioni che questo dispositivo non ha ancora preso dal Doc."""
    ex = extra_da(con_extra(project, extra, prima))
    titoli = {k for k, _, _ in _in_fila(project)}
    for campo in ('sez', 'blocchi'):
        for k, v in ((extra or {}).get(campo) or {}).items():
            if k not in titoli and k not in ((prima or {}).get(campo) or {}):
                ex[campo][k] = v
    return ex


def togli_doppioni(project):
    """Solo al passaggio dal vecchio .json: l'unione di due versioni ha lasciato sottosezioni vuote doppie (29/12, 11 nel testo
    di RAV). Di due sezioni con lo stesso titolo nella stessa parte, senza testo né sottosezioni, resta la più interna."""
    project = copy.deepcopy(project)
    n = 0

    def accosta(ss):
        """Un doppione vuoto con delle sottosezioni, subito dopo la parte in cui la copia giusta è l'ultima: le sue
        sottosezioni passano a quella parte (29/12: H2 e H3 di RAV; senza, restavano due titoli doppi nel Doc)."""
        nonlocal n
        k = 1
        while k < len(ss):
            x, prima = ss[k], ss[k - 1].get('sections') or []
            u = prima[-1] if prima else None
            t = ' '.join(str(x.get('title', '')).split())
            if (t and u and x.get('sections') and t == ' '.join(str(u.get('title', '')).split()) and not u.get('sections')
                    and not _testo_blocchi(x.get('blocks') or []) and not _testo_blocchi(u.get('blocks') or [])):
                prima += x['sections']; del ss[k]; n += 1
            else:
                k += 1
        for x in ss:
            accosta(x.get('sections') or [])
    accosta(project.get('sections') or [])
    for parte in project.get('sections') or []:
        visti = {}

        def giro(ss, lv):
            for s in ss:
                t = ' '.join(str(s.get('title', '')).split())
                if t and not s.get('sections') and not _testo_blocchi(s.get('blocks') or []):
                    visti.setdefault(t, []).append((lv, s, ss))
                giro(s.get('sections') or [], lv + 1)
        giro(parte.get('sections') or [], 1)
        for l in visti.values():
            tieni = max(l, key=lambda x: x[0])
            for x in l:
                if x is not tieni:
                    x[2][:] = [s for s in x[2] if s is not x[1]]; n += 1
    return project, n


# ------------------------------------------------------------------ confronto a tre

def _intatta(l, b):
    """La voce di Texteract `l` è come all'ultimo giro? «tl» è il testo di Texteract quando il Doc lo rilegge un po' diverso
    (spazi in coda, righe vuote, elenchi numerati): senza, una sezione così sembrerebbe sempre cambiata in Texteract."""
    return l['title'] == b['title'] and l['text'] in (b['text'], b.get('tl', b['text']))


def _uguale(l, b):
    return l['level'] == b['level'] and _intatta(l, b)


def _uguale_doc(a, b):
    """Uguali per ciò che il Doc sa tenere: titolo e testo. Il livello è di Texteract (22/12): Docs rifà da sé l'elenco (dopo
    una cancellazione ha riportato due voci da 2.2.x a 2.x) e un livello diverso nel Doc non vale come modifica fatta nel Doc."""
    return a['title'] == b['title'] and a['text'] == b['text']


def allinea(base, locale):
    """Per ogni voce locale, l'indice della voce di base corrispondente (o None se nuova)."""
    a = [(v['level'], v['title']) for v in base]
    b = [(v['level'], v['title']) for v in locale]
    m = [None] * len(locale)
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == 'equal' or op == 'replace':
            for k in range(min(i2 - i1, j2 - j1)):
                m[j1 + k] = i1 + k
    # nei blocchi «replace» una voce rinominata resta la stessa voce; il resto è nuovo o tolto
    return m


def confronta(base, locale, remoto):
    """base: voci (con key) dell'ultima sincronizzazione; locale: voci di Texteract; remoto: voci lette dal Doc.

    Restituisce dict con:
      manda:  [(key_remota, voce_locale)]  sezioni da riscrivere nel Doc (titolo/testo/livello)
      togli:  [key_remota]                 sezioni da togliere dal Doc
      nuove:  [(key_ancora|None, [voci])]  sezioni nuove da inserire dopo l'ancora (None = in testa)
      conflitti: [{key, locale, doc}]      cambiate da tutte e due le parti
      locale_cambiato: bool
    """
    rem = {v['key']: v for v in remoto}
    m = allinea(base, locale)
    usate = {i for i in m if i is not None}
    out = {'manda': [], 'togli': [], 'nuove': [], 'conflitti': []}
    # sezioni di base sparite in Texteract
    for i, b in enumerate(base):
        if i in usate:
            continue
        r = rem.get(b['key'])
        if r is None:
            continue                      # tolta anche nel Doc
        if _uguale_doc(r, b):
            out['togli'].append(b['key'])
        # cambiata nel Doc e tolta in Texteract: vince il Doc (resta)
    ancora, gruppo = None, []
    for j, l in enumerate(locale):
        i = m[j]
        if i is None:
            gruppo.append(l); continue
        b = base[i]
        r = rem.get(b['key'])
        if gruppo:
            out['nuove'].append((ancora, gruppo)); gruppo = []
        if r is None:
            # tolta nel Doc: se in Texteract è cambiata, la si rimette; altrimenti sparisce
            if not _uguale(l, b):
                gruppo.append(l)
            continue
        ancora = b['key']
        cl, cr = not _uguale(l, b), not _uguale_doc(r, b)
        if cl and not cr:
            out['manda'].append((b['key'], l))
        elif cl and cr and not _uguale_doc(l, r) and not _intatta(l, b):   # cambiato solo il livello: non tocca il testo del Doc
            out['conflitti'].append({'key': b['key'], 'locale': l, 'doc': {k: r[k] for k in ('level', 'title', 'text')}})
    if gruppo:
        out['nuove'].append((ancora, gruppo))
    return out


# ------------------------------------------------------------------ testo -> richieste

def analizza(testo, elenchi_veri=True):
    """Testo con i segni -> (testo semplice per il Doc, stili [(da, a, campo)], elenchi [(da, a)]).

    Le righe d'elenco perdono il segno e prendono una tabulazione per livello (che
    createParagraphBullets consuma). Gli indici sono UTF-16, relativi all'inizio del testo.
    """
    righe = []
    for riga in testo.split('\n'):
        m = LISTA_RE.match(riga)
        if m and not elenchi_veri:      # nell'Abstract: il Doc non distinguerebbe un elenco puntato dall'elenco delle sezioni
            righe.append(('', '– ' + m.group(3), False))
        elif m:
            righe.append(('\t' * (len(m.group(1)) // 4), m.group(3), True))
        else:
            righe.append(('', riga, False))
    piano, stili, elenchi = '', [], []
    aperti = {}
    pos = 0
    for n, (tab, riga, lista) in enumerate(righe):
        inizio = pos
        piano += tab; pos += u16(tab)
        k = 0
        while k < len(riga):
            seg = None
            for segno, campo in (('**', 'bold'), ('==', 'hl'), ('_', 'italic')):
                if riga.startswith(segno, k):
                    seg = (segno, campo); break
            if seg and (seg[1] in aperti or riga.find(seg[0], k + len(seg[0])) != -1):
                if seg[1] in aperti:
                    stili.append((aperti.pop(seg[1]), pos, seg[1]))
                else:
                    aperti[seg[1]] = pos
                k += len(seg[0]); continue
            c = riga[k]
            piano += c; pos += u16(c); k += 1
        for campo, da in list(aperti.items()):   # un segno rimasto aperto si chiude a fine riga
            stili.append((da, pos, campo)); del aperti[campo]
        if lista:
            elenchi.append((inizio, pos + 1))
        if n < len(righe) - 1:
            piano += '\n'; pos += 1
    # elenchi contigui in un solo intervallo
    uniti = []
    for da, a in elenchi:
        if uniti and uniti[-1][1] == da:
            uniti[-1] = (uniti[-1][0], a)
        else:
            uniti.append((da, a))
    return piano, [s for s in stili if s[1] > s[0]], uniti


def _stile(seg, da, a, campo):
    rng = {'startIndex': da, 'endIndex': a}
    if seg:
        rng['segmentId'] = seg
    if campo == 'hl':
        return {'updateTextStyle': {'range': rng, 'textStyle': {'backgroundColor': {'color': {'rgbColor': GIALLO}}},
                                    'fields': 'backgroundColor'}}
    return {'updateTextStyle': {'range': rng, 'textStyle': {campo: True}, 'fields': campo}}


def richieste_nota(fid, fend, testo):
    """Sostituisce il testo della nota `fid` (lunga `fend`; l'indice 0 è lo spazio che Docs mette in testa)."""
    rq = []
    if fend - 1 > 1:
        rq.append({'deleteContentRange': {'range': {'segmentId': fid, 'startIndex': 1, 'endIndex': fend - 1}}})
    piano, stili, elenchi = analizza(testo)
    if not piano:
        return rq
    n = u16(piano)
    rq.append({'insertText': {'location': {'segmentId': fid, 'index': 1}, 'text': piano}})
    rng = {'segmentId': fid, 'startIndex': 1, 'endIndex': 1 + n}
    rq.append({'deleteParagraphBullets': {'range': dict(rng, startIndex=0, endIndex=2 + n)}})
    rq.append({'updateParagraphStyle': {'range': dict(rng, startIndex=0, endIndex=2 + n),
                                        'paragraphStyle': {'indentStart': {'magnitude': 0, 'unit': 'PT'},
                                                           'indentFirstLine': {'magnitude': 0, 'unit': 'PT'}},
                                        'fields': 'indentStart,indentFirstLine'}})
    rq.append({'updateTextStyle': {'range': rng, 'textStyle': {}, 'fields': 'bold,italic,backgroundColor'}})
    for da, a, campo in stili:
        rq.append(_stile(fid, 1 + da, 1 + a, campo))
    for da, a in reversed(elenchi):           # dalla fine: le tabulazioni consumate spostano gli indici dopo
        rq.append({'createParagraphBullets': {'range': {'segmentId': fid, 'startIndex': 1 + da, 'endIndex': 1 + a},
                                              'bulletPreset': 'BULLET_DISC_CIRCLE_SQUARE'}})
    return rq


def _stile_titolo(da, a, livello):
    """Stile esplicito di un titolo nuovo dell'elenco (22/12: i titoli nuovi prendevano l'apice del richiamo di nota della voce
    sopra). Come le matrici: Cambria, livelli 0-1 in grassetto a 12 pt, 2-3 a 11 pt. Il grassetto va dopo il carattere, perché
    `weightedFontFamily` lo azzera."""
    rng = {'startIndex': da, 'endIndex': a}
    return [{'updateTextStyle': {'range': rng, 'textStyle': {'weightedFontFamily': {'fontFamily': 'Cambria'},
                                                              'fontSize': {'magnitude': 12 if livello < 2 else 11, 'unit': 'PT'},
                                                              'baselineOffset': 'NONE'},
                                 'fields': 'weightedFontFamily,fontSize,baselineOffset'}},
            {'updateTextStyle': {'range': rng, 'textStyle': {'bold': livello < 2, 'italic': False}, 'fields': 'bold,italic'}}]


def piano_corpo(remoto, diff):
    """Richieste per il corpo del Doc (titoli, sezioni nuove, sezioni tolte), dalla fine all'inizio.

    Restituisce (richieste, nuove) dove `nuove` è l'elenco ordinato delle voci nuove con testo:
    le loro note si creano qui (createFootnote) e il testo va scritto dopo, con gli id delle risposte.
    """
    rem = {v['key']: v for v in remoto}
    gruppi = []   # (posizione, [richieste], [voci a cui corrisponde una createFootnote, nell'ordine delle richieste])
    for key in diff['togli']:
        r = rem[key]
        gruppi.append((r['start'], [{'deleteContentRange': {'range': {'startIndex': r['start'], 'endIndex': r['end']}}}], []))
    for key, l in diff['manda']:
        r = rem[key]
        rq, fn, tend = [], [], r['tend']
        if l['title'] != r['title']:
            vecchio = r['tend'] - r['start']
            t = l['title']
            rq = [{'insertText': {'location': {'index': r['start']}, 'text': t}}]
            if vecchio > 0:
                rq.append({'deleteContentRange': {'range': {'startIndex': r['start'] + u16(t),
                                                            'endIndex': r['start'] + u16(t) + vecchio}}})
            tend = r['start'] + u16(t)
        if not r['fid'] and l['text']:
            # sezione che non aveva testo: la nota nasce in coda al titolo
            rq.append({'createFootnote': {'location': {'index': tend}}}); fn.append(l)
        if rq:
            gruppi.append((r['start'] + 0.5, rq, fn))
    for ancora, voci in diff['nuove']:
        rq, fn = [], []
        if ancora is None:
            if not remoto:
                continue          # Doc senza elenco: non gestito qui
            x = remoto[0]['start']
            for v in reversed(voci):
                rq.append({'insertText': {'location': {'index': x}, 'text': v['title'] + '\n'}})
                rq += _stile_titolo(x, x + u16(v['title']), v['level'])
                if v['text']:
                    rq.append({'createFootnote': {'location': {'index': x + u16(v['title'])}}}); fn.append(v)
            gruppi.append((x - 0.25, rq, fn))
        else:
            r = rem[ancora]
            x = r['end'] - 1
            for v in reversed(voci):
                rq.append({'insertText': {'location': {'index': x}, 'text': '\n' + v['title']}})
                rq += _stile_titolo(x + 1, x + 1 + u16(v['title']), v['level'])
                if v['text']:
                    rq.append({'createFootnote': {'location': {'index': x + 1 + u16(v['title'])}}}); fn.append(v)
            gruppi.append((x + 0.75, rq, fn))
    gruppi.sort(key=lambda g: -g[0])
    richieste, nuove = [], []
    for _, rq, fn in gruppi:
        richieste += rq; nuove += fn
    return richieste, nuove


def riconcilia(base, locale, remoto):
    """Base completata con le scritture di un giro rimasto a metà (22/12: con il Wi-Fi debole del Mac un giro ha inserito voci
    nel Doc e si è fermato prima di salvare la base; il giro dopo le ha rimandate, doppioni, e le ha prese per modifiche del Doc).
    Una voce del Doc che la base non conosce e che ha il titolo di una voce che Texteract sta per mandare come nuova si
    considera già scritta, con il testo che ha nel Doc (se il giro si è fermato prima della nota, il giro dopo la scrive). La base solo cresce: le cancellazioni fatte nel Doc restano tali."""
    noti, nel_doc = {b['key'] for b in base}, {r['key'] for r in remoto}
    m = allinea(base, locale)
    libere = {}
    for j, i in enumerate(m):
        # anche la voce che prende il posto di una sparita dal Doc: una voce senza nota si riconosce dal titolo, e rinominarla nel Doc
        # o darle una nota le cambia chiave (29/12: tre titoli di RAV cambiati nel Doc, presi qui e riscritti doppi)
        if i is None or (base[i]['key'] not in nel_doc and not _intatta(locale[j], base[i])):
            libere.setdefault(locale[j]['title'], []).append(j)
    aggiunte = {}
    for k, r in enumerate(remoto):
        lista = libere.get(r['title'])
        if r['key'] not in noti and lista:
            aggiunte[k] = dict(r, level=locale[lista.pop(0)]['level'])
    if not aggiunte:
        return base
    pos = {b['key']: n for n, b in enumerate(base)}
    out, ultimo = list(base), None
    # ogni voce aggiunta va dopo l'ultima voce nota che la precede nel Doc
    for k, r in enumerate(remoto):
        if r['key'] in pos:
            ultimo = r['key']
        elif k in aggiunte:
            dove = out.index(next(b for b in out if b['key'] == ultimo)) + 1 if ultimo else 0
            out.insert(dove, aggiunte[k]); ultimo = aggiunte[k]['key']; pos[ultimo] = -1
    return out


def livelli_voluti(base, locale, remoto, prima=None, imponi=True, note=None, altri=None):
    """Il livello che ogni voce di `remoto` (il Doc dopo le scritture) deve avere. Dal 29/12 il Doc è l'unico testo (RAV: «Sì,
    solo il Doc»): vale il livello di Texteract solo dove Texteract lo ha cambiato dall'ultimo giro (o la voce è nuova);
    altrove quello che il Doc aveva prima delle scritture (`prima`), perché Docs, scrivendo, può spostarne qualcuno da sé.
    `altri`: {chiave: livello} cambiati nel Doc e non ancora presi qui: restano anche quando `imponi`.
    `imponi`: valgono tutti i livelli di Texteract (passaggio dal vecchio .json, o giro che ricontrolla le proprie scritture)."""
    sm = difflib.SequenceMatcher(None, [v['title'] for v in remoto], [v['title'] for v in locale], autojunk=False)
    m = allinea(base or [], locale)
    out = [(prima or {}).get(v['key'], v)['level'] for v in remoto]
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op != 'equal':
            continue
        for k in range(i2 - i1):
            l, b = locale[j1 + k], (base[m[j1 + k]] if m[j1 + k] is not None else None)
            if (altri or {}).get(remoto[i1 + k]['key']) is not None and b is not None and b['level'] == l['level']:
                out[i1 + k] = altri[remoto[i1 + k]['key']]
            elif imponi or b is None or b['level'] != l['level'] or remoto[i1 + k]['key'] not in (prima or {}) \
                    or (note is not None and remoto[i1 + k]['key'] not in note):   # nuova, o scritta da un giro rimasto a metà
                out[i1 + k] = l['level']
    return out


def richieste_livelli(remoto, livelli):
    """Porta le voci di `remoto` ai livelli voluti, senza cambiare elenco: il numero di partenza (0 o 1) resta.

    Provato sul Doc vero (copia di lavoro, 29/12). Docs non sposta il livello di una voce: si tolgono i punti, si azzerano i
    rientri, si mettono le tabulazioni e si rimettono i punti. Le voci rimesse entrano nell'elenco della voce che le precede,
    con lo stesso listId e lo stesso inizio, a due condizioni: l'elenco ha il modello NUMBERED_DECIMAL_NESTED (lo si dà prima
    alla voce che resta), e fra le voci rimesse ce n'è una di livello 0, perché Docs toglie a tutte il minimo delle
    tabulazioni. Perciò si parte dopo una voce di livello 0 che resta com'è, con una riga provvisoria in testa, tolta alla fine."""
    diverse = [n for n, (v, l) in enumerate(zip(remoto, livelli)) if v['level'] != l]
    if not diverse:
        return []
    ferme = [n for n in range(len(remoto)) if remoto[n]['level'] == 0 and livelli[n] == 0]
    if not ferme or ferme[0] > diverse[0]:
        return []                                       # la prima voce deve essere di livello 0
    modello, rq = 'NUMBERED_DECIMAL_NESTED', []
    # una parte alla volta, dalla fine: si toccano solo le parti con un livello da cambiare, e gli indici prima restano validi
    for f, dopo in reversed(list(zip(ferme, ferme[1:] + [len(remoto)]))):
        qui = [n for n in diverse if f < n < dopo]
        if not qui:
            continue
        voci = list(zip(remoto, livelli))[f + 1:qui[-1] + 1]
        da, a = voci[0][0]['start'], voci[-1][0]['end']
        rq += [{'createParagraphBullets': {'range': {'startIndex': remoto[f]['start'], 'endIndex': remoto[f]['end']},
                                           'bulletPreset': modello}},
               {'deleteParagraphBullets': {'range': {'startIndex': da, 'endIndex': a}}},
               {'updateParagraphStyle': {'range': {'startIndex': da, 'endIndex': a},
                                         'paragraphStyle': {'indentStart': {'magnitude': 0, 'unit': 'PT'},
                                                            'indentFirstLine': {'magnitude': 0, 'unit': 'PT'}},
                                         'fields': 'indentStart,indentFirstLine'}}]
        tot = 0
        for v, l in reversed(voci):
            if l:
                rq.append({'insertText': {'location': {'index': v['start']}, 'text': '\t' * l}}); tot += l
        rq += [{'insertText': {'location': {'index': da}, 'text': '.\n'}},      # la riga provvisoria, a livello 0
               {'createParagraphBullets': {'range': {'startIndex': da, 'endIndex': a + tot + 2}, 'bulletPreset': modello}},
               {'deleteContentRange': {'range': {'startIndex': da, 'endIndex': da + 2}}}]
    return rq


# ------------------------------------------------------------------ accesso all'API

class Docs:
    """Accesso all'API di Docs con il client e il token del remote rclone (ambito drive)."""

    def __init__(self, conf=Path.home() / '.config/rclone/rclone.conf', remote='gdrive'):
        cp = configparser.ConfigParser(interpolation=None)
        cp.read(conf)
        s = cp[remote]
        self.cid, self.sec = s.get('client_id'), s.get('client_secret')
        self.refresh = json.loads(s['token'])['refresh_token']
        self.tok, self.scade = None, 0
        if not self.cid or not self.sec:
            raise RuntimeError('rclone usa ancora il client condiviso: serve l’ID client proprio')

    def _token(self):
        if self.tok and time.time() < self.scade - 60:
            return self.tok
        dati = urllib.parse.urlencode({'client_id': self.cid, 'client_secret': self.sec,
                                       'refresh_token': self.refresh, 'grant_type': 'refresh_token'}).encode()
        with urllib.request.urlopen('https://oauth2.googleapis.com/token', dati, timeout=20) as r:
            d = json.load(r)
        self.tok, self.scade = d['access_token'], time.time() + d.get('expires_in', 3000)
        return self.tok

    def _chiama(self, metodo, url, corpo=None):
        rq = urllib.request.Request(url, method=metodo, data=None if corpo is None else json.dumps(corpo).encode(),
                                    headers={'Authorization': 'Bearer ' + self._token(), 'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(rq, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            msg = e.read().decode('utf-8', 'replace')[:500]
            raise RuntimeError('Docs %d: %s' % (e.code, msg))

    def pdf(self, docx_bytes, nome):
        """PDF impaginato da Google: il .docx diventa un Google Doc provvisorio, se ne scarica il PDF, il Doc va nel cestino."""
        conf = 'texteract-%s' % int(time.time())
        meta = json.dumps({'name': nome + ' (provvisorio per il PDF)', 'mimeType': 'application/vnd.google-apps.document'}).encode()
        corpo = (b'--' + conf.encode() + b'\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n' + meta +
                 b'\r\n--' + conf.encode() + b'\r\nContent-Type: application/vnd.openxmlformats-officedocument.wordprocessingml.document\r\n\r\n' +
                 docx_bytes + b'\r\n--' + conf.encode() + b'--')
        rq = urllib.request.Request('https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&fields=id', data=corpo, method='POST',
                                    headers={'Authorization': 'Bearer ' + self._token(), 'Content-Type': 'multipart/related; boundary=' + conf})
        with urllib.request.urlopen(rq, timeout=120) as r:
            fid = json.load(r)['id']
        try:
            rq = urllib.request.Request('https://www.googleapis.com/drive/v3/files/%s/export?mimeType=application/pdf' % fid,
                                        headers={'Authorization': 'Bearer ' + self._token()})
            with urllib.request.urlopen(rq, timeout=120) as r:
                return r.read()
        finally:
            try:
                self._chiama('PATCH', 'https://www.googleapis.com/drive/v3/files/%s' % fid, {'trashed': True})
            except Exception:
                pass

    def importa(self, docx_bytes, nome, cartella=None):
        """Un .docx diventa un Google Doc (nella cartella con quell'ID, se c'è). Restituisce l'ID del Doc."""
        conf = 'texteract-%s' % int(time.time())
        m = {'name': (nome or 'Texteract')[:200], 'mimeType': 'application/vnd.google-apps.document'}
        if cartella:
            m['parents'] = [cartella]
        corpo = (b'--' + conf.encode() + b'\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n' + json.dumps(m).encode() +
                 b'\r\n--' + conf.encode() + b'\r\nContent-Type: application/vnd.openxmlformats-officedocument.wordprocessingml.document\r\n\r\n' +
                 docx_bytes + b'\r\n--' + conf.encode() + b'--')
        rq = urllib.request.Request('https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&fields=id', data=corpo, method='POST',
                                    headers={'Authorization': 'Bearer ' + self._token(), 'Content-Type': 'multipart/related; boundary=' + conf})
        try:
            with urllib.request.urlopen(rq, timeout=120) as r:
                return json.load(r)['id']
        except urllib.error.HTTPError as e:
            raise RuntimeError('Drive %d: %s' % (e.code, e.read().decode('utf-8', 'replace')[:300]))

    def get(self, doc_id):
        return self._chiama('GET', 'https://docs.googleapis.com/v1/documents/%s?includeTabsContent=true' % doc_id)

    def versione(self, doc_id):
        """Numero di versione del file nel Drive: cambia a ogni modifica del Doc (lettura leggera)."""
        return self._chiama('GET', 'https://www.googleapis.com/drive/v3/files/%s?fields=version' % doc_id)['version']

    def batch(self, doc_id, richieste, revisione=None):
        corpo = {'requests': richieste}
        if revisione:
            corpo['writeControl'] = {'requiredRevisionId': revisione}
        return self._chiama('POST', 'https://docs.googleapis.com/v1/documents/%s:batchUpdate' % doc_id, corpo)


# ------------------------------------------------------------------ un giro di sincronizzazione

def norma_abstract(t):
    """L'Abstract come lo restituisce `zona_abstract`: senza spazi in testa e in coda alle righe, senza righe vuote."""
    return '\n'.join(r.strip() for r in str(t or '').split('\n') if r.strip())


def base_dopo(base, locale, prima, mandate, dopo):
    """La base da ricordare dopo un giro che manda soltanto. `prima`: voci del Doc prima delle scritture ({key: voce}); `mandate`:
    chiavi riscritte da Texteract; `dopo`: voci del Doc dopo. Ciò che è cambiato solo nel Doc non entra nella base (una voce
    cambiata vi resta com'era, una aggiunta non compare, una tolta resta): così all'apertura risulta ancora da prendere."""
    vecchie = {b['key']: b for b in base}
    m = allinea(base, locale)
    loc = {base[i]['key']: locale[j] for j, i in enumerate(m) if i is not None}
    out = []
    for v in dopo:
        k = v['key']
        # livello cambiato solo nel Doc: la base tiene quello di prima, così `novita` lo prende alla prossima apertura
        if k in prima and k in loc and loc[k]['level'] == vecchie[k]['level'] != v['level']:
            v = dict(v, level=vecchie[k]['level'])
        if k in prima and k not in vecchie:
            continue                                    # aggiunta nel Doc
        if k in prima and k not in mandate and not _uguale_doc(prima[k], vecchie[k]) and not (k in loc and _uguale_doc(loc[k], prima[k])):
            out.append(dict(vecchie[k], level=loc[k]['level'] if k in loc else vecchie[k]['level'])); continue   # cambiata nel Doc
        out.append(dict(v))
    for n, b in enumerate(base):                        # tolta nel Doc, ancora intatta in Texteract
        if b['key'] not in prima and b['key'] in loc and _uguale(loc[b['key']], b):
            pos = {x['key']: q for q, x in enumerate(out)}
            sopra = [pos[x['key']] for x in base[:n] if x['key'] in pos]
            out.insert(sopra[-1] + 1 if sopra else 0, b)
    # testo mandato adesso (o già mandato) che il Doc rilegge diverso: si ricorda anche quello di Texteract
    sm = difflib.SequenceMatcher(None, [x['title'] for x in out], [x['title'] for x in locale], autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        for q in range(i2 - i1 if op == 'equal' else 0):
            x, l = out[i1 + q], locale[j1 + q]
            if x['text'] != l['text'] and (x['key'] in mandate or x['key'] not in prima or vecchie.get(x['key'], {}).get('tl') == l['text']):
                x['tl'] = l['text']
            elif x.get('tl') and x['tl'] != l['text']:
                x.pop('tl')
    return out


def sincronizza(api, doc_id, base, locale, titoli=('', '', ''), abstracts=(None, '', None), appunti=None, vuote=None,
                rifai_elenco=True, imponi=True, altri=None):
    """Un giro: legge il Doc, confronta, scrive nel Doc ciò che è cambiato in Texteract, rilegge.

    Manda soltanto (RAV, 28/12: «aggiornamento dal doc solo in apertura di texteract»): nulla di ciò che si legge qui torna
    nel testo aperto. Se la stessa parte è cambiata anche nel Doc vale Texteract, e la versione del Doc va in 'sostituiti'
    (copie). Ciò che è cambiato solo nel Doc resta com'è e resta fuori dalla base, così `novita` lo trova alla prossima apertura.

    base: voci (con key) dell'ultimo giro. titoli e abstracts: (letto nel Doc, di Texteract adesso, di Texteract all'ultimo giro).
    """
    pulite = 0
    doc = api.get(doc_id)
    # voci vuote dell'elenco (Texteract non le ha e non le manda più): si tolgono solo se c'erano già alla fine del giro prima e
    # da allora nessuno ha toccato il Doc (stessa revisione), così non si toglie mai una voce che qualcuno sta scrivendo in Docs.
    # vuote = (chiavi, revisione del Doc) del giro prima
    if vuote and vuote[0] and vuote[1] == revisione_doc(doc):
        via = [v for v in voci_vuote(doc) if v['key'] in vuote[0]]
        if via:
            api.batch(doc_id, [{'deleteContentRange': {'range': {'startIndex': v['start'], 'endIndex': v['end']}}}
                               for v in sorted(via, key=lambda v: -v['start'])], revisione_doc(doc))
            pulite = len(via)
            doc = api.get(doc_id)
    remoto = leggi(doc)
    note_base = {b['key'] for b in base or []}
    if base is not None:
        base = riconcilia(base, locale, remoto)     # scritture di un giro rimasto a metà: già fatte, non da rimandare
    rt = intestazione(doc)
    t_rem = rt['text'] if rt else ''
    za = zona_abstract(doc)
    a_rem = za['text'] if za else ''
    diff = confronta(base, locale, remoto)
    sostituiti, bloccati = [], []
    for c in diff['conflitti']:
        diff['manda'].append((c['key'], c['locale']))
        sostituiti.append({'sezione': c['doc']['title'], 'nel Doc': c['doc']})
    prima, base_prima = {v['key']: v for v in remoto}, base
    mandate = {k for k, _ in diff['manda']}
    rem = {v['key']: v for v in remoto}
    corpo, nuove = piano_corpo(remoto, diff)
    # titolo e Abstract: 'nuovo' = che cosa ricordare nello stato; None = lo stato resta quello di prima
    a_base, a_loc, a_prima = abstracts
    t_base, t_loc, t_prima = titoli
    scrivi_a = norma_abstract(a_loc) != norma_abstract(a_base if a_prima is None else a_prima) 
    if a_base is None:                           # collegamento di prima dell'Abstract: un Abstract vuoto non cancella quello del Doc
        scrivi_a = bool(norma_abstract(a_loc))
    scrivi_t = t_loc != (t_base if t_prima is None else t_prima)
    pari_a, pari_t = norma_abstract(a_loc) == norma_abstract(a_rem), t_loc == t_rem
    if scrivi_a and not pari_a:
        if za and za['ok']:
            corpo += richieste_abstract(za, a_loc)       # fra il titolo e l'elenco: dopo l'elenco, prima del titolo
            pari_a = True
            if a_rem.strip() and a_rem != (a_base or ''):
                sostituiti.append({'sezione': 'Abstract', 'nel Doc': a_rem})
        elif za:
            bloccati.append('Abstract')
    if scrivi_t and not pari_t and t_loc.strip():
        corpo += richieste_intestazione(rt, t_loc)   # il titolo generale sta prima di tutto: va per ultimo
        pari_t = True
        if t_rem.strip() and t_rem != t_base:
            sostituiti.append({'sezione': 'titolo generale', 'nel Doc': t_rem})
    note = []
    for key, l in diff['manda']:
        r = rem[key]
        if l['text'] != r['text'] and r['fid']:
            note += richieste_nota(r['fid'], r['fend'], l['text'])
    scritto = pulite
    if corpo:
        risp = api.batch(doc_id, corpo, revisione_doc(doc))
        scritto += len(corpo)
        ids = [x['createFootnote']['footnoteId'] for x in risp.get('replies', []) if 'createFootnote' in (x or {})]
        for fid, t in zip(ids, [v['text'] for v in nuove]):   # stesse posizioni delle createFootnote
            note += richieste_nota(fid, 2, t)
    if note:
        api.batch(doc_id, note)
        scritto += len(note)
    if corpo or note:
        doc = api.get(doc_id)
        remoto = leggi(doc)
    # livelli: vedi livelli_voluti e richieste_livelli. Le voci si accoppiano per titolo
    livelli_diversi = []
    livelli = livelli_voluti(base, locale, remoto, prima, imponi, note_base, altri)
    rq = richieste_livelli(remoto, livelli) if remoto and rifai_elenco else []
    if rq:
        api.batch(doc_id, rq)
        scritto += len(rq)
        doc = api.get(doc_id)
        remoto = leggi(doc)
    # i livelli del Doc sono quelli voluti? Se no il giro dopo riprova (Docs può rifare l'elenco da sé anche dopo la rilettura)
    voluti = livelli if len(livelli) == len(remoto) else livelli_voluti(base, locale, remoto, prima, imponi, note_base, altri)
    livelli_ok = [v['level'] for v in remoto] == voluti
    if not livelli_ok and not rifai_elenco:
        livelli_diversi = [v['title'] for v, l in zip(remoto, voluti) if v['level'] != l]
    voci_t = base_dopo(base_prima, locale, prima, mandate, [dict(v, level=l) for v, l in zip(remoto, voluti)])
    liv_base = {v['key']: v['level'] for v in voci_t}
    altri_ora = {v['key']: l for v, l in zip(remoto, voluti) if liv_base.get(v['key'], l) != l}
    if corpo or note:
        rt = intestazione(doc)
        t_rem = rt['text'] if rt else ''
        za = zona_abstract(doc)
        a_rem = za['text'] if za else ''
    ris = {'voci': voci_t, 'livelli_ok': livelli_ok, 'scritto': scritto, 'sostituiti': sostituiti, 'bloccati': bloccati,
           'titolo': t_rem if pari_t else None, 'abstract': a_rem if pari_a else None, 'inizi': inizi(doc),
           'livelli_diversi': livelli_diversi, 'altri': altri_ora, 'titoloDoc': doc.get('title'), 'rev': revisione_doc(doc)}
    if appunti is not None:          # (base, testo dello Scratchpad): la scheda è un'altra, gli indici non si toccano
        ga = giro_appunti(api, doc_id, doc, appunti[0], appunti[1])
        ris['appunti'] = ga['appunti']
        if ga['scartati']:
            sostituiti.append({'sezione': 'Appunti', 'nel Doc': ga['scartati']})
        ris['scritto'] += ga['scritto']
    if voci_vuote(doc) or vuote:
        fin = api.get(doc_id)                    # stato finale, dopo tutte le scritture del giro
        ris['vuote'] = ([v['key'] for v in voci_vuote(fin)], revisione_doc(fin))
    return ris


# ------------------------------------------------------------------ i due versi del ponte, uguali per Mac (server.py) e web (ponte.py)

def _stato_locale(st, proj):
    return {'voci': voci_da_progetto(proj), 'titolo': ' '.join(str(proj.get('titolo') or '').split()),
            'abstract': proj.get('abstract') or '', 'appunti': norma_appunti(proj.get('appunti'))}


def _solo_base(voci):
    return [{k: v[k] for k in ('key', 'level', 'title', 'text', 'tl') if k in v} for v in voci]


def manda(api, st, proj):
    """Texteract → Doc. Non tocca mai il testo. Restituisce (stato nuovo o None se non c'era nulla da mandare, esito)."""
    l = _stato_locale(st, proj)
    fermo = 'titolo' in st and l['titolo'] == st.get('titolo_loc', st['titolo']) and 'abstract' in st and \
        norma_abstract(l['abstract']) == norma_abstract(st.get('abstract_loc', st['abstract'])) and \
        l['appunti'] == (st.get('appunti') or '') and not st.get('vuote_chiavi') and st.get('livelli_ok', True) and \
        not st.get('verifica') and not st.get('imponi') and len(l['voci']) == len(st['base']) and all(_uguale(v, b) for v, b in zip(l['voci'], st['base']))
    if fermo:                                    # niente da mandare: il Doc non si legge nemmeno
        return None, {'scritto': 0}
    st = dict(st)
    res = sincronizza(api, st['docId'], st['base'], l['voci'], (st.get('titolo', ''), l['titolo'], st.get('titolo_loc')),
                      (st.get('abstract'), l['abstract'], st.get('abstract_loc')), (st.get('appunti'), l['appunti']),
                      (st.get('vuote_chiavi'), st.get('vuote_rev')), rifai_elenco=st.get('tentativi_livelli', 0) < 3,
                      imponi=bool(st.get('imponi') or st.get('verifica') or not st.get('livelli_ok', True)), altri=st.get('altri_livelli'))
    st.pop('imponi', None)
    st = dict(st, base=_solo_base(res['voci']), ora=datetime.now().isoformat(timespec='seconds'), versione=api.versione(st['docId']))
    st['vuote_chiavi'], st['vuote_rev'] = (res.get('vuote') or (None, None))
    st['livelli_ok'] = res['livelli_ok']         # livelli del Doc da rifare al giro dopo; al terzo tentativo fallito si smette e si avvisa
    st['tentativi_livelli'] = 0 if st['livelli_ok'] else st.get('tentativi_livelli', 0) + 1
    st['altri_livelli'] = res['altri']
    st['titoloDoc'], st['rev'] = res['titoloDoc'] or st.get('titoloDoc'), res['rev']
    st['verifica'] = bool(res['scritto'])        # dopo un giro che ha scritto, il giro dopo rilegge tutto il Doc (Docs rifà l'elenco da sé)
    if res['titolo'] is not None:
        st['titolo'], st['titolo_loc'] = res['titolo'], l['titolo']
    if res['abstract'] is not None:
        st['abstract'], st['abstract_loc'] = res['abstract'], l['abstract']
    if 'inizi' not in st or res['inizi'] == (proj.get('inizi') or [1, 1, 1, 1]):
        st['inizi'] = res['inizi']
    st['appunti'] = res['appunti']
    return st, {'scritto': res['scritto'], 'livelli': res['livelli_diversi'], 'bloccati': res['bloccati'], 'sostituiti': res['sostituiti']}


def novita(api, st, proj):
    """Doc → Texteract, solo all'apertura di un testo (RAV, 28/12). Legge e non scrive nulla, né nel Doc né nello stato.

    Restituisce (progetto con ciò che è cambiato nel Doc dall'ultimo giro, stato da ricordare se la pagina lo prende), o (None, None).
    I due vanno salvati insieme: con il testo nuovo e la base vecchia il giro dopo prenderebbe le novità del Doc per modifiche di qui. Ciò che Texteract ha cambiato e non ha
    ancora mandato resta com'è: una sezione, il titolo o l'Abstract cambiati qui non si prendono mai dal Doc."""
    l = _stato_locale(st, proj)
    doc = api.get(st['docId'])
    api.titolo_doc = doc.get('title')            # il nome attuale del Google Doc, per l'elenco dei testi
    remoto = leggi(doc)
    if not remoto and l['voci']:
        return None, None                        # Doc vuoto o illeggibile: mai svuotare un testo
    base = riconcilia(st['base'], l['voci'], remoto)
    rem, note = {v['key']: v for v in remoto}, {b['key'] for b in base}
    m = allinea(base, l['voci'])
    usate = {i for i in m if i is not None}
    # tutte le sezioni in fila, anche quelle senza titolo (il Doc non le conosce): quelle che il Doc non ha cambiato restano
    # tali e quali, con blocchi, colori e note
    file = []

    def stendi(ss, lv):
        for x in ss:
            file.append({'level': lv, 's': {k: v for k, v in x.items() if k != 'sections'}, 'key': None})
            stendi(x.get('sections') or [], lv + 1)
    stendi(copy.deepcopy(proj.get('sections') or []), 0)
    con_titolo = [x for x in file if ' '.join(str(x['s'].get('title', '')).split())]
    blocco = lambda t: [{'title': '', 'text': t, 'collapsed': False, 'status': '', 'notes': []}] if t else []
    via, cambiate = set(), False
    prese, tenute = {}, {b['key']: b for b in base}      # la base nuova: voci prese dal Doc, voci che restano com'erano
    da_se = bool(st.get('verifica')) and st.get('rev') == revisione_doc(doc)
    prendi = lambda k, lv: not st.get('imponi') and (not da_se or (st.get('altri_livelli') or {}).get(k) == lv)
    for j, (x, v) in enumerate(zip(con_titolo, l['voci'])):
        b = base[m[j]] if m[j] is not None else None
        if b is None:
            continue
        x['key'], r = b['key'], rem.get(b['key'])
        # livello cambiato nel Doc e non qui. Se nessuno ha toccato il Doc dopo le nostre scritture è Docs che ha rifatto
        # l'elenco da sé: lo rimette a posto il giro, non si prende
        if r and v['level'] == b['level'] != r['level'] and prendi(b['key'], r['level']):
            x['level'] = r['level']; cambiate = True
            b = tenute[b['key']] = dict(b, level=r['level'])
        if not _intatta(v, b):
            continue                             # cambiata qui: resta quella di Texteract
        if r is None:
            via.add(id(x)); cambiate = True      # tolta nel Doc, intatta qui
            del tenute[b['key']]
        elif not _uguale_doc(r, b) and not _uguale_doc(r, v):
            if r['title'] == b['title'] and not r['text']:
                continue                         # la nota è vuota nel Doc: qui resta
            x['s']['title'] = r['title']; cambiate = True
            if r['text'] and r['text'] != b['text']:
                x['s']['blocks'] = blocco(r['text'])
            prese[b['key']] = dict(r, level=b['level'])
    file = [x for x in file if id(x) not in via]
    ripresa = {b['key'] for i, b in enumerate(base) if i not in usate and b['key'] in rem and not _uguale_doc(rem[b['key']], b)}
    qui, sopra = {x['key'] for x in file if x['key']}, None
    for r in remoto:                             # aggiunte nel Doc (o tolte qui ma cambiate nel Doc: si riprendono)
        if r['key'] not in note or r['key'] in ripresa:
            pos = next((n for n, x in enumerate(file) if x['key'] == sopra), -1)
            file.insert(pos + 1, {'level': r['level'], 'key': r['key'], 's': {'title': r['title'], 'colore': '', 'blocks': blocco(r['text'])}})
            qui.add(r['key']); cambiate = True
            prese[r['key']] = dict(r)
        if r['key'] in qui:
            sopra = r['key']
    # ordine cambiato nel Doc e non qui: ogni sezione porta con sé quelle senza titolo che la seguono
    ord_doc = [r['key'] for r in remoto if r['key'] in qui]
    ord_qui = [x['key'] for x in file if x['key']]
    if ord_qui != ord_doc and sorted(ord_qui) == sorted(ord_doc) and [i for i in m if i is not None] == sorted(i for i in m if i is not None) \
            and all(i is not None for i in m):
        testa, gruppi = [], {}
        for x in file:
            if x['key']:
                g = gruppi[x['key']] = [x]
            elif gruppi:
                g.append(x)
            else:
                testa.append(x)
        file = testa + [x for k in ord_doc for x in gruppi[k]]; cambiate = True
    out = dict(proj)
    if cambiate:
        secs, pila = [], []
        for x in file:
            n = dict(x['s'], sections=[])
            del pila[min(x['level'], len(pila)):]
            (pila[-1]['sections'] if pila else secs).append(n); pila.append(n)
        out['sections'] = secs
    # base nuova, nell'ordine del Doc; ciò che nel Doc non c'è più ma qui è cambiato resta dopo la voce che lo precedeva
    nuova = [prese.get(r['key']) or tenute[r['key']] for r in remoto if r['key'] in prese or r['key'] in tenute]
    for n, b in enumerate(base):
        if b['key'] in tenute and b['key'] not in rem:
            pos = {x['key']: q for q, x in enumerate(nuova)}
            sopra = [pos[x['key']] for x in base[:n] if x['key'] in pos]
            nuova.insert(sopra[-1] + 1 if sopra else 0, b)
    chiavi = [x['key'] for x in file if ' '.join(str(x['s'].get('title', '')).split())]
    for k, v in zip(chiavi, voci_da_progetto(out)):
        if k in prese and v['text'] != prese[k]['text']:
            prese[k]['tl'] = v['text']
    st = dict(st, base=_solo_base(nuova), titoloDoc=doc.get('title') or st.get('titoloDoc'))
    altro = False
    rt, za = intestazione(doc), zona_abstract(doc)
    t_rem, a_rem = (rt['text'] if rt else ''), (za['text'] if za else '')
    if t_rem.strip() and t_rem != st.get('titolo') and t_rem != l['titolo'] and l['titolo'] == st.get('titolo_loc', st.get('titolo')):
        out['titolo'] = st['titolo'] = st['titolo_loc'] = t_rem; altro = True
    # una parte vuota nel Doc non svuota mai quella di qui (28/12): può essere una lettura mancata, e il testo vale di più
    if a_rem.strip() and a_rem != (st.get('abstract') or '') and norma_abstract(a_rem) != norma_abstract(l['abstract']) and \
            norma_abstract(l['abstract']) == norma_abstract(st.get('abstract_loc', st.get('abstract'))):
        out['abstract'] = st['abstract'] = st['abstract_loc'] = a_rem; altro = True
    sa = scheda_appunti(doc)
    p_rem = sa['text'] if sa else ''
    if p_rem.strip() and p_rem != (st.get('appunti') or '') and p_rem != l['appunti'] and l['appunti'] == (st.get('appunti') or ''):
        out['appunti'] = st['appunti'] = p_rem; altro = True
    i_rem, i_loc = inizi(doc), proj.get('inizi') or [1, 1, 1, 1]
    if remoto and i_rem != st.get('inizi', i_loc) and i_rem != i_loc:
        out['inizi'] = st['inizi'] = i_rem; altro = True
    return (out, st) if cambiate or altro else (None, None)
