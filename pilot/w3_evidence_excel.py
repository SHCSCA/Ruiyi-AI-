"""Compare one original Lingxing performance export to exact published child-days.

An upload stays in memory. Never write a merchant receipt, evaluate a formula,
return a raw cell, or query for an unapproved product.
"""
from datetime import date
from decimal import Decimal, localcontext

from fastapi import HTTPException

import v6_focus as focus
import v6_merchant_file as merchant
from v6_metrics import InvalidEvidence
from v6_release import require
from v6_store import PRODUCT_FIELDS

CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_BYTES = 24 * 1024**2
FIELDS = tuple(merchant.COLUMNS)
COLUMNS = ", ".join("d." + PRODUCT_FIELDS[name] for name in FIELDS)

# Drive the lateral lookup from the selected immutable manifest. A plain
# join by business date would read both sides of the same revision.
_LOOKUP = f"""
    SELECT x.day,x.asin,d.parent_asin,d.batch_id,d.page_no,d.row_no,{COLUMNS}
    FROM unnest(%(days)s::date[],%(asins)s::text[],%(batches)s::text[]) AS x(day,asin,bid)
    LEFT JOIN LATERAL (
       SELECT * FROM v6.focus_product_daily f
       WHERE f.store_id=%(store)s AND f.sid=%(sid)s AND f.scope_id=%(scope)s
         AND f.report_date=x.day AND f.batch_id=x.bid AND f.child_asin=x.asin
         AND f.currency_code='USD' AND f.source_scope='asin' AND f.captured_at<=%(cutoff)s
       OFFSET 0
    ) d ON true
"""


def parse(data):
    try:
        book = merchant.read_bytes(data, "performance.xlsx", "GOTONOVO-US")
    except InvalidEvidence as exc:
        if str(exc) == "merchant_store_mismatch":
            raise HTTPException(403, "文件含未授权店铺或站点。") from None
        if str(exc) == "duplicate_merchant_child_day":
            raise HTTPException(422, "同一日期和子体出现多行，请按 ASIN 和日重新导出。") from None
        raise HTTPException(422, "请使用领星美站产品表现原始 Excel，保留全部列和单个工作表，不含公式。") from None
    if book["kind"] != "performance":
        raise HTTPException(422, "仅支持产品表现按日、按子体的原始工作表。")
    return book


def selection(book, ctx):
    if book["store_id"].lower() != ctx["store_id"].lower():
        raise HTTPException(403, "文件不属于当前店铺。")
    keys = {}
    for row in book["rows"]:
        day = date.fromisoformat(row["day"])
        child = row["child_asin"]
        if child not in focus.CHILDREN or not focus.allowed(row["parent_asin"], child):
            raise HTTPException(403, "请仅导出已获准的试点子体，并核对父子关系。")
        if day not in ctx["batches"] or day > ctx["closed_through"]:
            raise HTTPException(409, "文件含本版本以外或尚未结束的美西业务日。")
        if (day, child) in keys:
            raise HTTPException(422, "文件含重复子体日，无法逐行核对。")
        keys[day, child] = row
    return keys


def _diff(keys, records, ctx, page, page_size):
    checked = set()
    counts = dict(matched=0, different=0, unavailable=0)
    counts_by_field = {k: dict(matched=0, different=0, unavailable=0) for k in FIELDS}
    details = []
    first = (page - 1) * page_size
    for day, child, parent, batch, source_page, source_row, *values in records:
        key = day, child
        require(key in keys and key not in checked and len(values) == len(FIELDS), "invalid_excel_source")
        checked.add(key)
        row = keys[key]
        if batch is None:
            require(parent is None and all(v is None for v in values), "invalid_missing_day")
        else:
            require(batch == ctx["batches"][day] and parent in focus.PARENTS and child in focus.members(parent)
                    and row["parent_asin"] in (None, parent), "invalid_excel_membership")
        for field, value in zip(FIELDS, values, strict=True):
            sheet = row["values"][field]
            if value is None or sheet is None:
                status = "unavailable"
            elif value != sheet:
                status = "different"
            else:
                status = "matched"
            counts[status] += 1
            counts_by_field[field][status] += 1
            if status == "matched":
                continue
            pos = counts["different"] + counts["unavailable"] - 1
            if first <= pos < first + page_size:
                with localcontext() as precision:
                    precision.prec = 160
                    delta = Decimal(sheet) - Decimal(value) if status == "different" else None
                details.append(dict(day=day, child=child, field=merchant.COLUMNS[field], status=status,
                                    workbook=sheet, published=value, delta=delta, line=row["row_no"],
                                    source_page=source_page, source_row=source_row))
    require(checked == keys.keys(), "incomplete_excel_selection")
    return dict(**counts, total=counts["different"] + counts["unavailable"], page=page,
                page_size=page_size, items=details, fields=[
                    dict(label=merchant.COLUMNS[k], **v) for k, v in counts_by_field.items()])


def compare(db, ctx, book, page, page_size):
    keys = selection(book, ctx)
    # Bound SQL arrays even if future pilots include many more children.
    def records():
        ordered = sorted(keys)
        for i in range(0, len(ordered), 400):
            part = ordered[i:i + 400]
            args = dict(days=[d for d, _ in part], asins=[c for _, c in part],
                        batches=[ctx["batches"][d] for d, _ in part],
                        store=ctx["store_id"], scope=ctx["scope_id"], sid=ctx["sid"],
                        cutoff=ctx["published"])
            yield from db.execute(_LOOKUP + " ORDER BY x.day,x.asin", args)

    result = _diff(keys, records(), ctx, page, page_size)
    return dict(**result, rows=len(keys), release_id=ctx["release_id"], sha256=book["sha256"],
                first_day=book["first_day"], last_day=book["last_day"], currency="USD",
                timezone="America/Los_Angeles", columns=len(FIELDS))
