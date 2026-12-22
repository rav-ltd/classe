"""Ponte di Texteract web: le stesse funzioni di server.py per il Doc e l'Export, senza file locali né rclone.
Gira in Pyodide, dentro un Web Worker; le chiamate a Google passano da XMLHttpRequest sincrono con il token
che la pagina ottiene da Google Identity Services (ambito drive.file). Lo stato del collegamento sta nel testo."""
import json, time, re
from datetime import datetime
import gdocs, docx, matrice
from js import XMLHttpRequest, Uint8Array

TOKEN = {'t': ''}


def _xhr(metodo, url, corpo=None, ctype='application/json', binario=False):
    x = XMLHttpRequest.new()
    x.open(metodo, url, False)
    x.setRequestHeader('Authorization', 'Bearer ' + TOKEN['t'])
    if binario:
        x.responseType = 'arraybuffer'
    if corpo is not None:
        x.setRequestHeader('Content-Type', ctype)
        x.send(_u8(corpo) if isinstance(corpo, (bytes, bytearray)) else corpo)
    else:
        x.send()
    if x.status == 0:
        raise OSError('offline')
    if x.status >= 400:
        testo = '' if binario else str(x.responseText)[:500]
        raise RuntimeError('Google %d: %s' % (x.status, testo))
    if binario:
        return bytes(Uint8Array.new(x.response).to_py())
    return x.responseText


def _u8(b):
    from pyodide.ffi import to_js
    return to_js(memoryview(bytes(b)))


class Docs(gdocs.Docs):
    def __init__(self):
        pass

    def _token(self):
        return TOKEN['t']

    def _chiama(self, metodo, url, corpo=None):
        r = _xhr(metodo, url, None if corpo is None else json.dumps(corpo))
        return json.loads(r) if r else {}

    def pdf(self, docx_bytes, nome):
        conf = 'texteract-%s' % int(time.time())
        meta = json.dumps({'name': nome + ' (provvisorio per il PDF)', 'mimeType': 'application/vnd.google-apps.document'}).encode()
        corpo = (b'--' + conf.encode() + b'\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n' + meta +
                 b'\r\n--' + conf.encode() + b'\r\nContent-Type: application/vnd.openxmlformats-officedocument.wordprocessingml.document\r\n\r\n' +
                 docx_bytes + b'\r\n--' + conf.encode() + b'--')
        fid = json.loads(_xhr('POST', 'https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&fields=id', corpo,
                              'multipart/related; boundary=' + conf))['id']
        try:
            return _xhr('GET', 'https://www.googleapis.com/drive/v3/files/%s/export?mimeType=application/pdf' % fid, binario=True)
        finally:
            try:
                _xhr('DELETE', 'https://www.googleapis.com/drive/v3/files/%s' % fid)
            except Exception:
                pass


API = Docs()


def pronto():
    return True


def _solo_voci(voci):
    return [{k: v[k] for k in ('key', 'level', 'title', 'text')} for v in voci]


def collega(token, doc_id):
    """Come api_docCollega: il Doc vince. Restituisce il progetto nuovo e lo stato del collegamento."""
    TOKEN['t'] = token
    doc = API.get(doc_id)
    voci = gdocs.leggi(doc)
    if not voci:
        raise ValueError('The Doc has no numbered list of titles: it does not have the expected form.')
    rt = gdocs.intestazione(doc)
    project = gdocs.progetto_da_voci(voci); project['titolo'] = rt['text'] if rt else ''; project['inizi'] = gdocs.inizi(doc)
    za = gdocs.zona_abstract(doc); project['abstract'] = za['text'] if za else ''
    sa = gdocs.scheda_appunti(doc)
    if sa and sa['text']:
        project['appunti'] = sa['text']          # la scheda «Appunti» del Doc vince
    st = {'titolo': project['titolo'], 'abstract': project['abstract'], 'docId': doc_id,
          'url': 'https://docs.google.com/document/d/%s/edit' % doc_id, 'titoloDoc': doc.get('title'),
          'base': _solo_voci(voci), 'inizi': project['inizi'], 'versione': API.versione(doc_id),
          'ora': datetime.now().isoformat(timespec='seconds')}
    if sa:
        st['appunti'] = sa['text']
    return json.dumps({'project': project, 'stato': st}, ensure_ascii=False)


def salvaComeDoc(token, proj_json, titolo, cartella):
    """«Save as Google Doc» (RAV, 22/12: «salvare come doc e associarlo perennemente»): un Doc nuovo nella forma delle
    matrici (matrice.py), importato da Drive nella cartella del testo, messo «senza pagine» e collegato. La base del
    collegamento è il Doc come Google lo ha letto: se l'importazione cambia qualcosa (righe vuote nelle note…), il primo
    giro riscrive nel Doc la versione di Texteract, perché il Doc è uguale alla base e Texteract no."""
    TOKEN['t'] = token
    project = json.loads(proj_json)
    b = matrice.scrivi(project, titolo)
    conf = 'texteract-%s' % int(time.time())
    meta = json.dumps({'name': (titolo or 'Texteract')[:200], 'mimeType': 'application/vnd.google-apps.document',
                       'parents': [cartella] if cartella else []}).encode()
    corpo = (b'--' + conf.encode() + b'\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n' + meta +
             b'\r\n--' + conf.encode() + b'\r\nContent-Type: application/vnd.openxmlformats-officedocument.wordprocessingml.document\r\n\r\n' +
             b + b'\r\n--' + conf.encode() + b'--')
    doc_id = json.loads(_xhr('POST', 'https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&fields=id', corpo,
                             'multipart/related; boundary=' + conf))['id']
    try:
        API.batch(doc_id, [{'updateDocumentStyle': {'documentStyle': {'documentFormat': {'documentMode': 'PAGELESS'}},
                                                    'fields': 'documentFormat'}}])
    except Exception:
        pass                       # senza pagine è solo comodità: il collegamento funziona anche a pagine
    doc = API.get(doc_id)
    voci = gdocs.leggi(doc)
    rt = gdocs.intestazione(doc)
    za = gdocs.zona_abstract(doc)
    locale = gdocs.voci_da_progetto(project)
    uguale = [(v['level'], v['title'], v['text']) for v in voci] == [(v['level'], v['title'], v['text']) for v in locale]
    st = {'titolo': rt['text'] if rt else '', 'abstract': za['text'] if za else '', 'docId': doc_id,
          'url': 'https://docs.google.com/document/d/%s/edit' % doc_id, 'titoloDoc': doc.get('title'),
          'base': _solo_voci(voci), 'inizi': gdocs.inizi(doc), 'versione': API.versione(doc_id),
          'ora': datetime.now().isoformat(timespec='seconds')}
    return json.dumps({'stato': st, 'uguale': uguale, 'voci': len(voci), 'attese': len(locale)}, ensure_ascii=False)


def giro(token, st_json, proj_json, scelte_json):
    """Come api_docSync, senza file: riceve stato e progetto, restituisce il risultato e lo stato nuovo."""
    TOKEN['t'] = token
    st, proj_loc = json.loads(st_json), json.loads(proj_json)
    scelte = json.loads(scelte_json) if scelte_json else None
    locale = gdocs.voci_da_progetto(proj_loc)
    t_loc, t_base = ' '.join(str(proj_loc.get('titolo') or '').split()), st.get('titolo', '')
    a_loc = proj_loc.get('abstract') or ''
    p_loc = gdocs.norma_appunti(proj_loc.get('appunti'))
    try:
        fermo = 'titolo' in st and t_loc == t_base and st.get('abstract') == a_loc and st.get('appunti') == p_loc and 'inizi' in st and not st.get('vuote_chiavi') and st.get('livelli_ok', True) and not st.get('verifica') and \
            [(v['level'], v['title'], v['text']) for v in locale] == [(v['level'], v['title'], v['text']) for v in st['base']]
        if fermo and not scelte and st.get('versione') and API.versione(st['docId']) == st['versione']:
            return json.dumps({'cambiato': False, 'scritto': 0})
        res = gdocs.sincronizza(API, st['docId'], st['base'], locale, scelte or {}, (t_base, t_loc), (st.get('abstract'), a_loc),
                                (st.get('appunti'), p_loc), (st.get('vuote_chiavi'), st.get('vuote_rev')),
                                rifai_elenco=st.get('tentativi_livelli', 0) < 3)
        ver_doc = API.versione(st['docId'])
    except OSError as e:
        return json.dumps({'offline': True, 'motivo': str(e)[:200]})
    except RuntimeError as e:
        return json.dumps({'errore': str(e)[:300]})
    if res['conflitti']:
        return json.dumps({'conflitti': res['conflitti']}, ensure_ascii=False)
    scartate = None
    if res.get('risolti'):
        scartate = [{'sezione': c['doc']['title'], 'tenuta': c['scelta'],
                     'scartata': c['doc'] if c['scelta'] == 'locale' else c['locale']} for c in res['risolti']]
    if res.get('appunti_scartati'):
        scartate = (scartate or []) + [{'appunti scartati': res['appunti_scartati']}]
    voci = res['voci']
    p_res = res.get('appunti', p_loc)
    i_loc = proj_loc.get('inizi') or [1, 1, 1, 1]
    i_res = res.get('inizi', i_loc) if res.get('inizi', i_loc) != st.get('inizi', i_loc) else i_loc   # inizi a tre (22/12)
    # come sul Mac: le sezioni si riscrivono dal Doc solo se il Doc è cambiato davvero (RAV, 22/12)
    dal_doc = res.get('doc_cambiato', True) and \
        [(v['level'], v['title'], v['text']) for v in voci] != [(v['level'], v['title'], v['text']) for v in locale]
    uguali = res['titolo'] == t_loc and res.get('abstract', '') == a_loc and p_res == p_loc and i_res == i_loc and \
        not dal_doc
    project = None
    if not uguali:
        if dal_doc:
            scartate = (scartate or []) + [{"prima dell'aggiornamento dal Doc": proj_loc}]
            project = gdocs.progetto_da_voci(voci)
        else:
            project = {k: v for k, v in proj_loc.items()}
        project['titolo'] = res['titolo']; project['inizi'] = i_res
        project['abstract'] = res.get('abstract', '')
        gdocs.porta_colori(proj_loc, project)
        for k in ('lingua', 'obiettivo', 'appunti'):          # il Doc non le conosce: restano quelle del testo
            if proj_loc.get(k):
                project[k] = proj_loc[k]
        if p_res != p_loc:                                   # gli appunti invece vengono dalla scheda «Appunti»
            project['appunti'] = p_res
    st['base'] = _solo_voci(voci); st['ora'] = datetime.now().isoformat(timespec='seconds'); st['versione'] = ver_doc
    st['vuote_chiavi'], st['vuote_rev'] = (res.get('vuote') or (None, None))
    st['livelli_ok'] = res.get('livelli_ok', True)   # livelli del Doc da rifare al giro dopo; al terzo tentativo fallito si smette e si avvisa
    st['tentativi_livelli'] = 0 if st['livelli_ok'] else st.get('tentativi_livelli', 0) + 1
    st['verifica'] = bool(res.get('scritto'))   # dopo un giro che ha scritto, il giro dopo rilegge tutto il Doc (Docs rifà l'elenco da sé)
    st['titolo'] = res['titolo']; st['inizi'] = res.get('inizi', [1, 1, 1, 1]); st['abstract'] = res.get('abstract', '')
    if 'appunti' in res:
        st['appunti'] = res['appunti']
    return json.dumps({'cambiato': project is not None, 'project': project, 'stato': st, 'scartate': scartate,
                       'livelli': res.get('livelli_diversi') or [],
                       'scritto': res['scritto']}, ensure_ascii=False)


def esporta(token, proj_json, titolo, formato):
    """DOCX impaginato (docx.scrivi) e, per il PDF, conversione con Google. Restituisce i byte."""
    TOKEN['t'] = token
    project = json.loads(proj_json)
    f = '/tmp/export.docx'
    docx.scrivi(project, f, titolo=project.get('titolo') or titolo, impagina=True)
    b = open(f, 'rb').read()
    if formato == 'pdf':
        b = API.pdf(b, titolo)
    return b
