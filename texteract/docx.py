"""Da progetto dell'app a .docx con titoli, corsivi, note a piè di pagina vere e testo IA colorato.

Solo libreria standard. Le regole del testo sono quelle di Texteract (Code.gs, parseCells_ e typoCells_):
  _così_ = corsivo · **così** = grassetto · ==così== = giallo · \\_ \\* \\\\ = caratteri letterali · * isolato = nota (testo in block.notes[i];
  una nota vuota lascia l'asterisco) · \\ue000…\\ue001 = testo scritto dall'IA.
Google Drive, importando il .docx, ne fa un Google Doc con Titoli 1-4 e note vere.
"""
import re, zipfile
from xml.sax.saxutils import escape

CFG = {
    'FONT': 'Garamond', 'BODY_PT': 12, 'LINE_PCT': 115, 'FIRST_INDENT_PT': 18, 'PARA_BELOW_PT': 0,
    'ALIGN': 'left', 'HEADING_PT': [22, 18, 15, 13], 'NOTE_PT': 10, 'QUOTES': 'guillemets',
    'AI_COLOR': 'E07A00', 'AI_COLOR_IN_DOC': True,
}
AI_ON, AI_OFF = '\ue000', '\ue001'
LN = re.compile(r'[^\W_]', re.U)


def cells_of(raw, notes=None, st=None):
    """Testo grezzo → celle {c,it,ai} o {star,note}."""
    st = st if st is not None else [0]
    raw = re.sub(r'\r\n?|[\u2028\u2029]', '\n', str(raw or ''))
    toks, i = [], 0
    while i < len(raw):
        c = raw[i]
        if c == '\\' and i + 1 < len(raw) and raw[i + 1] in '*_\\':
            toks.append(('ch', raw[i + 1])); i += 2; continue
        if c in '*=' and raw[i + 1:i + 2] == c:
            toks.append(('b' if c == '*' else 'hl', None)); i += 2; continue
        toks.append(('it', None) if c == '_' else ('star', None) if c == '*' else ('ai', True) if c == AI_ON
                    else ('ai', False) if c == AI_OFF else ('ch', c))
        i += 1
    if sum(1 for t in toks if t[0] == 'it') % 2:
        k = max(j for j, t in enumerate(toks) if t[0] == 'it'); toks[k] = ('ch', '_')
    for kind, lit in (('b', '**'), ('hl', '==')):
        if sum(1 for t in toks if t[0] == kind) % 2:
            k = max(j for j, t in enumerate(toks) if t[0] == kind); toks[k] = ('ch', lit)
    cells, it, ai, bd, hl = [], False, False, False, False
    for k, v in toks:
        if k == 'it':
            it = not it
        elif k == 'b':
            bd = not bd
        elif k == 'hl':
            hl = not hl
        elif k == 'ai':
            ai = v
        elif k == 'star':
            n = notes[st[0]] if notes and st[0] < len(notes) else None
            st[0] += 1
            cells.append({'star': True, 'note': n} if n and str(n).strip() else {'c': '*', 'it': it, 'ai': ai, 'b': bd, 'hl': hl})
        else:
            cells.append({'c': v, 'it': it, 'ai': ai, 'b': bd, 'hl': hl})
    return cells


def typo(cells):
    ch = lambda x: '' if x is None else ('*' if x.get('star') else x['c'])
    a = list(cells)
    get = lambda i: a[i] if 0 <= i < len(a) else None
    for i, x in enumerate(a):
        if x.get('star') or x['c'] != "'":
            continue
        p = ch(get(i - 1))
        if (p and LN.match(p)) or ((not p or re.match(r'[\s(\[«“]', p)) and re.match(r'\d', ch(get(i + 1))) and re.match(r'\d', ch(get(i + 2)))):
            a[i] = dict(x, c='’')
    b, i = [], 0
    while i < len(a):
        x = a[i]
        if not x.get('star') and x['c'] == '.' and all(get(i + k) and not get(i + k).get('star') and get(i + k)['c'] == '.' for k in (1, 2)):
            b.append(dict(x, c='…')); i += 3
        else:
            b.append(x); i += 1
    if CFG['QUOTES'] == 'none':
        return b
    q = ('“', '”') if CFG['QUOTES'] == 'curly' else ('«', '»')
    out = []
    for x in b:
        if not x.get('star') and x['c'] == '"':
            p = ch(out[-1]) if out else ''
            x = dict(x, c=q[0] if (not p or re.match(r'[\s(\[{—–\-«“]', p)) else q[1])
        out.append(x)
    return out


def lines(cells):
    """Celle → righe (paragrafi), senza righe vuote."""
    out, cur = [], []
    for x in cells:
        if not x.get('star') and x['c'] == '\n':
            out.append(cur); cur = []
        else:
            cur.append(x)
    out.append(cur)
    res = []
    for l in out:
        while l and not l[-1].get('star') and l[-1]['c'].isspace():
            l.pop()
        while l and not l[0].get('star') and l[0]['c'].isspace():
            l.pop(0)
        if l:
            res.append(l)
    return res


class Doc:
    def __init__(self):
        self.body, self.notes = [], []

    def runs(self, cells, note_style=False):
        xml, buf, key = [], '', None

        def flush():
            nonlocal buf
            if buf:
                it, ai, bd, hl = key
                rpr = ('<w:b/>' if bd else '') + ('<w:i/>' if it else '') + ('<w:color w:val="%s"/>' % CFG['AI_COLOR'] if ai and CFG['AI_COLOR_IN_DOC'] else '') + ('<w:highlight w:val="yellow"/>' if hl else '')
                xml.append('<w:r>%s<w:t xml:space="preserve">%s</w:t></w:r>' % ('<w:rPr>%s</w:rPr>' % rpr if rpr else '', escape(buf)))
            buf = ''
        for x in cells:
            if x.get('star'):
                flush()
                nid = len(self.notes) + 1
                self.notes.append(self.para(typo(cells_of(x['note'])), 'FootnoteText', note_ref=True))
                xml.append('<w:r><w:rPr><w:rStyle w:val="FootnoteReference"/></w:rPr><w:footnoteReference w:id="%d"/></w:r>' % nid)
                continue
            k = (x['it'], x['ai'], x.get('b', False), x.get('hl', False))
            if k != key:
                flush(); key = k
            buf += x['c']
        flush()
        return ''.join(xml)

    def para(self, cells, style='Normal', note_ref=False):
        pre = ''
        if note_ref:
            pre = '<w:r><w:rPr><w:rStyle w:val="FootnoteReference"/></w:rPr><w:footnoteRef/></w:r><w:r><w:t xml:space="preserve"> </w:t></w:r>'
        return '<w:p><w:pPr><w:pStyle w:val="%s"/></w:pPr>%s%s</w:p>' % (style, pre, self.runs(cells))

    def add_heading(self, level, title):
        self.body.append(self.para(typo([{'c': c, 'it': False, 'ai': False} for c in ' '.join(str(title).split())]), 'Heading%d' % level))

    def add_block(self, b, impagina=False):
        st = [0]
        testo = b.get('text', '')
        if impagina:
            testo = senza_biblio(testo)
        cells = typo(cells_of(testo, b.get('notes') or [], st))
        for l in lines(cells):
            lista = impagina and ''.join(x.get('c', '') for x in l[:2]) in ('– ', '- ', '• ')
            if lista:
                l = [{'c': '–', 'it': False, 'ai': False}, {'c': '\u2002', 'it': False, 'ai': False}] + l[2:]
            self.body.append(self.para(l, 'Lista' if lista else 'Normal'))


TRATTINO = re.compile(r'^[ \t]*[—–-]{1,3}[ \t]*$', re.M)


def senza_biblio(testo):
    """Il testo fino alla prima riga che contiene soltanto un trattino (—, –, - o anche -- e ---): dopo c'è la bibliografia, che l'export lascia fuori
    (RAV, 20/12: «trasformando le sezioni (originariamente in nota) in parti di testo senza fare figurare le parti dopo il
    trattino»)."""
    m = TRATTINO.search(testo or '')
    return testo[:m.start()] if m else (testo or '')


def styles():
    f, pt = CFG['FONT'], lambda n: int(n * 2)
    rfont = '<w:rFonts w:ascii="%s" w:hAnsi="%s" w:cs="%s"/>' % (f, f, f)
    h = ''.join(
        '<w:style w:type="paragraph" w:styleId="Heading{n}"><w:name w:val="heading {n}"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/>'
        '<w:pPr><w:keepNext/><w:spacing w:before="{b}" w:after="120"/><w:ind w:firstLine="0"/><w:outlineLvl w:val="{o}"/></w:pPr>'
        '<w:rPr><w:b/><w:sz w:val="{s}"/></w:rPr></w:style>'.format(n=n + 1, o=n, s=pt(CFG['HEADING_PT'][n]), b=360 - 60 * n) for n in range(4))
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:docDefaults><w:rPrDefault><w:rPr>%s<w:sz w:val="%d"/><w:lang w:val="it-IT"/></w:rPr></w:rPrDefault></w:docDefaults>'
            '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/>'
            '<w:pPr><w:spacing w:after="%d" w:line="%d" w:lineRule="auto"/><w:ind w:firstLine="%d"/><w:jc w:val="%s"/></w:pPr></w:style>'
            '%s'
            '<w:style w:type="paragraph" w:styleId="FootnoteText"><w:name w:val="footnote text"/><w:basedOn w:val="Normal"/>'
            '<w:pPr><w:spacing w:after="0" w:line="240" w:lineRule="auto"/><w:ind w:firstLine="0"/></w:pPr><w:rPr><w:sz w:val="%d"/></w:rPr></w:style>'
            '<w:style w:type="paragraph" w:styleId="TitoloTesto"><w:name w:val="Titolo del testo"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/>'
            '<w:pPr><w:spacing w:before="0" w:after="480"/><w:ind w:firstLine="0"/><w:jc w:val="center"/></w:pPr><w:rPr><w:sz w:val="%d"/><w:szCs w:val="%d"/></w:rPr></w:style>'
            '<w:style w:type="paragraph" w:styleId="Lista"><w:name w:val="List Paragraph"/><w:basedOn w:val="Normal"/>'
            '<w:pPr><w:ind w:left="567" w:hanging="283"/></w:pPr></w:style>'
            '<w:style w:type="paragraph" w:styleId="Footer"><w:name w:val="footer"/><w:basedOn w:val="Normal"/>'
            '<w:pPr><w:ind w:firstLine="0"/><w:jc w:val="center"/></w:pPr><w:rPr><w:sz w:val="%d"/></w:rPr></w:style>'
            '<w:style w:type="character" w:styleId="FootnoteReference"><w:name w:val="footnote reference"/><w:rPr><w:vertAlign w:val="superscript"/></w:rPr></w:style>'
            '</w:styles>') % (rfont, pt(CFG['BODY_PT']), CFG['PARA_BELOW_PT'] * 20, int(240 * CFG['LINE_PCT'] / 100),
                              CFG['FIRST_INDENT_PT'] * 20, 'both' if CFG['ALIGN'] == 'justify' else 'left', h, pt(26), pt(26), pt(CFG['NOTE_PT']), pt(CFG['NOTE_PT']))


W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'


def scrivi(project, path, titolo=None, impagina=False):
    """impagina=True: documento da leggere (Export): titolo generale, titoli numerati, testo giustificato senza le
    bibliografie, numeri di pagina, niente colore del testo IA."""
    d = Doc()
    salva = dict(CFG)
    if impagina:
        CFG.update(ALIGN='justify', AI_COLOR_IN_DOC=False)
        if project.get('titolo'):
            d.body.append(d.para(typo([{'c': c, 'it': False, 'ai': False} for c in ' '.join(str(project['titolo']).split())]), 'TitoloTesto'))
        if (project.get('abstract') or '').strip():      # l'Abstract dopo il titolo, come testo (RAV, 20/12)
            d.add_block({'text': project['abstract']}, impagina)
    inizi = project.get('inizi') or [1, 1, 1, 1]

    def walk(lst, depth, numero):
        for i, s in enumerate(lst or []):
            n = numero + [i + (inizi[min(depth - 1, 3)] if impagina else 1)]
            t = s.get('title') or ''
            if impagina and depth <= 3 and t:
                t = '.'.join(map(str, n)) + '  ' + t
            if s.get('title') or depth <= 4:
                d.add_heading(min(depth, 4), t)
            for b in s.get('blocks') or []:
                if (b.get('kind') or 'text') == 'text':
                    d.add_block(b, impagina)
            walk(s.get('sections'), depth + 1, n)
    try:
        walk(project.get('sections'), 1, [])
        stili = styles()
    finally:
        CFG.clear(); CFG.update(salva)
    sep = ('<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
           '<w:footnote w:type="continuationSeparator" w:id="0"><w:p><w:r><w:continuationSeparator/></w:r></w:p></w:footnote>')
    notes = ''.join('<w:footnote w:id="%d">%s</w:footnote>' % (i + 1, p) for i, p in enumerate(d.notes))
    files = {
        '[Content_Types].xml': '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
            '<Override PartName="/word/settings.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.settings+xml"/>'
            '<Override PartName="/word/footer1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/>'
            '<Override PartName="/word/footnotes.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"/>'
            '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/></Types>',
        '_rels/.rels': '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/></Relationships>',
        'docProps/core.xml': '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>%s</dc:title></cp:coreProperties>' % escape(titolo or ''),
        'word/_rels/document.xml.rels': '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/settings" Target="settings.xml"/>'
            '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes" Target="footnotes.xml"/>'
            '<Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer" Target="footer1.xml"/></Relationships>',
        'word/settings.xml': '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:settings %s><w:footnotePr><w:footnote w:id="-1"/><w:footnote w:id="0"/></w:footnotePr></w:settings>' % W,
        'word/styles.xml': stili,
        'word/footer1.xml': '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:ftr %s><w:p><w:pPr><w:pStyle w:val="Footer"/></w:pPr>'
            '<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> PAGE </w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>1</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r></w:p></w:ftr>' % W,
        'word/footnotes.xml': '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:footnotes %s>%s%s</w:footnotes>' % (W, sep, notes),
        'word/document.xml': '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document %s><w:body>%s'
            '<w:sectPr>%s<w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1417" w:right="1134" w:bottom="1134" w:left="1134" w:header="708" w:footer="708" w:gutter="0"/></w:sectPr>'
            '</w:body></w:document>' % (W, ''.join(d.body), '<w:footerReference w:type="default" r:id="rId4"/>' if impagina else ''),
    }
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        for k, v in files.items():
            z.writestr(k, v)
    return len(d.notes)
