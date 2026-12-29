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


def _giro(token, st_json, proj_json, fai):
    TOKEN['t'] = token
    try:
        return json.dumps(fai(json.loads(st_json), json.loads(proj_json)), ensure_ascii=False)
    except OSError as e:
        return json.dumps({'offline': True, 'motivo': str(e)[:200]})
    except RuntimeError as e:
        return json.dumps({'errore': str(e)[:300]})


def giro(token, st_json, proj_json, prima_json='null'):
    """Come api_docSync, senza file: Texteract → Doc e basta. Restituisce lo stato nuovo e ciò che nel Doc è stato sostituito.
    `extra`: ciò che il Doc non tiene, se è cambiato dall'ultimo scambio (`prima`)."""
    def fai(st, proj):
        nuovo, esito = gdocs.manda(API, st, proj)
        ex = gdocs.extra_da(proj)
        return dict(esito, stato=nuovo, extra=None if ex == json.loads(prima_json) else ex)
    return _giro(token, st_json, proj_json, fai)


def apri(token, st_json, proj_json, extra_json='null', prima_json='null'):
    """Come api_docApri: il testo con le novità del Doc e degli extra, o None; e il nome attuale del Google Doc."""
    def fai(st, proj):
        nuovo, stato = gdocs.novita(API, st, proj)
        ex, prima = json.loads(extra_json), json.loads(prima_json)
        if ex and ex != prima:
            con = gdocs.con_extra(nuovo or proj, ex, prima)
            if con != (nuovo or proj):
                nuovo = con
        return {'project': nuovo, 'stato': stato, 'titolo': getattr(API, 'titolo_doc', None)}
    return _giro(token, st_json, proj_json, fai)


def pulisci(proj_json):
    """Solo al passaggio dal vecchio .json: senza le sottosezioni vuote doppie."""
    return json.dumps(gdocs.togli_doppioni(json.loads(proj_json))[0], ensure_ascii=False)


def conExtra(proj_json, extra_json):
    return json.dumps(gdocs.con_extra(json.loads(proj_json), json.loads(extra_json)), ensure_ascii=False)


def extraUnito(proj_json, extra_json, prima_json):
    """Gli extra da scrivere: quelli di qui più ciò che nel frattempo ha cambiato un altro dispositivo."""
    return json.dumps(gdocs.extra_unito(json.loads(proj_json), json.loads(extra_json), json.loads(prima_json)), ensure_ascii=False)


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
