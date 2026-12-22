"""Read-only merchant file contract. Synthetic OOXML, no customer rows or real DB."""
from decimal import Decimal, localcontext
import hashlib
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

import v6_merchant_file as m
from v6_metrics import InvalidEvidence


STORE="GOTONOVO-US"
PERF="sample.xlsx"
LOG="gotonovo-US-US-操作日志-1101-1130-汇总-1.xlsx"
DOC="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG="http://schemas.openxmlformats.org/package/2006/relationships"
SML="http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def product(**overrides):
    r={k:"" for k in m._PERFORMANCE}
    r.update({"日期":"2026-11-30","ASIN":"B012345678","父ASIN":"P098765432","MSKU":"S-B,S-A",
              "店铺":"gotonovo-US","国家":"美国","ACOS":"18.0700%","TACOS":"0.0000%",
              "ACoAS":"90.00%","ROAS":Decimal("5.5340"),"销量":Decimal("0.0"),
              "广告花费":Decimal("0.127000000000000000000000000000000000000"),
              "广告销售额":Decimal("1.25"),"销售额":Decimal("0.00")})
    return {**r,**overrides}


def operation(**overrides):
    r=dict.fromkeys(m._OPERATION,"")
    r.update({"操作时间(US时间)":"2026-11-01 01:30:00","广告活动":"x","操作对象":"SP 广告活动",
              "对象详情":"x","功能来源":"分时策略","类型":"更新","操作前的数据":"每日预算 : 1.00",
              "操作后的数据":"每日预算 : 20.00","是否成功":"SUCCESS"})
    return {**r,**overrides}


def col(n):
    value=""
    while n:
        n,r=divmod(n-1,26)
        value=chr(65+r)+value
    return value


def row(number,values):
    cells=[]
    for j,value in enumerate(values,1):
        if value is None:
            continue
        key=col(j)+str(number)
        if isinstance(value,Decimal):
            cells.append(f'<c r="{key}" t="n"><v>{value}</v></c>')
        else:
            cells.append(f'<c r="{key}" t="inlineStr"><is><t>{escape(value)}</t></is></c>')
    return f'<row r="{number}">{"".join(cells)}</row>'


def workbook(*records,columns=None,numbers=None,modify=lambda files:None):
    names=columns if columns is not None else list(records[0])
    ns=numbers if numbers is not None else range(2,len(records)+2)
    data=row(1,names)+''.join(row(n,[r.get(k) for k in names]) for n,r in zip(ns,records))
    files={"[Content_Types].xml":'<Types/>',
           "_rels/.rels":f'<Relationships xmlns="{PKG}"><Relationship Id="p" Type="{DOC}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
           "xl/workbook.xml":f'<workbook xmlns="{SML}" xmlns:r="{DOC}"><sheets><sheet name="sheet1" r:id="s" sheetId="1"/></sheets></workbook>',
           "xl/_rels/workbook.xml.rels":f'<Relationships xmlns="{PKG}"><Relationship Id="s" Type="{DOC}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
           "xl/worksheets/sheet1.xml":f'<worksheet xmlns="{SML}"><sheetData>{data}</sheetData></worksheet>'}
    modify(files)
    buf=BytesIO()
    with ZipFile(buf,"w",compression=ZIP_DEFLATED) as z:
        for name,source in files.items():
            z.writestr(name,source)
    return buf.getvalue()


class ReadFileTests(unittest.TestCase):
    def test_source_sha_and_raw_blank_zero_percentage_and_precision(self):
        original=product(负责人=None,ACOS="0.123456789012345678901234567890123456%")
        payload=workbook(original,numbers=[5])
        with TemporaryDirectory() as folder,localcontext() as ctx:
            ctx.prec=6
            src=Path(folder)/PERF
            src.write_bytes(payload)
            result=m.read_file(src,STORE)
            self.assertEqual(src.read_bytes(),payload)
            self.assertEqual(result,m.read_bytes(payload,PERF,STORE))
        self.assertEqual(result["sha256"],hashlib.sha256(payload).hexdigest())
        self.assertEqual((result["sheet"],result["kind"],result["row_count"]),("sheet1","performance",1))
        self.assertEqual(len(result["columns"]),153)
        r=result["rows"][0]
        self.assertEqual(r["raw"],original)
        self.assertEqual(r["row_no"],5)
        self.assertEqual(r["skus"],["S-A","S-B"])
        self.assertEqual(tuple(r["values"]),m.FIELDS)
        self.assertEqual(len(m.FIELDS),22)
        self.assertEqual(r["values"]["acos"],Decimal("0.00123456789012345678901234567890123456"))
        self.assertEqual(r["values"]["tacos"],Decimal(0))
        self.assertEqual(r["values"]["roas"],Decimal("5.534"))
        self.assertEqual(r["values"]["spend"].as_tuple(),original["广告花费"].as_tuple())
        self.assertEqual(r["values"]["volume"],Decimal(0))
        self.assertIsNone(r["values"]["clicks"])
        self.assertEqual(r["raw"]["自动标签"],"")
        self.assertIsNone(r["raw"]["负责人"])

    def test_22_column_mapping_order_and_day_boundary(self):
        original=product(**{label:Decimal(i) for i,label in enumerate(m.COLUMNS.values(),1)})
        second=product(日期="2026-10-01",父ASIN="Q098765432")
        names=list(reversed(original))
        result=m.read_bytes(workbook(original,second,columns=names),PERF,"gotonovo-us")
        self.assertEqual(result["columns"],names)
        self.assertEqual((result["first_day"],result["last_day"]),("2026-10-01","2026-11-30"))
        self.assertEqual(result["rows"][0]["values"],{k:Decimal(i) for i,k in enumerate(m.FIELDS,1)})
        self.assertEqual(result["rows"][1]["parent_asin"],"Q098765432")

    def test_zero_sales_preserves_sentinel_ratios(self):
        x=product(ACOS="100.00%",TACOS="100.00%",ROAS=Decimal(0),广告销售额=Decimal(0))
        v=m.read_bytes(workbook(x),PERF,STORE)["rows"][0]["values"]
        self.assertEqual([v[k] for k in ("acos","tacos","roas")],[1,1,0])

    def test_non_single_store_or_malformed_identity_rejected(self):
        for record in (product(国家="加拿大"),product(店铺="bad-US"),product(ASIN="-"),
                       product(父ASIN="bad"),product(日期="2026-02-29"),product(MSKU="A,,C"),
                       product(MSKU="A,A"),product(广告订单量=Decimal("1.5")),product(ACOS="12.3"),
                       product(ROAS=Decimal("NaN")),product(销量=Decimal("0.01"))):
            with self.subTest(),self.assertRaises(InvalidEvidence):
                m.read_bytes(workbook(record),PERF,STORE)
        with self.assertRaises(InvalidEvidence):
            m.read_bytes(workbook(product()),PERF,"bad-US")

    def test_duplicate_grain_case_insensitive_and_duplicate_headers(self):
        with self.assertRaisesRegex(InvalidEvidence,"duplicate_merchant_child_day"):
            m.read_bytes(workbook(product(),product(ASIN="b012345678",MSKU="C")),PERF,STORE)
        for columns in (list(m._PERFORMANCE[:-1]),list(m._PERFORMANCE)+["销售额"],
                        list(m._PERFORMANCE[:-1])+["未知历史字段"]):
            with self.assertRaises(InvalidEvidence):
                m.read_bytes(workbook(product(),columns=columns),PERF,STORE)
        with self.assertRaisesRegex(InvalidEvidence,"merchant_row_order"):
            m.read_bytes(workbook(operation(),operation(),numbers=[3,3]),LOG,STORE)

    def test_operation_origin_and_unzoned_duplicate_seconds(self):
        first=operation()
        second=operation(广告活动="y",操作后的数据="每日预算 : 1")
        result=m.read_bytes(workbook(first,second,first),LOG,STORE)
        self.assertEqual(result["time_label"],"操作时间(US时间)")
        x,y,z=result["rows"]
        self.assertEqual(x["raw"],first)
        self.assertEqual((x["day"],x["at"]),("2026-11-01","2026-11-01 01:30:00"))
        self.assertTrue(x["success"] and x["scheduled"] and x["counted"])
        self.assertFalse(y["duplicate"])
        self.assertEqual(x["fields"][0]["state"],"change")
        self.assertEqual(y["fields"][0]["state"],"same")
        self.assertFalse(z["counted"])
        self.assertEqual(z["duplicateOf"],2)
        for filename in (PERF,LOG.replace("-US-US","-US-CA"),"other-"+LOG,LOG+".xls"):
            with self.assertRaises(InvalidEvidence):
                m.read_bytes(workbook(first),filename,STORE)
        with self.assertRaises(InvalidEvidence):
            m.read_bytes(workbook(operation(**{"操作时间(US时间)":"2026-11-30 25:00:00"})),LOG,STORE)

    def test_negative_text_before_matching_and_default_bid(self):
        add=operation(操作对象="SP 广告组否定关键词",类型="新增",广告组="g",对象详情=Decimal("7.0"),
                      操作前的数据="",操作后的数据="状态 : 启用,关键词 : 7,匹配方式 : 否定词组",功能来源="网页操作")
        archive={**add,"类型":"--","操作前的数据":"状态 : 启用","操作后的数据":"状态 : 归档"}
        bid=operation(操作对象="SP 关键词",功能来源="关键词抢位",操作前的数据="竞价 : 广告组默认竞价",
                      操作后的数据="竞价 : 1.27",是否成功="FAILED")
        a,b,c=m.read_bytes(workbook(add,archive,bid),LOG,STORE)["rows"]
        self.assertEqual((a["negative"]["text"],a["negative"]["match"]),("7","否定词组"))
        self.assertEqual(a["raw"]["对象详情"],Decimal("7.0"))
        self.assertEqual(b["negative"]["action"],"archive")
        self.assertIsNone(b["negative"]["match"])
        self.assertTrue(c["fields"][0]["fromDefault"])
        self.assertFalse(c["fields"][0]["numeric"])
        self.assertFalse(c["counted"])

    def test_hidden_sheet_dtd_external_link_formula_and_additional_part_rejected(self):
        book="xl/workbook.xml"
        sheet="xl/worksheets/sheet1.xml"
        for key,a,b in ((book,'<sheet name','<sheet state="hidden" name'),
                        (book,'<workbook ','<!DOCTYPE workbook><workbook '),
                        (sheet,'<row r="2"','<row hidden="1" r="2"'),
                        (sheet,'<sheetData>','<cols><col min="1" max="4" hidden="true"/></cols><sheetData>'),
                        (sheet,'<c r="A2"','<c r="A2" t="n"><f>3+2</f><v>5</v></c><c r="A2"'),
                        (sheet,'r="B2"','r="C2"'),
                        ("xl/_rels/workbook.xml.rels",'Id="s"','Id="s" TargetMode="External"')):
            def alter(files):
                self.assertIn(a,files[key])
                files[key]=files[key].replace(a,b)
            with self.subTest(key=key),self.assertRaises(InvalidEvidence):
                m.read_bytes(workbook(operation(),modify=alter),LOG,STORE)
        for name in ("../sheet.xml","xl/vbaProject.bin","xl/externalLinks/file.xml"):
            with self.assertRaises(InvalidEvidence):
                m.read_bytes(workbook(operation(),modify=lambda files:files.update({name:"a"})),LOG,STORE)

    def test_no_customer_values_in_errors(self):
        for payload in (b"not-a-real-secret-marker",workbook(product(销量="sensitive-marker"))):
            with self.assertRaises(InvalidEvidence) as error:
                m.read_bytes(payload,PERF,STORE)
            self.assertNotIn("marker",str(error.exception))
