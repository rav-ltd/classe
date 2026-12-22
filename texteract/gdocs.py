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
import json, re, difflib, urllib.request, urllib.parse, time, configparser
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
    cambiato da tutte e due le parti → vince il Doc, come per titolo e Abstract, e la versione di Texteract va nelle copie.
    Al primo giro (base None) con la scheda già piena e uno Scratchpad pieno e diverso: conflitto.
    Restituisce {'appunti': testo dopo il giro, 'scartati': testo scartato o None, 'scritto': n richieste}."""
    sa = scheda_appunti(doc)
    rem, loc = (sa['text'] if sa else ''), norma_appunti(locale)
    if base is None:
        base = '' if (not rem.strip() or not loc.strip()) else None
    if loc == rem:
        return {'appunti': rem, 'scartati': None, 'scritto': 0}
    if base is not None and rem == base:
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
        return {'appunti': loc, 'scartati': None, 'scritto': n}
    if base is not None and loc == base:
        return {'appunti': rem, 'scartati': None, 'scritto': 0}
    return {'appunti': rem, 'scartati': loc, 'scritto': 0}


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


# ------------------------------------------------------------------ confronto a tre

def _uguale(a, b):
    return a['level'] == b['level'] and a['title'] == b['title'] and a['text'] == b['text']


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
        elif cl and cr and not _uguale_doc(l, r):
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
    noti = {b['key'] for b in base}
    m = allinea(base, locale)
    libere = {}
    for j, i in enumerate(m):
        if i is None:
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


def livelli_voluti(base, locale, remoto):
    """Il livello che ogni voce di `remoto` (il Doc dopo le scritture) deve avere: quello di Texteract per ogni voce che
    Texteract ha (i livelli sono suoi, 22/12), quello del Doc per le voci che ci sono solo nel Doc."""
    sm = difflib.SequenceMatcher(None, [v['title'] for v in remoto], [v['title'] for v in locale], autojunk=False)
    out = [v['level'] for v in remoto]
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op != 'equal':
            continue
        for k in range(i2 - i1):
            out[i1 + k] = locale[j1 + k]['level']
    return out


def richieste_livelli(remoto, livelli):
    """Rifà l'elenco del corpo con i livelli voluti (uno per voce di `remoto`), solo se cambiano.

    Docs non sposta il livello di una voce esistente: si tolgono i punti, si azzerano i rientri,
    si mettono tante tabulazioni quanto il livello e si ricrea l'elenco (procedura di ipertesto-rav-ltd).
    """
    if all(v['level'] == l for v, l in zip(remoto, livelli)):
        return []
    da, a = remoto[0]['start'], remoto[-1]['end']
    rq = [{'deleteParagraphBullets': {'range': {'startIndex': da, 'endIndex': a}}},
          {'updateParagraphStyle': {'range': {'startIndex': da, 'endIndex': a},
                                    'paragraphStyle': {'indentStart': {'magnitude': 0, 'unit': 'PT'},
                                                       'indentFirstLine': {'magnitude': 0, 'unit': 'PT'}},
                                    'fields': 'indentStart,indentFirstLine'}}]
    tot = 0
    for v, l in sorted(zip(remoto, livelli), key=lambda x: -x[0]['start']):
        if l:
            rq.append({'insertText': {'location': {'index': v['start']}, 'text': '\t' * l}}); tot += l
    rq.append({'createParagraphBullets': {'range': {'startIndex': da, 'endIndex': a + tot},
                                          'bulletPreset': 'NUMBERED_DECIMAL_NESTED'}})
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

def sincronizza(api, doc_id, base, locale, scelte=None, titoli=('', ''), abstracts=(None, ''), appunti=None, vuote=None,
                rifai_elenco=True):
    """Un giro: legge il Doc, confronta, scrive nel Doc ciò che è cambiato in Texteract, rilegge.

    base: voci (con key) dell'ultimo giro, o None al primo collegamento (il Doc vince).
    scelte: {key: 'locale'|'doc'} per i conflitti già decisi da RAV.
    Restituisce {'voci': voci del Doc dopo il giro, 'conflitti': [...], 'scritto': n richieste}.
    """
    scelte = scelte or {}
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
    if base is not None:
        base = riconcilia(base, locale, remoto)     # scritture di un giro rimasto a metà: già fatte, non da rimandare
    rt = intestazione(doc)
    t_base, t_loc = titoli
    t_rem = rt['text'] if rt else ''
    za = zona_abstract(doc)
    a_rem = za['text'] if za else ''
    a_base, a_loc = abstracts
    if a_base is None:              # primo giro con l'Abstract: vince il Doc, Texteract non vi scrive nulla
        a_base = a_loc = a_rem
    if base is None:
        return {'voci': remoto, 'conflitti': [], 'scritto': 0, 'titolo': t_rem, 'inizi': inizi(doc), 'abstract': a_rem}
    diff = confronta(base, locale, remoto)
    # il Doc è cambiato davvero dall'ultimo giro? (voci tolte, aggiunte o diverse rispetto alla base). Se no, Texteract non
    # riscrive il testo aperto con ciò che rilegge: una rilettura imperfetta non deve mai sovrascrivere il lavoro di RAV.
    per_chiave, chiavi = {v['key']: v for v in remoto}, {b['key'] for b in base}
    doc_cambiato = any(b['key'] not in per_chiave or not _uguale_doc(per_chiave[b['key']], b) for b in base) or \
        any(v['key'] not in chiavi for v in remoto)
    aperti, risolti = [], []
    for c in diff['conflitti']:
        s = scelte.get(c['key'])
        if s == 'locale':
            diff['manda'].append((c['key'], c['locale']))
        if s in ('locale', 'doc'):
            risolti.append(dict(c, scelta=s))
        else:
            aperti.append(c)
    if aperti:
        return {'voci': remoto, 'conflitti': aperti, 'scritto': 0, 'titolo': t_rem, 'inizi': inizi(doc), 'abstract': a_rem}
    rem = {v['key']: v for v in remoto}
    corpo, nuove = piano_corpo(remoto, diff)
    titolo, abstract = t_rem, a_rem
    if a_loc != a_base and a_rem == a_base and za and za['ok']:
        corpo += richieste_abstract(za, a_loc)       # fra il titolo e l'elenco: dopo l'elenco, prima del titolo
        abstract = a_loc
    if t_loc != t_base and t_rem == t_base and t_loc.strip():
        corpo += richieste_intestazione(rt, t_loc)   # il titolo generale sta prima di tutto: va per ultimo
        titolo = t_loc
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
    # livelli: dopo le scritture ogni voce del Doc prende il livello di Texteract se in Texteract è nuova o vi ha cambiato livello;
    # le altre tengono quello del Doc. Le voci si accoppiano per titolo (prima si chiedeva che tutti i titoli fossero uguali: con
    # una sezione cambiata nel Doc o una voce vuota il controllo saltava e le sezioni nuove restavano al livello di quella sopra)
    livelli_diversi = []
    if not any(True for c in diff['conflitti'] if scelte.get(c['key']) == 'doc'):
        livelli = livelli_voluti(base, locale, remoto)
        rq = richieste_livelli(remoto, livelli) if remoto else []
        if rq and (inizi(doc) != [1, 1, 1, 1] or not rifai_elenco):
            # rifare l'elenco lo farebbe ripartire da 1 (l'API non sa fissare il numero di partenza): il Doc tiene i suoi
            # livelli, Texteract i suoi, e la pagina avvisa (22/12, «0 Introduzione» diventata «1»)
            livelli_diversi = [v['title'] for v, l in zip(remoto, livelli) if v['level'] != l]
            rq = []
        if rq:
            api.batch(doc_id, rq)
            scritto += len(rq)
            remoto = leggi(api.get(doc_id))
    # i livelli del Doc sono quelli voluti? Se no il giro dopo non si ferma al giro rapido e riprova (Docs può rifare l'elenco
    # da sé anche dopo la rilettura). Le voci rimandate hanno i livelli di Texteract.
    voluti = livelli_voluti(base, locale, remoto)
    # con l'elenco che non parte da 1 i livelli non si rifanno (avviso nella pagina): non c'è niente da riprovare
    livelli_ok = [v['level'] for v in remoto] == voluti or bool(livelli_diversi)
    voci_t = [dict(v, level=l) for v, l in zip(remoto, voluti)]
    if corpo or note:
        rt = intestazione(doc)
        titolo = rt['text'] if rt else ''
        za = zona_abstract(doc)
        abstract = za['text'] if za else ''
    ris = {'voci': voci_t, 'livelli_ok': livelli_ok, 'conflitti': [], 'scritto': scritto, 'risolti': risolti, 'titolo': titolo, 'inizi': inizi(doc),
           'abstract': abstract, 'doc_cambiato': doc_cambiato or any(c['scelta'] == 'doc' for c in risolti),
           'livelli_diversi': livelli_diversi}
    if appunti is not None:          # (base, testo dello Scratchpad): la scheda è un'altra, gli indici non si toccano
        ga = giro_appunti(api, doc_id, doc, appunti[0], appunti[1])
        ris['appunti'], ris['appunti_scartati'] = ga['appunti'], ga['scartati']
        ris['scritto'] += ga['scritto']
    if voci_vuote(doc) or vuote:
        fin = api.get(doc_id)                    # stato finale, dopo tutte le scritture del giro
        ris['vuote'] = ([v['key'] for v in voci_vuote(fin)], revisione_doc(fin))
    return ris
