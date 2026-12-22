"""Da un testo di Texteract a un .docx nella forma delle matrici, che Drive importa come Google Doc da collegare.

RAV, 22/12, tramite la chat «Texteract · Android»: «nel menu file aggiungi funzione per salvare come doc e associarlo
perennemente». Forma del Doc (vedi CLAUDE.md, «Ponte con Google Docs» e «Forma delle matrici»): titolo generale in stile
Titolo; Abstract fra il titolo e l'elenco; titoli delle sezioni come elenco numerato a livelli 0-3 (numero di partenza da
`project.inizi`); il testo di ogni sezione nella sua nota a piè di pagina. Stili scritti nel .docx (niente updateTextStyle
dopo: in Docs `weightedFontFamily` azzera il grassetto): Cambria; voci a interlinea 1 (RAV, 22/12: «nell'elenco metti un'interlinea ragionevole tipo 1»; prima 130 %), 8 pt dopo, livelli 0-1 in
grassetto a 12 pt, livelli 2-3 a 11 pt; note a 10 pt, interlinea 115 %, 12 pt dopo. «Senza pagine» lo mette il ponte
dopo l'importazione (documentFormat). Ricava lo stesso metodo di conversioni/dopo-destra-e-sinistra.py.
Solo libreria standard: gira anche in Pyodide."""
import io, zipfile
import docx, gdocs

W = docx.W
F = 'Cambria'


def _runs(testo, rpr=''):
    """Righe di testo con i segni di Texteract (_corsivo_, **grassetto**, ==giallo==) → run di Word."""
    x = docx.Doc().runs(docx.cells_of(testo))
    if rpr:
        x = x.replace('<w:r><w:rPr>', '<w:r><w:rPr>' + rpr).replace('<w:r><w:t ', '<w:r><w:rPr>%s</w:rPr><w:t ' % rpr)
    return x


def _piano(testo, rpr=''):
    """Titoli: testo semplice, come li legge il ponte (i segni restano caratteri)."""
    from xml.sax.saxutils import escape
    return '<w:r>%s<w:t xml:space="preserve">%s</w:t></w:r>' % ('<w:rPr>%s</w:rPr>' % rpr if rpr else '', escape(testo))


def _nota(testo):
    righe = [r for r in testo.split('\n') if r.strip()]
    out = []
    for k, r in enumerate(righe):
        pre = ('<w:r><w:rPr><w:rStyle w:val="FootnoteReference"/></w:rPr><w:footnoteRef/></w:r>'
               '<w:r><w:t xml:space="preserve"> </w:t></w:r>') if k == 0 else ''
        out.append('<w:p><w:pPr><w:pStyle w:val="FootnoteText"/></w:pPr>%s%s</w:p>' % (pre, _runs(r)))
    return ''.join(out)


def _stili():
    rf = '<w:rFonts w:ascii="%s" w:hAnsi="%s" w:cs="%s"/>' % (F, F, F)
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:styles %s>'
            '<w:docDefaults><w:rPrDefault><w:rPr>%s<w:sz w:val="22"/></w:rPr></w:rPrDefault></w:docDefaults>'
            '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/>'
            '<w:pPr><w:spacing w:after="160" w:line="240" w:lineRule="auto"/></w:pPr></w:style>'
            '<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/>'
            '<w:pPr><w:spacing w:after="240"/></w:pPr><w:rPr><w:sz w:val="52"/></w:rPr></w:style>'
            '<w:style w:type="paragraph" w:styleId="FootnoteText"><w:name w:val="footnote text"/><w:basedOn w:val="Normal"/>'
            '<w:pPr><w:spacing w:after="240" w:line="276" w:lineRule="auto"/><w:ind w:firstLine="0"/></w:pPr><w:rPr><w:sz w:val="20"/></w:rPr></w:style>'
            '<w:style w:type="character" w:styleId="FootnoteReference"><w:name w:val="footnote reference"/><w:rPr><w:vertAlign w:val="superscript"/></w:rPr></w:style>'
            '</w:styles>') % (W, rf)


def scrivi(project, titolo):
    """Restituisce i byte del .docx."""
    voci = gdocs.voci_da_progetto(project)
    inizi = (list(project.get('inizi') or []) + [1, 1, 1, 1])[:4]
    note, body = [], []
    t = ' '.join(str(project.get('titolo') or titolo or '').split())
    if t:
        body.append('<w:p><w:pPr><w:pStyle w:val="Title"/></w:pPr>%s</w:p>' % _piano(t))
    for r in str(project.get('abstract') or '').split('\n'):
        if r.strip():
            body.append('<w:p>%s</w:p>' % _runs(r))
    for v in voci:
        lv = v['level']
        rpr = ('<w:b/><w:sz w:val="24"/>' if lv <= 1 else '<w:sz w:val="22"/>')
        ref = ''
        if v['text'].strip():
            note.append(_nota(v['text']))
            ref = '<w:r><w:rPr><w:rStyle w:val="FootnoteReference"/></w:rPr><w:footnoteReference w:id="%d"/></w:r>' % len(note)
        body.append('<w:p><w:pPr><w:numPr><w:ilvl w:val="%d"/><w:numId w:val="1"/></w:numPr><w:ind w:left="%d" w:hanging="360"/>'
                    '<w:rPr>%s</w:rPr></w:pPr>%s%s</w:p>' % (lv, 360 * (lv + 1), rpr, _piano(v['title'], rpr), ref))
    lvls = ''.join('<w:lvl w:ilvl="%d"><w:start w:val="%d"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%s"/><w:lvlJc w:val="left"/>'
                   '<w:pPr><w:ind w:left="%d" w:hanging="360"/></w:pPr></w:lvl>'
                   % (i, int(inizi[i]), '.'.join('%%%d' % (k + 1) for k in range(i + 1)) + '.', 360 * (i + 1)) for i in range(4))
    num = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:numbering %s><w:abstractNum w:abstractNumId="0">'
           '<w:multiLevelType w:val="multilevel"/>%s</w:abstractNum><w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num></w:numbering>' % (W, lvls))
    sep = ('<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
           '<w:footnote w:type="continuationSeparator" w:id="0"><w:p><w:r><w:continuationSeparator/></w:r></w:p></w:footnote>')
    files = {
        '[Content_Types].xml': '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
            '<Override PartName="/word/settings.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.settings+xml"/>'
            '<Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/>'
            '<Override PartName="/word/footnotes.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"/></Types>',
        '_rels/.rels': '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
        'word/_rels/document.xml.rels': '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/settings" Target="settings.xml"/>'
            '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes" Target="footnotes.xml"/>'
            '<Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering" Target="numbering.xml"/></Relationships>',
        'word/settings.xml': '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:settings %s><w:footnotePr><w:footnote w:id="-1"/><w:footnote w:id="0"/></w:footnotePr></w:settings>' % W,
        'word/styles.xml': _stili(),
        'word/numbering.xml': num,
        'word/footnotes.xml': '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:footnotes %s>%s%s</w:footnotes>'
            % (W, sep, ''.join('<w:footnote w:id="%d">%s</w:footnote>' % (i + 1, p) for i, p in enumerate(note))),
        'word/document.xml': '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document %s><w:body>%s'
            '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1417" w:right="1134" w:bottom="1134" w:left="1134" w:header="708" w:footer="708" w:gutter="0"/></w:sectPr>'
            '</w:body></w:document>' % (W, ''.join(body)),
    }
    b = io.BytesIO()
    with zipfile.ZipFile(b, 'w', zipfile.ZIP_DEFLATED) as z:
        for k, v in files.items():
            z.writestr(k, v)
    return b.getvalue()
