"""Local merchant exports. Synthetic OOXML / delimited text only; no network or real workbooks."""
import base64
import io
import json
from pathlib import Path
import shutil
import subprocess
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile


SOURCE = Path(__file__).resolve().parents[1] / "static" / "v6" / "source-file.js"
DATE = "2026-12-12"
SML = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
SHEET = '<worksheet ' + SML + '><sheetData>{}</sheetData></worksheet>'
DATA = """
<row r="1"><c r="A1" t="s"><v>0</v></c><c r="C1" t="inlineStr"><is><t>ACOS</t></is></c></row>
<row r="3">
    <c r="A3" t="s"><v>1</v></c>
    <c r="B3" s="1"><v>46368</v></c>
    <c r="C3" s="2"><v>0.1234567890123456789</v></c>
    <c r="D3" s="3"><v>3.4000E-3</v></c>
    <c r="E3" t="n"><v>9007199254740993</v></c>
    <c r="F3" s="4"><v>12.500</v></c>
    <c r="G3"/>
</row>
<row r="5"><c r="A5" t="inlineStr"><is><t>_x005F_x0041_</t></is></c>
    <c r="C5" s="2"><v>0</v></c><c r="D5" s="2"><v>-1.05E+1</v></c></row>"""


def entries(content=DATA, flag="0"):
    return {
        "xl/workbook.xml": f"""<workbook {SML} xmlns:r="{REL}">
            <workbookPr date1904="{flag}"/><sheets>
            <sheet name="隐藏" state="hidden" r:id="h"/>
            <sheet name="明细" r:id="a"/><sheet name="选择" r:id="b"/>
            </sheets></workbook>""",
        "xl/_rels/workbook.xml.rels": f"""<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
            <Relationship Id="h" Type="{REL}/worksheet" Target="worksheets/hidden.xml"/>
            <Relationship Id="a" Type="{REL}/worksheet" Target="/xl/worksheets/sheet1.xml"/>
            <Relationship Id="b" Type="{REL}/worksheet" Target="worksheets/sheet2.xml"/>
            <Relationship Id="styles" Type="{REL}/styles" Target="styles.xml"/>
            <Relationship Id="strings" Type="{REL}/sharedStrings" Target="sharedStrings.xml"/>
            </Relationships>""",
        "xl/worksheets/hidden.xml": SHEET.format("<row><c><f>2+2</f><v>4</v></c></row>"),
        "xl/worksheets/sheet1.xml": SHEET.format(content),
        "xl/worksheets/sheet2.xml": SHEET.format('<row><c t="d"><v>2026-12-12T09:12:30</v></c></row>'),
        "xl/sharedStrings.xml": f"""<sst {SML}><si><t>子 ASIN</t></si>
            <si><r><t>AB</t></r><rPh><t>not text</t></rPh><r><t>00001234</t></r></si></sst>""",
        "xl/styles.xml": f"""<styleSheet {SML}>
            <numFmts><numFmt numFmtId="164" formatCode="0.0000%"/>
            <numFmt numFmtId="165" formatCode='0.000"%"'/></numFmts>
            <cellXfs><xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="10"/>
            <xf numFmtId="164"/><xf numFmtId="165"/></cellXfs></styleSheet>""",
    }


def archive(parts, method=ZIP_DEFLATED):
    buf = io.BytesIO()
    with ZipFile(buf, "w", method) as z:
        for name, value in parts.items():
            z.writestr(name, value)
    return buf.getvalue()


def _node(e):
    return {"name": e.tag.split('}')[-1], "attrs": {k.split('}')[-1]: v for k, v in e.attrib.items()},
            "text": e.text or "", "children": [_node(c) for c in e]}


# Node has WHATWG File/Blob and DecompressionStream but no DOMParser. Adapt
# Python's stdlib XML parser to the minimal read-only XML node API. Unknown or
# untrusted input must be rejected before attempting to parse an XML document.
HARNESS = r"""
const assert=require('node:assert/strict');
const window={};
globalThis.fetch=()=>{throw Error('unexpected network access')};
function element(n){
  return {localName:n.name, textContent:n.text, children:n.children.map(element),
    attributes:Object.entries(n.attrs).map(([localName,value])=>({localName,value})),
    getAttribute:key=>n.attrs[key]??null};
}
class DOMParser {
  parseFromString(s,t){
    assert.equal(t,'application/xml');
    const tree=input.xml[s];
    if(!tree)throw Error('Unexpected XML input');
    return {documentElement:element(tree),getElementsByTagNameNS:()=>[]};
  }
}
"""


@unittest.skipUnless(shutil.which("node"), "requires Node.js with browser streams")
class SourceFile(unittest.TestCase):
    def run_case(self, payload, check, parts=None, name="fixture.xlsx", options=None):
        # Supply XML trees only for intentionally valid fixture documents.
        trees = {body: _node(ET.fromstring(body)) for body in (parts or {}).values()
                 if body.startswith("<") and "<!" not in body}
        data = {"raw": base64.b64encode(payload).decode(), "name": name,
                "options": options or {}, "xml": trees}
        script = (HARNESS + SOURCE.read_text("utf8") + "\nconst input=" +
                  json.dumps(data, ensure_ascii=True) + r""";
const file=new File([Buffer.from(input.raw,'base64')],input.name);
const read=()=>window.PilotSourceFile.read(file,input.options);
let completed=false;
process.on('beforeExit',()=>{if(!completed)throw Error('reader stalled')});
(async()=>{""" + check + r"""
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>{completed=true});
""")
        result = subprocess.run(["node", "-"], input=script, encoding="utf-8", capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_bom_quotes_blank_lines_and_large_identifiers(self):
        data = '\ufeff子 ASIN,销售额,名称,ACOS\r\n\r\n00123,0,"A""B,\r\n关键字",3.45%\r\n9007199254740993,,,'
        self.run_case(data.encode(), r"""
const d=await read();assert.deepEqual(d.rowNumbers,[1,3,5]);assert.equal(d.format,'csv');
assert.deepEqual(d.rows[1],['00123','0','A"B,\r\n关键字','3.45%']);
assert.deepEqual(d.rows[2],['9007199254740993','','','']);
""", name="报表.CSV")

    def test_gb18030_and_utf16(self):
        for encoding in ("utf-16", "gb18030"):
            self.run_case("日期\t销售额\n2026-12-12\t-12.50\n".encode(encoding), """
const d=await read();assert.equal(d.format,'tsv');assert.deepEqual(d.sheets,['数据']);
assert.deepEqual(d.rows,[['日期','销售额'],['2026-12-12','-12.50']]);
""", name="demo.tsv")

    def test_separator_directive(self):
        self.run_case(b'sep=;\na;b;c\n"x,y";1;\n', """
const d=await read();assert.deepEqual(d.rowNumbers,[2,3]);assert.deepEqual(d.rows[1],['x,y','1','']);
""", name="demo.csv")

    def test_delimited_malformed_and_formula_markers(self):
        for raw in [b'a,b\n"open', b'a,b\n"odd"x,y', b'a,b\n"quoted", =SUM(A1)',
                    b'a,b\nx\x00y,0',b'a,'*513,b'',b'\n\n']:
            self.run_case(raw, "await assert.rejects(read);", name="test.csv")

    def test_sheet_selection_sparse_rows_and_exact_percentages(self):
        parts = entries()
        case = r"""
const d=await read();
assert.equal(d.sheet,'明细');assert.equal(d.format,'xlsx');assert.deepEqual(d.sheets,['明细','选择']);
assert.deepEqual(d.rowNumbers,[1,3,5]);
assert.deepEqual(d.rows[0],['子 ASIN','','ACOS','','','','']);
assert.deepEqual(d.rows[1],['AB00001234','2026-12-12','12.34567890123456789%','0.34%','9007199254740993','12.500','']);
assert.deepEqual(d.rows[2].slice(0,4),['_x0041_','','0%','-1050%']);
"""
        for method in (ZIP_STORED,ZIP_DEFLATED):
            self.run_case(archive(parts,method),case,parts)
        self.run_case(archive(parts),"assert.deepEqual((await read()).rows,[['2026-12-12']]);",
                      parts,options={"sheet":"选择"})
        self.run_case(archive(parts),"await assert.rejects(read,/可见工作表/);",
                      parts,options={"sheet":"隐藏"})

    def test_excel_epochs_and_invalid_leap_day(self):
        for epoch, number, wanted in [('0','1','1900-01-01'),('0','61','1900-03-01'),('1','0','1904-01-01'),
                                      ('1','44906.5',DATE),('0','60',None)]:
            parts = entries('<row><c s="1"><v>'+number+'</v></c></row>',epoch)
            check = (f"assert.equal((await read()).rows[0][0],'{wanted}');" if wanted else
                     "await assert.rejects(read,/日期/);")
            self.run_case(archive(parts),check,parts)

    def test_reject_wrong_structure_formulas_errors_and_hidden_data(self):
        for row in ['<row><c><f>SUM(A2:A9)</f><v>7</v></c></row>',
                    '<row><c t="e"><v>#N/A</v></c></row>',
                    '<row hidden="1"><c><v>2</v></c></row>',
                    '<row><c r="A1"/><c r="A1"><v>2</v></c></row>',
                    '<row><c r="A9"><v>2</v></c></row>',
                    '<row><c t="s"><v>9</v></c></row>']:
            parts = entries(row)
            self.run_case(archive(parts),"await assert.rejects(read);",parts)

    def test_reject_dtd_macro_external_link_crc_and_unsupported_input(self):
        for name, text, error in [
            ('xl/worksheets/sheet1.xml','<!DOCTYPE x><x/>','外部声明'),
            ('xl/vbaProject.bin','test','宏'),
            ('xl/externalLinks/externalLink1.xml','<x/>','外部')]:
            parts = {**entries(),name:text}
            self.run_case(archive(parts),f"await assert.rejects(read,/{error}/);",parts)
        parts=entries()
        raw=archive(parts, ZIP_STORED).replace(b'46368',b'12345')
        self.run_case(raw,"await assert.rejects(read,/校验失败/);",parts)
        self.run_case(b'bad',"await assert.rejects(read,/不完整/);")
        self.run_case(b'bad',"await assert.rejects(read,/XLS/);",name="legacy.xls")
