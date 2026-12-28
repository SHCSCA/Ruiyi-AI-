"""Read-only, typed import of the US product and operation workbooks.

No Excel runtime, file upload, network, formula evaluation or database I/O.
Source identity is the byte digest and the worksheet's original row position.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
import hashlib
from io import BytesIO
from pathlib import Path
import re
import unicodedata
import xml.etree.ElementTree as ET
from zipfile import ZipFile, ZIP_DEFLATED, ZIP_STORED

from v6_metrics import COUNT_FIELDS, InvalidEvidence


_OPERATION = ("操作时间(US时间)", "操作员", "广告组合", "广告活动", "广告组", "操作对象",
              "对象详情", "功能来源", "类型", "操作前的数据", "操作后的数据", "是否成功", "备注")
_LOG_KEYS = ("at", "operator", "portfolio", "campaign", "group", "object", "detail", "source",
             "type", "before", "after", "outcome", "remark")
_PERFORMANCE = tuple("""日期 ASIN 店铺 国家 父ASIN MSKU 低价商店标识 售价(总价) 标题 自动标签 负责人
创建时间 品名 SKU 款名 SPU 型号 一级分类 二级分类 三级分类 品牌 开发人 销量 销售额 订单量 销量环比
销售额环比 订单量环比 销量同比 销售额同比 订单量同比 净销售额 B2B_销量 B2B_销售额 B2B_订单量 促销销量
促销销售额 促销订单量 销售均价 平均销量 促销折扣 FBM买家运费 大类排名 小类排名 退款量 退款金额 退款率
评分 评论数 留评率 结算毛利润 订单毛利润 结算毛利率 订单毛利率 ROI 退货量 退货率 FBM可售 FBA-可售
FBA-待调仓 FBA-预留 FBA-调仓中 FBA-待发货 FBA-入库中 FBA标发在途 FBA实际在途 FBA-计划入库 FBA-不可售
FBA库存 可用库存 FBA可售天数预估 FBM可售天数预估 AWD在库 AWD可用量 AWD待发货量 AWD标发在途
海外仓可用 本地可用 采购量 月库销比 断货时间 Sessions-Browser Sessions-Browser-Percentage
Sessions-Mobile Sessions-Mobile-Percentage Sessions-Total Sessions-Percentage Unit-Sessions-Percentage
PV-Browser PV-Browser-Percentage PV-Mobile PV-Mobile-Percentage PV-Total PV-Percentage CVR 销量CVR
Buybox赢得率 Sessions-Browser(B2B) Sessions-Browser-Percentage(B2B) Sessions-Mobile(B2B)
Sessions-Mobile-Percentage(B2B) Sessions-Total(B2B) Sessions-Percentage(B2B) Unit-Sessions-Percentage(B2B)
PV-Browser(B2B) PV-Browser-Percentage(B2B) PV-Mobile(B2B) PV-Mobile-Percentage(B2B) PV-Total(B2B)
PV-Percentage(B2B) CVR(B2B) 销量CVR(B2B) Buybox赢得率(B2B) 展示 点击 广告花费 SP广告费 SB广告费
SBV广告费 SD广告费 广告销售额 SP广告销售额 SB广告销售额 SBV广告销售额 SD广告销售额 广告销量
SP广告销量 SB广告销量 SBV广告销量 SD广告销量 广告订单量 SP广告订单量 SB广告订单量 SBV广告订单量
SD广告订单量 广告订单占比 直接成交销售额 直接成交订单量 CTR 广告CVR CPC CPM ROAS ACOS TACOS ACoAS
ASoAS CPO CPU 自然点击量 自然订单量 自然订单量占比 自然CVR""".split())
_PERFORMANCE = tuple(k.replace("B2B_", "B2B ") for k in _PERFORMANCE)
COLUMNS = {
    "amount":"销售额", "volume":"销量", "order_items":"订单量", "impressions":"展示",
    "clicks":"点击", "spend":"广告花费", "ads_sp_cost":"SP广告费",
    "shared_ads_sb_cost":"SB广告费", "shared_ads_sbv_cost":"SBV广告费", "ads_sd_cost":"SD广告费",
    "ad_sales_amount":"广告销售额", "ads_sp_sales":"SP广告销售额", "shared_ads_sb_sales":"SB广告销售额",
    "shared_ads_sbv_sales":"SBV广告销售额", "ads_sd_sales":"SD广告销售额",
    "ads_sales_volume_quantity":"广告销量", "ad_order_quantity":"广告订单量",
    "ad_direct_sales_amount":"直接成交销售额", "nature_order_items":"自然订单量",
    "acos":"ACOS", "tacos":"TACOS", "roas":"ROAS",
}
FIELDS = tuple(COLUMNS)
_MAX_BYTES = 24 * 1024**2
_MAX_CELLS = 1_200_000
_NUMERIC = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,2})?")
_FILE_PART = re.compile(r"(?:\[Content_Types\]\.xml|_rels/\.rels|docProps/(?:app|core|custom)\.xml|"
                        r"xl/(?:_rels/workbook\.xml\.rels|workbook\.xml|sharedStrings\.xml|styles\.xml|"
                        r"theme/theme[0-9]+\.xml|worksheets/sheet[0-9]+\.xml))")
_SML = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_ASIN = re.compile("[A-Z0-9]{10}")


def _check(ok, code="invalid_merchant_workbook"):
    if not ok:
        raise InvalidEvidence(code)


def _number(s):
    _check(isinstance(s,str) and len(s)<=120 and _NUMERIC.fullmatch(s), "invalid_merchant_number")
    value=Decimal(s)
    _check(value.is_finite() and abs(value.adjusted())<=100 and value.as_tuple().exponent>=-100,
           "invalid_merchant_number")
    return value


def _xml(archive,name):
    blob=archive.read(name)
    _check(b"\x00" not in blob and not re.search(br"<!\s*(?:DOCTYPE|ENTITY)",blob,re.I),
           "unsafe_merchant_xml")
    root=ET.fromstring(blob.decode("utf-8-sig"))
    _check(not any(node.tag.split("}")[-1] in {
        "f","formula","formula1","formula2","definedName","externalReferences","externalReference",
        "hyperlink","oleObject","control","drawing","legacyDrawing","mergeCell","tableParts"
    } for node in root.iter()),"active_or_merged_merchant_workbook")
    return root


def _parts(archive):
    names=set()
    total=0
    _check(len(archive.infolist())<=64)
    for item in archive.infolist():
        name=item.filename
        _check(name==item.orig_filename and name not in names and _FILE_PART.fullmatch(name),
               "unexpected_merchant_part")
        _check(not item.flag_bits & 1 and item.compress_type in (ZIP_STORED,ZIP_DEFLATED)
               and item.file_size<=40*1024**2 and item.file_size<=500*max(1,item.compress_size),
               "unsupported_merchant_compression")
        total+=item.file_size
        names.add(name)
    _check(total<=64*1024**2 and {"[Content_Types].xml","_rels/.rels",
           "xl/workbook.xml","xl/_rels/workbook.xml.rels"}<=names)
    rels={}
    for name in names:
        if name.startswith("xl/worksheets/"):
            continue
        root=_xml(archive,name)
        if name.endswith(".rels"):
            targets={}
            for link in root:
                target=link.get("Target","")
                key=link.get("Id")
                _check(link.tag.endswith("}Relationship") and key and key not in targets and
                       link.get("TargetMode","Internal").lower()=="internal" and
                       not re.search(r"[:\\%?#]|\.\.|//",target),"external_merchant_link")
                prefix="xl/" if name.startswith("xl/") and not target.startswith("/") else ""
                part=prefix+target.lstrip("/")
                _check(part in names,"invalid_merchant_link")
                targets[key]=(link.get("Type","").split("/")[-1],part)
            rels[name]=targets
    _check(list(rels["_rels/.rels"].values()).count(("officeDocument","xl/workbook.xml"))==1)
    wb=_xml(archive,"xl/workbook.xml")
    sheet=wb.findall(_SML+"sheets/"+_SML+"sheet")
    _check(len(sheet)==1 and sheet[0].get("state","visible")=="visible","merchant_sheet_count")
    kind,path=rels["xl/_rels/workbook.xml.rels"].get(sheet[0].get(_REL+"id"),(None,None))
    _check(kind=="worksheet" and [v for v in names if v.startswith("xl/worksheets/")]==[path])
    title=sheet[0].get("name")
    _check(title and len(title)<=31)
    shared=[]
    if "xl/sharedStrings.xml" in names:
        shared=[_text(t) for t in _xml(archive,"xl/sharedStrings.xml").findall(_SML+"si")]
    return title,path,shared


def _text(entry):
    value="".join(elem.text or "" for elem in entry.iter(_SML+"t")
                  if elem in entry or any(elem in r for r in entry.findall(_SML+"r")))
    _check(len(value)<=65536 and not re.search(r"_x0000_",value,re.I),"unsupported_merchant_text")
    return value


def _cell(c,shared):
    typ=c.get("t","n")
    if typ=="inlineStr":
        entry=c.find(_SML+"is")
        _check(entry is not None and c.find(_SML+"v") is None)
        return _text(entry)
    _check(typ in {"n","s","b","d"},"unsupported_merchant_cell")
    raw=c.findtext(_SML+"v")
    if raw is None or raw=="":
        return None
    if typ=="s":
        _check(raw.isascii() and raw.isdigit() and len(raw)<=8 and int(raw)<len(shared))
        return shared[int(raw)]
    if typ=="b":
        _check(raw in ("1","0"))
        return raw=="1"
    if typ=="d":
        return raw
    return _number(raw)


def _grid(root,shared):
    _check(root.tag==_SML+"worksheet" and len(root.findall(_SML+"sheetData"))==1)
    _check(all(col.get("hidden","false") in ("0","false") for col in root.iter(_SML+"col")),
           "hidden_merchant_column")
    previous=0
    cells=0
    for row in root.find(_SML+"sheetData"):
        _check(row.tag==_SML+"row" and row.get("hidden","false") in ("0","false"),"hidden_merchant_row")
        n=int(row.get("r","0"))
        _check(previous<n<=50000,"merchant_row_order")
        previous=n
        line=[]
        for c in row:
            m=re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]{0,4})",c.get("r",""))
            _check(c.tag==_SML+"c" and m and int(m[2])==n,"merchant_cell_order")
            col=0
            for ch in m[1]:
                col=col*26+ord(ch)-64
            _check(len(line)<col<=512,"merchant_cell_order")
            line.extend([None]*(col-len(line)-1))
            line.append(_cell(c,shared))
        cells+=len(line)
        _check(cells<=_MAX_CELLS)
        if any(v not in (None,"") for v in line):
            yield n,line


def _normalize(v):
    _check(isinstance(v,str),"invalid_merchant_store")
    return unicodedata.normalize("NFKC",v).strip().upper()


def _metric(name,v):
    if v in ("",None):
        return None
    if isinstance(v,Decimal):
        result=v
    elif isinstance(v,str):
        text=v.strip()
        if name in ("acos","tacos"):
            _check(text.endswith("%"),"ambiguous_merchant_percentage")
            num=_number(text[:-1].strip())
            sign,digits,exp=num.as_tuple()
            result=Decimal((sign,digits,exp-2))
        else:
            result=_number(text)
    else:
        raise InvalidEvidence("invalid_merchant_number")
    _check(name not in COUNT_FIELDS or result==result.to_integral_value(),"fractional_merchant_count")
    return result


def _performance(raw,store_id):
    _check(_normalize(raw["店铺"])==store_id and _normalize(raw["国家"]) in {"US","美国","美国站"},
           "merchant_store_mismatch")
    day=raw["日期"]
    _check(isinstance(day,str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",day)
           and date.fromisoformat(day).isoformat()==day,"invalid_merchant_day")
    child=_normalize(raw["ASIN"])
    parent=None if raw["父ASIN"] in (None,"","-","—") else _normalize(raw["父ASIN"])
    _check(_ASIN.fullmatch(child) and (not parent or _ASIN.fullmatch(parent)),"invalid_merchant_asin")
    sku=raw["MSKU"]
    _check(isinstance(sku,str),"invalid_merchant_sku")
    skus=[s.strip() for s in sku.split(",")]
    _check(all(skus) and len(skus)==len(set(skus)),"invalid_merchant_sku")
    values={k:_metric(k,raw[col]) for k,col in COLUMNS.items()}
    return dict(day=day,child_asin=child,parent_asin=parent,skus=sorted(skus),values=values)


_KINDS = {"每日预算":"budget","预算":"budget","竞价":"bid","默认竞价":"bid",
          "搜索结果顶部（首页）":"placement","搜索结果的其余位置":"placement","商品页面":"placement",
          "状态":"status","竞价策略":"strategy"}
_WORDS = ("关键词","否定关键词","否定词")
_LABELS = { _normalize(k):k for k in (*_KINDS,*_WORDS,"名称","广告组合","MSKU","匹配方式","匹配类型",
                                       "开始日期","结束日期","在亚马逊站外投放广告","亚马逊企业购") }


def _missing(value):
    return value is None or value.strip().lower() in {"","null","-","--","—","–"}


def _fields(raw):
    out=defaultdict(list)
    if _missing(raw):
        return out
    key=None
    parts=[]
    def finish():
        if key is not None:
            full="".join(parts)
            out[key].append(full.removeprefix(" ") if key in _WORDS else full.strip())
    sep=""
    for chunk in re.split("([,，\n])",raw):
        if not chunk:
            continue
        if chunk in (",","，","\n"):
            sep+=chunk
            continue
        m=re.fullmatch(r"\s*([^:：]+)([:：])(.*)",chunk,re.S)
        standard=_LABELS.get(_normalize(m[1])) if m else None
        if m and m[1].strip() and (key is None or standard or m[1][-1].isspace() or m[2]=="："):
            finish()
            key=standard or m[1].strip()
            parts=[m[3]]
        elif key is not None:
            parts.extend([sep,chunk])
        sep=""
    finish()
    return out


def _amount(value,kind):
    if _missing(value) or kind not in ("budget","bid","placement"):
        return None
    s=_normalize(value)
    percent=s.endswith("%")
    if percent:
        if kind!="placement":
            return None
        s=s[:-1].strip()
    elif kind!="placement":
        s=re.sub(r"^(?:USD|US\$|\$)\s*","",s)
    if len(s)>160 or not re.fullmatch(r"\+?(?:(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?|\.[0-9]+)",s):
        return None
    return Decimal(s.replace(",","")),percent


def _pair(left,right,initial):
    fields=[]
    for key in dict.fromkeys([*left,*right]):
        lhs,rhs=left.get(key,[]),right.get(key,[])
        kind=_KINDS.get(key,"other")
        for j in range(max(len(lhs),len(rhs))):
            old=lhs[j] if j<len(lhs) else None
            new=rhs[j] if j<len(rhs) else None
            a,b=_amount(old,kind),_amount(new,kind)
            from_default=kind=="bid" and old=="广告组默认竞价" and b is not None
            to_default=kind=="bid" and new=="广告组默认竞价" and a is not None
            numeric=a is not None and b is not None and a[1]==b[1]
            if initial and new is not None:
                state="initial"
            elif old is None or new is None:
                state="before_only" if new is None else "after_only"
            elif key not in _WORDS and (_missing(old) or _missing(new)):
                state="unknown" if _missing(old) and _missing(new) else "after_only" if _missing(old) else "before_only"
            elif numeric:
                state="same" if a==b else "change"
            elif from_default or to_default:
                state="change"
            elif kind=="bid" and old==new=="广告组默认竞价":
                state="same"
            elif kind in ("budget","bid","placement"):
                state="unknown"
            else:
                state="same" if old==new else "change"
            fields.append(dict(key=key,occurrence=j+1,before=old,after=new,kind=kind,state=state,
                               fromDefault=from_default,toDefault=to_default,numeric=numeric))
    return fields


def _negative(op,left,right):
    name=op["object"]
    if not re.search("否定|否词",name):
        return None
    if op["type"]=="新增":
        action="add"
    elif op["type"]=="归档" or ("归档" in right.get("状态",[]) and "归档" not in left.get("状态",[])):
        action="archive"
    elif op["type"] in ("移除","删除") or "删除" in right.get("状态",[]):
        action="remove"
    else:
        action="other"
    def exact(keys):
        sides=[("after",right)] if action=="add" else [("before",left),("after",right)]
        for side,seq in sides:
            values={v for k in keys for v in seq.get(k,[]) if v}
            if values:
                return (next(iter(values)),side) if len(values)==1 else (None,"ambiguous")
        return None,None
    kind="keyword" if re.search("关键词|否词",name) else "target" if re.search("商品|投放|定向|ASIN",name,re.I) else "unknown"
    text,src=exact(_WORDS)
    if src is None and not _missing(op["detail"]) and kind=="keyword":
        text,src=op["detail"],"detail"
    match,match_src=exact(("匹配方式","匹配类型"))
    return dict(action=action,kind=kind,text=text,match=None if _missing(match) else match,
                textSource=src,matchSource=match_src)


def _operation(raw):
    op={k:("" if raw[h] is None else str(raw[h])) for k,h in zip(_LOG_KEYS,_OPERATION)}
    for k in ("source","type","outcome","object"):
        op[k]=op[k].strip()
    at=op["at"]
    _check(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}",at)
           and datetime.fromisoformat(at).isoformat(sep=" ")==at,"invalid_merchant_time")
    _check(op["object"] and op["source"] and op["outcome"],"incomplete_merchant_operation")
    obj=op["object"]
    channel=re.match(r"^(SP|SBV|SB|SD)(?=\s|广告|关键词|商品|自动|否定|$)",obj,re.I)
    level="portfolio" if "广告组合" in obj else "campaign" if "广告活动" in obj else \
          "group" if "广告组" in obj or op["group"] else "unknown"
    left,right=_fields(op["before"]),_fields(op["after"])
    outcome=op["outcome"].upper()
    op.update(day=at[:10],channel=channel[1].upper() if channel else None,level=level,
              success=True if outcome in ("SUCCESS","成功") else
              False if outcome in ("FAILED","FAIL","FAILURE","失败") else None,
              scheduled=op["source"]=="分时策略",fields=_pair(left,right,op["type"]=="新增"),
              negative=_negative(op,left,right))
    return op


def _read(content,filename,store_id):
    store=_normalize(store_id)
    _check(store=="GOTONOVO-US","merchant_store_mismatch")
    _check(isinstance(content,bytes) and 0<len(content)<=_MAX_BYTES and
           isinstance(filename,str) and filename.lower().endswith(".xlsx"),"invalid_merchant_file")
    with ZipFile(BytesIO(content)) as archive:
        sheet,path,shared=_parts(archive)
        data=_grid(_xml(archive,path),shared)
        number,columns=next(data,(None,[]))
        _check(number==1 and len(columns)==len(set(columns)) and
               all(isinstance(k,str) and k.strip() for k in columns),"invalid_merchant_header")
        performance=set(columns)==set(_PERFORMANCE)
        _check(performance or set(columns)==set(_OPERATION),"unknown_merchant_header")
        if not performance:
            # The operation export has no store or country field in a business row.
            label=re.split(r"[/\\]",filename)[-1]
            _check(_normalize(label).startswith(store+"-US-操作日志-"),"merchant_filename_mismatch")
        seen={}
        rows=[]
        for no,line in data:
            _check(len(line)<=len(columns),"unexpected_merchant_column")
            raw=dict(zip(columns,line+[None]*(len(columns)-len(line))))
            if performance:
                row=_performance(raw,store)
                key=row["day"],row["child_asin"]
                _check(key not in seen,"duplicate_merchant_child_day")
                seen[key]=no
            else:
                row=_operation(raw)
                key=tuple(line)
                row["duplicateOf"]=seen.get(key)
                row["duplicate"]=key in seen
                row["counted"]=row["success"] is True and key not in seen
                seen.setdefault(key,no)
            rows.append(dict(row_no=no,raw=raw,**row))
    _check(rows,"empty_merchant_file")
    days=[r["day"] for r in rows]
    return dict(kind="performance" if performance else "operations",columns=columns,rows=rows,
                sha256=hashlib.sha256(content).hexdigest(),first_day=min(days),last_day=max(days),
                sheet=sheet,store_id=store_id,time_label="日期" if performance else _OPERATION[0],
                row_count=len(rows))


def read_bytes(content,filename,store_id):
    """Decode one source, retaining the exact original numeric cells as Decimal."""
    try:
        return _read(content,filename,store_id)
    except InvalidEvidence:
        raise
    except Exception:
        # Never disclose an XML fragment, filesystem path or customer value.
        raise InvalidEvidence("invalid_merchant_workbook") from None


def read_file(path,store_id):
    """Read one local file; never edit or re-export the workbook."""
    try:
        source=Path(path)
        with source.open("rb") as stream:
            data=stream.read(_MAX_BYTES+1)
        return read_bytes(data,source.name,store_id)
    except (TypeError,ValueError,OSError) as exc:
        if isinstance(exc,InvalidEvidence):
            raise
        raise InvalidEvidence("merchant_file_unavailable") from None
