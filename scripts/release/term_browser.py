"""One signed UI walk. No term names, raw IDs, or private CSV payloads in the JSON receipt."""
from collections import Counter
import csv
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
import io
from urllib.parse import parse_qs, urlsplit


def need(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def _terms(walk, response, *, daily=False, export=False):
    path=walk.path(response.url)
    query=parse_qs(urlsplit(response.url).query)
    return (path and path.startswith("/api/v2/ads/groups/") and path.endswith("/terms")
            and (query.get("mode")==["daily"])==daily and ("export" in query)==export)


def _metrics(entries):
    for row in entries:
        measures=[row[k] for k in ("impressions","clicks","spend","orders","sales","acos")]
        if row["status"]=="zero_activity":
            need(all(v is not None and Decimal(str(v))==0 for v in measures[:5]) and measures[5] is None,
                 "zero activity amounts")
            need(row["status_label"]==("今日盘中暂无" if row["intraday"] else "当日无触发"),"zero label")
        if row["status"] in ("missing_report","before_first_seen"):
            need(all(v is None for v in measures),"unproven daily amount")
        if row["status"]=="before_first_seen":
            need(row["day"]<row["first_seen_day"],"incorrect first date")


def _csv(payload,items,metadata):
    reader=csv.DictReader(io.StringIO(payload.decode("utf-8-sig"),newline=""))
    rows=list(reader)
    metadata.update(rows=len(rows),columns=len(reader.fieldnames or []),expected_rows=len(items),
                    bytes=len(payload),sha256=sha256(payload).hexdigest())
    need(len(rows)==len(items),"term CSV length")
    checked=0
    for row,item in zip(rows,items,strict=True):
        need(row["美西业务日"]==item["day"] and row["状态分类"]==item["status_label"]
             and row["first_seen_day"]==item["first_seen_day"] and
             row["盘中"]==("是" if item["intraday"] else "否"),"term CSV classification")
        checked+=4
        for title,key in (("曝光","impressions"),("点击","clicks"),("花费（美元）","spend"),
                          ("广告订单","orders"),("广告销售额（美元）","sales"),("ACOS（%）","acos"),
                          ("点击率（%）","ctr"),("广告转化率（%）","cvr"),("单次点击花费","cpc"),("ROAS","roas")):
            expected=item[key]
            need((row[title]=="" if expected is None else Decimal(row[title])==Decimal(str(expected))),
                 "term CSV amount")
            checked+=1
    return dict(rows=len(rows),checked=checked,unequal_cells=0)


def check(walk):
    page=walk.page
    page.set_default_timeout(35000)
    walk.step="terms_calendar"
    preset=page.locator(".app-header .presets").get_by_role("button",name="近30天",exact=True)
    preset.click()
    page.locator(".app-header .presets button[aria-pressed=true]").filter(has_text="近30天").wait_for()
    with page.expect_response(lambda r:_terms(walk,r)) as listing:
        page.locator('a[href="#terms"]').first.click()
    walk.inspect(listing.value,"terms")
    listed=listing.value.json()
    choices=listed["items"]
    need(listed["release_id"]==walk.report["release_id"] and choices,"term selection")
    # Select a visible, short history from the real spend-ordered group. Never enter hidden identifiers.
    index=next((i for i,row in enumerate(choices) if not row.get("masked_product")
               and Decimal(str(row.get("spend") or 0))==Decimal("4.18")),min(4,len(choices)-1))
    grid=page.locator('table[aria-label="客户搜索词"]')
    with page.expect_response(lambda r:_terms(walk,r,daily=True)) as detail:
        grid.locator("button.expand").nth(index).click()
    walk.inspect(detail.value,"term_days")
    data=detail.value.json()
    items=data["items"]
    counts=data["calendar"]["counts"]
    first=data["first_seen_day"]
    need(data["release_id"]==listed["release_id"] and len(items)==data["total"]==30 and
         all(x["first_seen_day"]==first and x["day"]==str(walk.today-timedelta(days=i)) and
             x["intraday"]==(i==0) for i,x in enumerate(items)) and
         Counter(x["status"] for x in items)==Counter(counts) and counts["active"]>0,"daily range")
    _metrics(items)
    panel=page.locator('.history[data-term-mode="daily"][aria-busy="false"]')
    panel.locator("[data-day-filters]").wait_for()
    panel.scroll_into_view_if_needed()
    page.wait_for_timeout(350)
    text=panel.inner_text()
    need(first in text and "当天没有可核对的搜索词数据" not in text and
         bool(panel.locator('[data-day-filter="missing_report"]').count())==bool(counts["missing_report"]),
         "term summary")
    details=dict(first_seen_day=first,counts=counts,intraday=items[0]["status_label"],filters=[],days=len(items))
    walk.report["term_calendar"]=details
    for key in ("active","zero_activity","before_first_seen","missing_report"):
        if not counts[key]:
            continue
        control=panel.locator('[data-day-filter="'+key+'"]')
        control.click()
        page.wait_for_timeout(100)
        need(control.get_attribute("aria-pressed")=="true","term status filter")
        if key=="before_first_seen":
            folded=panel.locator("[data-before-toggle]")
            details["folds"]=folded.count()
            for i in range(folded.count()):
                button=folded.nth(i)
                need(button.get_attribute("aria-expanded")=="false","initial fold")
                button.click()
        rows=panel.locator('tr[data-day-status="'+key+'"]')
        need(rows.count()==counts[key] and panel.locator("tr[data-day-status]").count()==rows.count(),
             "filtered term days")
        if key!="active":
            expected=["0","0","$0.00","0","$0.00","—"] if key=="zero_activity" else ["—"]*6
            need(all(t==expected for t in rows.evaluate_all(
                "rs=>rs.map(r=>Array.from(r.querySelectorAll('td.num'),x=>x.textContent.trim()))")),
                "daily numeric presentation")
        if key=="before_first_seen":
            if folded.count():
                panel.scroll_into_view_if_needed()
                page.wait_for_timeout(280)
                name=walk.name+"-term-expanded.png"
                panel.screenshot(path=str(walk.out/name),animations="disabled",caret="hide")
                walk.report["screens"].append(name)
            for i in range(folded.count()):
                folded.nth(i).click()
        details["filters"].append(key)
        control.click()
        page.wait_for_timeout(100)
    need(panel.locator('[data-day-filter="all"]').get_attribute('aria-pressed')=='true',"all term days")
    panel.locator("[data-day-filters]").wait_for()
    panel.scroll_into_view_if_needed()
    page.wait_for_timeout(380)
    need(details.get("folds",0)>0 and counts["zero_activity"]>0,"missing display cases")
    walk.step="term_capture"
    filename=walk.name+"-term-daily.png"
    need(not (walk.out/filename).exists(),"duplicate daily capture")
    panel.screenshot(path=str(walk.out/filename),animations="disabled",caret="hide")
    walk.report["screens"].append(filename)
    # Chromium's inspector can expose an empty body for fetch(...).blob().
    # Validate the actual saved document and retain only an anonymous receipt.
    walk.step="terms_export"
    details["download"]={}
    meta=details["download"]
    with page.expect_download(timeout=45000) as download:
        with page.expect_response(lambda r:_terms(walk,r,daily=True,export=True)) as export:
            panel.locator("[data-export-daily]").click()
        reply=export.value
        walk.inspect(reply,"term_csv")
        meta.update(content_type=reply.headers.get("content-type"),content_length=reply.headers.get("content-length"))
        params=parse_qs(urlsplit(reply.url).query)
        origin=parse_qs(urlsplit(detail.value.url).query)
        meta["pinned"]=(urlsplit(detail.value.url).path==urlsplit(reply.url).path and
                        all(params.get(k) and params[k]==origin.get(k) for k in ("release_id","campaign_id","term","window"))
                        and params.get("query_id")==[data["query_id"]] and
                        params.get("start_date")==[items[-1]["day"]] and params.get("end_date")==[items[0]["day"]]
                        and params.get("day_status",["all"])==["all"])
        need(meta["pinned"] and "text/csv" in (meta["content_type"] or ""),"wrong CSV scope")
    file=download.value
    need(file.failure() is None and file.suggested_filename.endswith(".csv"),"term download failed")
    payload=file.path().read_bytes()
    try:
        network=reply.body()
        meta.update(inspector_bytes=len(network),inspector_matches=network==payload)
    except Exception as exc:
        meta["inspector_error"]=type(exc).__name__
    details["csv"]=_csv(payload,items,meta)
    page.set_default_timeout(90000)
