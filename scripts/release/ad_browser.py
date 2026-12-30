"""Normal PC routes only. All synthetic browser storage is confined to the disposable context."""
from datetime import timedelta
from decimal import Decimal
from urllib.parse import urlsplit, parse_qs


def require(ok,message):
    if not ok:
        raise RuntimeError(message)


def check_filters(walk,name):
    page=walk.page
    require(page.locator('.app-header .presets').is_visible(),"date bar absent")
    require(not page.locator('[aria-label="订单归因"],.windows').count(),"old attribution controls")
    controls=page.locator('.filters button,.filters label,.filters [role="group"]').all_inner_texts()
    require(not any("SP / SD 归因" in t or "订单归因" in t for t in controls),"attribution filter")
    page.evaluate("window.scrollTo(0,0)")
    page.wait_for_timeout(400)
    walk.capture(name)


def check_request(walk,reply,label,expected):
    walk.inspect(reply,label)
    params=parse_qs(urlsplit(reply.url).query)
    data=reply.json()
    require(data["release_id"]==walk.report["release_id"] and
            params.get("window")==[str(expected)],"unexpected attribution window")
    walk.report["ad_defaults"][label]=dict(window=expected,rows=len(data.get("items",[])))
    return data


def yesterday(walk,trend):
    walk.step="last_closed_day"
    page=walk.page
    day=str(walk.today-timedelta(days=1))
    with page.expect_response(lambda r:walk.path(r.url)==trend and
                              parse_qs(urlsplit(r.url).query).get("start_date")==[day]) as response:
        page.locator(".app-header .presets").get_by_role("button",name="昨日",exact=True).click()
    walk.inspect(response.value,"yesterday")
    data=response.value.json()
    require(data["release_id"]==walk.report["release_id"] and
            data["start_date"]==data["end_date"]==day and len(data["items"])==1,"wrong close date")
    page.locator('.ops-report:not(.is-refreshing) .cards .tile[data-field="spend"]').wait_for()
    page.evaluate("window.scrollTo(0,0)")
    page.wait_for_timeout(450)
    walk.report["closed_day"]=dict(day=day,spend=str(Decimal(str(data["summary"]["spend"]))))
    walk.capture("yesterday")


def campaigns(walk):
    walk.step="campaign_defaults"
    page=walk.page
    page.evaluate("""() => {
      localStorage.setItem('window','14')
      localStorage.setItem('ads.filters',JSON.stringify({window:30}))
      localStorage.setItem('terms.filters',JSON.stringify({window:1}))
    }""")
    walk.report["ad_defaults"]={}
    def match(response,ad_type):
        return (walk.path(response.url)=="/api/v2/ads/campaigns" and
                parse_qs(urlsplit(response.url).query).get("ad_type")==[ad_type])
    with page.expect_response(lambda r:match(r,"ALL")) as listing:
        walk.inspect(page.goto(walk.base+"/workbench-next?window=14#ads?window=30"),"ads_entry")
    check_request(walk,listing.value,"all_campaigns",7)
    page.get_by_role("heading",name="广告活动与分时",exact=True).wait_for()
    page.locator('.campaigns[aria-busy="false"] table[aria-label="广告活动和广告组"]').wait_for()
    check_filters(walk,"campaigns")
    picker=page.locator('select[aria-label="广告类型"]')
    choices=picker.locator("option").evaluate_all("items=>items.map(i=>i.value)")
    for code in ("SP","SD","SB","SBV"):
        if code not in choices:
            continue
        with page.expect_response(lambda r:match(r,code)) as listing:
            picker.select_option(code)
        expected=14 if code in ("SB","SBV") else 7
        rows=check_request(walk,listing.value,code,expected)["items"]
        require(all(row.get("ad_type")==code and row.get("attribution_days",expected)==expected
                    for row in rows),"ad channel scope")
        page.wait_for_timeout(150)


def terms(walk,is_term):
    walk.step="terms_defaults"
    page=walk.page
    with page.expect_response(lambda r:is_term(walk,r)) as prior:
        walk.inspect(page.goto(walk.base+"/workbench-next?window=30#terms?window=14"),"terms_entry")
    check_request(walk,prior.value,"legacy_term_link",7)
    page.get_by_role("heading",name="广告组搜索词与投放",exact=True).wait_for()
    page.locator('table[aria-label="客户搜索词"] button.expand').first.wait_for()
    first=str(walk.today-timedelta(days=29))
    with page.expect_response(lambda r:is_term(walk,r) and
            parse_qs(urlsplit(r.url).query).get("start_date")==[first]) as listing:
        page.locator(".app-header .presets").get_by_role("button",name="近30天",exact=True).click()
    data=check_request(walk,listing.value,"terms",7)
    page.locator('table[aria-label="客户搜索词"] button.expand:not([disabled])').first.wait_for()
    check_filters(walk,"terms")
    return data
