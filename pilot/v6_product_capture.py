"""Read-only store product performance, with original response bytes and request scope."""
from datetime import date, datetime
import gzip
from pathlib import Path

from lingxing_openapi_probe import (API_ORIGIN, RATE_LIMIT, PRODUCT_PERFORMANCE_RATE_LIMIT,
                                     PRODUCT_PERFORMANCE_PATH)
from lx_collect import _atomic, _exclusive, _private
from lx_contract import strict_loads
from v6_metrics import PT, InvalidEvidence, PERFORMANCE, validate_product
from v6_store import Page, canonical, digest, manifest_groups


def _query(api,sid,start,end,page_size,max_pages,delay):
    if (type(sid) is not int or sid <= 0 or type(start) is not date or type(end) is not date or
            start>end or end>datetime.fromtimestamp(api.clock(), PT).date() or
            not 1<=page_size<=3000 or not 1<=max_pages<=1000 or delay<1):
        raise InvalidEvidence("invalid_product_scope")
    if PRODUCT_PERFORMANCE_PATH != PERFORMANCE:
        raise InvalidEvidence("endpoint_changed")
    query = dict(sid=str(sid), start_date=str(start), end_date=str(end), summary_field="asin",
                 stat_scope="ALL",currency_code="USD",is_recently_enum=False,
                 sort_field="volume",sort_type="desc")
    return query


def stream(api, token, sid, start, end, *, page_size=3000, max_pages=250, delay=2.0):
    """Yield validated original pages to a PG sink without touching business files."""
    query=_query(api,sid,start,end,page_size,max_pages,delay)
    total, seen = None, set()
    for no in range(1,max_pages+1):
        params = dict(query, offset=len(seen), length=page_size)
        response = None

        def send():
            nonlocal response
            api.sleep(delay)
            response = api.transport.post(API_ORIGIN + PERFORMANCE, json=params,
                params=api.signed_query(token, params),headers={"Authorization":"Bearer "+token},
                follow_redirects=False)
            return response

        api.request(send,success_code=0,declined="产品表现查询未通过",
                    rate_limit_codes=(RATE_LIMIT,PRODUCT_PERFORMANCE_RATE_LIMIT))
        observed = datetime.fromtimestamp(api.clock(), PT)
        body = response.content
        payload = strict_loads(body)
        data = payload.get("data")
        if not isinstance(data,dict) or not isinstance(data.get("list"),list):
            raise InvalidEvidence("invalid_product_envelope")
        current = data.get("total")
        if type(current) is not int or current<0 or total is not None and total!=current:
            raise InvalidEvidence("product_total_changed")
        total = current
        name = f"{no:05}-{digest(body)}.json.gz"
        meta = {"page":no, "endpoint":PERFORMANCE, "request":params, "observed":observed.isoformat(),
                "total":total, "records":len(data["list"]), "file":name, "sha256":digest(body)}
        page = Page.parse(meta,body)
        if len(page.data)>page_size:
            raise InvalidEvidence("product_page_size_exceeded")
        for row in page.data:
            child = validate_product(row,sid,"USD").child
            if child in seen:
                raise InvalidEvidence("duplicate_product")
            seen.add(child)
        yield page
        if len(seen)==total:
            return
        if len(seen)>total or not page.data:
            raise InvalidEvidence("incomplete_results")
    raise InvalidEvidence("page_budget")


def capture(api, token, sid, start, end, root, *, page_size=3000, max_pages=250, delay=2.0):
    """Give each new observation its own private root. On restart skip complete scopes.

    Restart an interrupted offset query from page one: an API without pinned
    snapshot tokens can shift records under a saved offset after attribution.
    """
    query=_query(api,sid,start,end,page_size,max_pages,delay)
    directory = Path(root) / digest(canonical(query))
    _private(directory)
    manifest = directory/"receipt.json"
    with _exclusive(directory):
        if manifest.is_file():
            pages, = manifest_groups(manifest)
            if (any(p.meta["endpoint"]!=PERFORMANCE or
                    any(p.meta["request"].get(k)!=v for k,v in query.items()) for p in pages) or
                    sum(len(p.data) for p in pages) != pages[0].meta["total"]):
                raise InvalidEvidence("inconsistent_saved_capture")
            return manifest
        records=[]
        for page in stream(api,token,sid,start,end,page_size=page_size,max_pages=max_pages,delay=delay):
            _atomic(directory/page.meta["file"],gzip.compress(page.body,mtime=0))
            records.append(page.meta)
            _atomic(directory/"pending.json",canonical(records).encode())
        _atomic(manifest,canonical(records).encode())
        (directory/"pending.json").unlink(missing_ok=True)
        return manifest
