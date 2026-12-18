"""작은 .xlsx 쓰기 (표준 라이브러리만): 시트마다 머리글 고정 · 필터 · 숫자 서식 · 열 너비"""
import zipfile
from html import escape as _esc


def escape(s):
    return _esc(s, quote=False)


FMT = {None: 0, '#,##0': 2, '#,##0.0': 3, '0.000000': 4}   # 셀 서식 번호 (styles.xml 의 cellXfs 순서)
STYLES = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
          '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
          '<numFmts count="2"><numFmt numFmtId="164" formatCode="#,##0.0"/><numFmt numFmtId="165" formatCode="0.000000"/></numFmts>'
          '<fonts count="2"><font><sz val="10"/><name val="맑은 고딕"/></font><font><b/><sz val="10"/><color rgb="FFFFFFFF"/><name val="맑은 고딕"/></font></fonts>'
          '<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>'
          '<fill><patternFill patternType="solid"><fgColor rgb="FF1F7A45"/></patternFill></fill></fills>'
          '<borders count="1"><border/></borders><cellStyleXfs count="1"><xf/></cellStyleXfs>'
          '<cellXfs count="5"><xf/><xf fontId="1" fillId="2" applyFont="1" applyFill="1"/><xf numFmtId="3" applyNumberFormat="1"/>'
          '<xf numFmtId="164" applyNumberFormat="1"/><xf numFmtId="165" applyNumberFormat="1"/></cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')


def col(i):
    s = ''
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def sheet(head, rows, fmts):
    """head: 머리글들 · rows: 값 목록들 · fmts: 열마다 숫자 서식 (None = 글자 그대로)"""
    w = [max([len(str(h)) * 2] + [len(str(r[i])) * (2 if any(ord(c) > 127 for c in str(r[i])) else 1) for r in rows[:500]]) + 2 for i, h in enumerate(head)]
    x = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
         '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews><cols>']
    x += [f'<col min="{i + 1}" max="{i + 1}" width="{min(max(v, 6), 60)}" customWidth="1"/>' for i, v in enumerate(w)]
    x.append('</cols><sheetData>')
    for r, vals in enumerate([head] + rows):
        x.append(f'<row r="{r + 1}">')
        for c, v in enumerate(vals):
            ref = f'{col(c)}{r + 1}'
            if r == 0:
                x.append(f'<c r="{ref}" t="inlineStr" s="1"><is><t>{escape(str(v))}</t></is></c>')
            elif isinstance(v, (int, float)) and not isinstance(v, bool):
                x.append(f'<c r="{ref}" s="{FMT.get(fmts[c], 0)}"><v>{v}</v></c>')
            elif v not in (None, ''):
                x.append(f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{escape(str(v))}</t></is></c>')
        x.append('</row>')
    x.append(f'</sheetData><autoFilter ref="A1:{col(len(head) - 1)}{len(rows) + 1}"/></worksheet>')
    return ''.join(x)


def write(path, sheets):
    """sheets: [(이름, 머리글, 행들, 열 서식들), …]"""
    n = len(sheets)
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml', '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                   '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
                   + ''.join(f'<Override PartName="/xl/worksheets/sheet{i + 1}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' for i in range(n))
                   + '</Types>')
        z.writestr('_rels/.rels', '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr('xl/workbook.xml', '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                   'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
                   + ''.join(f'<sheet name="{escape(s[0])}" sheetId="{i + 1}" r:id="rId{i + 1}"/>' for i, s in enumerate(sheets)) + '</sheets>'
                   + ''.join(f'<definedNames><definedName name="_xlnm._FilterDatabase" localSheetId="{i}" hidden="1">\'{escape(s[0])}\'!$A$1:${col(len(s[1]) - 1)}${len(s[2]) + 1}</definedName></definedNames>' for i, s in enumerate(sheets[:1]))
                   + '</workbook>')
        z.writestr('xl/_rels/workbook.xml.rels', '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   + ''.join(f'<Relationship Id="rId{i + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i + 1}.xml"/>' for i in range(n))
                   + f'<Relationship Id="rId{n + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>')
        z.writestr('xl/styles.xml', STYLES)
        for i, (_, head, rows, fmts) in enumerate(sheets):
            z.writestr(f'xl/worksheets/sheet{i + 1}.xml', sheet(head, rows, fmts))


if __name__ == '__main__':   # 시험: python xlsx.py out.xlsx
    import sys
    write(sys.argv[1], [('식별 결과', ['번호', '주소', '공시지가', '위도'], [[1, '동덕로 130 <&>', 3870000, 35.866012], [2, '', None, 35.1]], [None, None, '#,##0', '0.000000']),
                        ('요약', ['용도지역', '필지 수'], [['일반상업', 2]], [None, None])])
