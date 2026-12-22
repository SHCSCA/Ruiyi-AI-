"""V5 overview and ledger contract for the PostgreSQL product-performance lane.

Mount this router instead of the old metric routes when v6_pg is selected.
Read one pinned release per request. Never reuse a live listing or a V5 cache.
"""
from __future__ import annotations

from calendar import monthrange
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP, localcontext
import hashlib
import io
import json
import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response

import v6_context
import v6_focus as focus
import v6_read
import v6_store
from v6_product_clocks import Observation, by_child
from v6_metrics import InvalidEvidence, PERFORMANCE, PT, RATIOS


router = APIRouter(prefix="/api/v1")
DAY = timedelta(days=1)
CATEGORIES = ("shower", "faucet", "tub", "unclassified")
WINDOWS = {"day": 14, "week": 6, "month": 6}
Preset = Literal["today", "yesterday", "7d", "30d", "this_month", "last_month", "this_year", "custom", "published"]
Grain = Literal["day", "week", "month"]
Comparison = Literal["avg7", "t2"]
FIELDS = {"sales": "amount", "orders": "order_items", "units": "volume",
          "spend": "spend", "ad_sales": "ad_sales_amount", "ad_clicks": "clicks",
          "ad_orders": "ad_order_quantity", "ad_units": "ads_sales_volume_quantity",
          "natural_orders": "nature_order_items"}
MEASURE_NAMES = {column: name for name, column in FIELDS.items()}
DERIVED = {"natural_order_share": ("nature_order_items", "order_items"),
           "cvr": ("ad_order_quantity", "clicks"), "cpc": ("spend", "clicks")}
INPUTS = {**{k: (v,) for k, v in FIELDS.items()}, **RATIOS, **DERIVED}
METRICS = ("volume", "sales", "spend", "ad_sales", "acos", "roas", "tacos", "reserve", "profit")
NO_STORE = {"Cache-Control": "no-store"}


def _today(db):
    # Use the same server clock as /stores, even when the PC serves the API.
    stamp = db.execute("SELECT clock_timestamp()").fetchone()[0]
    if not isinstance(stamp, datetime) or stamp.utcoffset() is None:
        raise InvalidEvidence("invalid_business_clock")
    return stamp.astimezone(PT).date()


def _invalid():
    raise HTTPException(422, "请检查日期、店铺、发布版本及筛选条件。")


def _day(raw):
    try:
        value = date.fromisoformat(raw)
    except (ValueError, TypeError):
        _invalid()
    if str(value) != raw:
        _invalid()
    return value


def _asin(raw):
    if raw is None or raw == "ALL":
        return None
    if not re.fullmatch("[a-zA-Z0-9]{10}", raw):
        _invalid()
    return raw.upper()


@dataclass(frozen=True)
class Selection:
    store: str | None
    release: int | None
    category: str
    parent: str | None
    child: str | None
    mode: str
    paired: bool
    membership_hash: str | None = None


def _selection(request: Request, store_id: str | None = None, release_id: int | None = Query(None, ge=1),
               category: Literal["ALL", "shower", "faucet", "tub", "unclassified"] = "ALL",
               parent_asin: str | None = None, child_asin: str | None = None,
               metric_mode: Literal["orders", "units"] = "orders", paired: bool = False,
               membership_hash: str | None = Query(None, pattern="^[0-9a-f]{64}$")):
    params = request.query_params
    endpoint = request.url.path.rsplit("/", 1)[-1]
    if (any(len(params.getlist(k)) > 1 for k in params) or
            membership_hash is not None and (endpoint != "summary-cards" or release_id is None) or
            endpoint in {"today", "snapshot", "anomalies", "export"} and
            set(params) & {"date_preset", "start_date", "end_date"} or
            endpoint not in {"snapshot", "anomalies", "export"} and "report_date" in params or
            endpoint == "period-logs" and "date_preset" in params or
            set(params) & {"sid", "stage", "scope_id", "sku", "unassigned", "include_unassigned",
                           "marketplace", "currency", "timezone", "source", "batch_id"}):
        _invalid()
    parent, child = _asin(parent_asin), _asin(child_asin)
    focus.require_scope(parent, child)
    return Selection(store_id, release_id, category, parent, child,
                     "orders" if paired else metric_mode, paired, membership_hash)


def _range(ctx, today, preset, start, end):
    if preset == "custom" or start is not None or end is not None:
        if preset not in (None, "custom") or start is None or end is None:
            _invalid()
        first, last = _day(start), _day(end)
    elif preset in (None, "published"):
        first, last = ctx["first"], ctx["last"]
    elif preset == "today":
        first = last = today
    elif preset == "yesterday":
        first = last = today - DAY
    elif preset in ("7d", "30d"):
        # Pinned releases can be older than yesterday or end with a provisional day.
        last = ctx.get("closed_through") or today - DAY
        first = last - (int(preset[:-1]) - 1) * DAY
    elif preset == "last_month":
        last = today.replace(day=1) - DAY
        first = last.replace(day=1)
    elif preset == "this_month":
        first, last = today.replace(day=1), today
    elif preset == "this_year":
        first, last = today.replace(month=1, day=1), today
    else:
        _invalid()
    if first > last or last > today:
        _invalid()
    return first, last


def _calendar(d, grain):
    if grain == "week":
        return d - d.weekday()*DAY, d + (6-d.weekday())*DAY
    if grain == "month":
        return d.replace(day=1), d.replace(day=monthrange(d.year, d.month)[1])
    return d, d


def _recent(ctx, grain, limit):
    last = ctx["closed_through"]
    if not last:
        raise InvalidEvidence("awaiting_daily_evidence")
    first = last
    for i in range(limit):
        first = _calendar(first, grain)[0]
        if first <= ctx["first"]:
            return ctx["first"], last
        if i < limit - 1:
            first -= DAY
    return first, last


def _json(value):
    # Keep every decimal digit through the JSON boundary, including money.
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, (tuple, list)):
        return list(map(_json, value))
    if isinstance(value, dict):
        return {k: _json(v) for k, v in value.items()}
    return value


def _pending(status, extra=None, *, status_code=200):
    body = {**(extra or {}), "status": status, "items": [], "cards": [], "categories": [],
            "series": {}, "labels": [], "selected_period": None, "is_realtime": False}
    return JSONResponse(_json(body), status_code=status_code, headers=NO_STORE)


def _serve(q, build, *, export=False):
    try:
        if not v6_context.enabled():
            raise InvalidEvidence("pg_backend_not_enabled")
        with v6_store.connect() as db, v6_read.snapshot(db), localcontext() as decimal_context:
            decimal_context.prec = 60
            ctx = v6_context.current(db, q.store, release_id=q.release)
            result = build(db, ctx, _today(db))
            if isinstance(result, Response):
                return result
            return JSONResponse(_json(result), headers=NO_STORE)
    except InvalidEvidence as exc:
        reason = str(exc)
        if reason == "store_not_authorized":
            return _pending("store_unavailable", status_code=403)
        if reason == "membership_changed":
            return _pending(reason, {"detail": "所选范围的父子归属或品类配置已变化，请重新核对。"},
                            status_code=409)
        if reason in ("no_matching_rows", "scope_empty", "awaiting_daily_evidence", "release_unavailable"):
            status = "scope_empty" if reason == "no_matching_rows" else reason
            return _pending(status, status_code=404 if export or q.release is not None and
                            reason == "release_unavailable" else 200)
        return _pending("data_unavailable", status_code=503)
    except HTTPException:
        raise
    except Exception:
        # Neither driver errors nor provider data are suitable for the browser.
        return _pending("data_unavailable", status_code=503)


def _identity(ctx, q):
    extra = (dict(focus_active=True, focus_parent_count=len(focus.PARENTS), focus_child_count=len(focus.CHILDREN))
             if focus.active() else {})
    if ctx.get("release_kind")=="focus":
        extra.update(release_kind="focus")
    return dict(store_id=ctx["store_id"], release_id=ctx["release_id"], stage=ctx["stage"],
                scope_id=ctx["scope_id"], timezone=PT.key, currency="USD", category=q.category,
                parent_asin=q.parent or "ALL", child_asin=q.child, paired=q.paired, metric_mode=q.mode,
                sales_start_date=str(ctx["first"]), sales_end_date=str(ctx["last"]),
                closed_through=ctx["closed_through"],
                source_endpoint=None if ctx.get("release_kind")=="focus" else PERFORMANCE,
                sales_scope="lingxing_asin", ad_scope="lingxing_asin", is_realtime=False, **extra)


def _bounds(ctx, q, first, last, today, *, export=False):
    if last < first or last > today:
        _invalid()
    if first < ctx["first"] or last > ctx["last"] or (last == today and not ctx["intraday"]):
        waiting = last == today and first >= ctx["first"] and first == last
        return _pending("awaiting_realtime" if waiting else "range_unavailable",
                        {**_identity(ctx, q), "start_date": first, "end_date": last,
                         "realtime_pending": last == today}, status_code=404 if export else 200)


def _rolling_closed_dates(ctx):
    """Use the two revisable closed days at the version's Pacific publication date."""
    closed = ctx.get("closed_through")
    if "local_closed_days" not in ctx or not closed:
        return ()
    anchor = ctx["published"].astimezone(PT).date()
    return tuple(d for d in (anchor - 2 * DAY, anchor - DAY) if ctx["first"] <= d <= closed)


class Window:
    """The release controls ownership by day. Categories are a stamped operator configuration."""

    def __init__(self, db, ctx, q, first, last, prior=None):
        # Question answering also constructs Window directly.
        focus.require_scope(q.parent, q.child)
        self.focused = focus.active()
        self.db, self.ctx, self.q = db, ctx, q
        self.first, self.last = first, last
        self.key = ctx["store_id"], ctx["scope_id"], ctx["release_id"]
        self.tables=focus.tables(ctx)
        self.daily_sources={}
        self.manual_sources={}
        if ctx.get("release_kind")=="focus" and (
                not self.focused or ctx["scope_id"]!=focus.data_scope(ctx["sid"])):
            raise InvalidEvidence("store_not_authorized")
        # One metadata lookup, no KPI aggregation here. Never expand a SKU
        # array into a second copy of a child-day. Include prior-only parents
        # so a historical category filter is not biased toward current members.
        ownership_sql = f"""
            WITH ownership AS (
            SELECT d.parent_asin,d.child_asin,c.category,c.revision,
                   range_agg(daterange(d.report_date,d.report_date,'[]'))
                       FILTER (WHERE d.report_date >= %s) AS active_days
            FROM {self.tables.days} r JOIN {self.tables.day_facts} d
              ON d.store_id=r.store_id AND d.scope_id=r.scope_id AND d.batch_id=r.batch_id
             AND d.report_date=r.report_date
            LEFT JOIN v6.dim_parent_categories c ON c.store_id=d.store_id AND c.parent_asin=d.parent_asin
            WHERE r.store_id=%s AND r.scope_id=%s AND r.release_id=%s
              AND r.report_date BETWEEN %s AND %s
              AND d.report_date BETWEEN %s AND %s AND d.sid=%s
              AND d.currency_code='USD' AND d.source_scope='asin'
               AND ({focus.SQL_FOCUS("d")})
            GROUP BY d.parent_asin,d.child_asin,c.category,c.revision
            )
            SELECT parent_asin,child_asin,category,revision,{v6_read.DAY_RANGES} FROM ownership
        """
        earliest=max(ctx["first"],prior or first)
        from v6_pc_pages import ownership
        def load():
            return db.execute(ownership_sql,(first,*self.key,earliest,last,earliest,last,ctx["sid"])).fetchall()
        # The generic ownership cache is keyed by the whole-store release.
        rows=load() if self.focused else ownership(db,ctx,earliest,first,last,load)
        self.codes, self.revisions, self.members = {}, {}, set()
        history = defaultdict(list)
        for parent, child, code, revision, spans in rows:
            if self.focused and (parent not in focus.PARENTS or child not in focus.members(parent)):
                raise InvalidEvidence("product_membership_mismatch")
            self.codes[parent] = code or "unclassified"
            if parent:
                self.revisions[parent] = revision
            if spans:
                self.members.add((parent, child))
                history[child].extend((a, b, parent) for a, b in spans)
        self.parents = sorted({p for p, _ in self.members if p})
        self.selected = self.matches(q.category)
        if not self.selected:
            raise InvalidEvidence("membership_changed" if q.membership_hash else "scope_empty")
        if self.focused:
            self.intervals = history
        self.membership = self._membership(history)
        if q.membership_hash and q.membership_hash != self.membership["sha256"]:
            raise InvalidEvidence("membership_changed")
        if ctx.get("release_kind")=="focus":
            self.daily_sources=self._focus_sources(earliest)

    def _focus_sources(self, first):
        """Resolve each pinned day once, including comparisons crossing the cutover."""
        rows=self.db.execute(f"""
            SELECT r.report_date,r.batch_id,b.received_at,b.source_updated_at,b.source_kind,b.endpoint,
                   b.source_kind='lingxing_openapi' AND EXISTS (
                       SELECT FROM lx_source.receipt t WHERE t.store_id=r.store_id
                         AND t.receipt_id=r.batch_id AND t.attrs->>'kind'='focus_manual_product_v1')
            FROM {self.tables.days} r JOIN {self.tables.batches} b USING (store_id,scope_id,batch_id)
            WHERE r.store_id=%s AND r.scope_id=%s AND r.release_id=%s
              AND r.report_date BETWEEN %s AND %s AND {focus.product_test(self.ctx,'b')}
              AND b.sid=%s AND b.currency='USD' AND b.state='checked'
              AND b.expected_rows=b.received_rows AND b.received_rows={len(focus.CHILDREN)}
              AND b.issues->'blocking'='[]'::jsonb
              AND b.first_day=r.report_date AND b.last_day=r.report_date
              AND b.received_at<=b.verified_at AND b.verified_at<=%s
            ORDER BY r.report_date
        """,(*self.key,first,self.last,self.ctx["sid"],self.ctx["published"])).fetchall()
        if len(rows)!=(self.last-first).days+1:
            raise InvalidEvidence("release_day_gap")
        original,targeted=focus.product_endpoints(self.ctx)
        result,manual={},{}
        for i,(day,batch,stamp,updated,kind,endpoint,is_manual) in enumerate(rows):
            if (day!=first+i*DAY or self.ctx["batches"].get(day)!=batch
                    or (kind,endpoint) not in (("response",original),("extracted",original),("lingxing_openapi",original),
                                               ("lingxing_mcp",targeted))):
                raise InvalidEvidence("release_day_mismatch")
            result[day]=(day,batch,stamp,updated,kind,endpoint)
            if is_manual:
                manual[day]=stamp
        self.manual_sources=by_child(self.db,self.ctx,manual,self.selected)
        return result

    def _origins(self,day,child):
        if day in self.manual_sources:
            items=self.manual_sources[day]
            return [items[child]] if child else [items[key] for key in sorted(items)]
        return [Observation(*self.daily_sources[day][2:])]

    def source_info(self,first,last,*,child=None):
        if not self.daily_sources:
            return {}
        # A day counts once, even when an approved edit replaced only one
        # of its products. Keep the manifest's batch separate from row origins.
        counts=Counter()
        origins=[]
        for i in range((last-first).days+1):
            selected=self._origins(first+i*DAY,child)
            kinds={r.kind for r in selected}
            counts[next(iter(kinds)) if len(kinds)==1 else "mixed"]+=1
            origins.extend(selected)
        updated=[r.updated for r in origins]
        return dict(source_endpoint=" + ".join(dict.fromkeys(r.endpoint for r in origins)),
                    source_kind=next(iter(counts)) if len(counts)==1 else "mixed",source_days=dict(counts),
                    source_received_at=v6_read._time(max(r.received for r in origins)),
                    source_oldest_at=v6_read._time(min(r.received for r in origins)),
                    source_updated_at=v6_read._time(max(updated)) if all(updated) else None)

    def _membership(self, history):
        """Count a child once per business day, even when it moves between categories."""
        expected = (self.last - self.first).days + 1
        children = sorted({child for _, child in self.selected})
        started, ended, moved = Counter(), Counter(), Counter()
        self.transitions = started, ended, moved
        self.category_days = Counter()
        known = selected = changed = recategorized = partial = 0
        examples, row_keys = [], []
        for child in children:
            spans = sorted(history[child], key=lambda span: span[0])
            prior, included_days, links = None, 0, []
            for first, last, parent in spans:
                if not self.first <= first <= last <= self.last or prior is not None and first <= prior[1]:
                    raise InvalidEvidence("product_membership_mismatch")
                days = (last-first).days + 1
                known += days
                include = (parent, child) in self.selected
                if include:
                    included_days += days
                    self.category_days[self.codes[parent]] += days
                    if first > self.first:
                        started[first] += 1
                    if last < self.last:
                        ended[last + DAY] += 1
                if prior and first == prior[1] + DAY and prior[2] != parent and include and prior[3]:
                    moved[first] += 1
                    started[first] -= 1
                    ended[first] -= 1
                prior = first, last, parent, include
                links.append((str(first), str(last), parent, self.codes[parent],
                              self.revisions.get(parent), include))
            selected += included_days
            changed += len({p for _, _, p in spans}) > 1
            recategorized += len({self.codes[p] for _, _, p in spans}) > 1
            partial += included_days < expected
            row_keys.append((child, links))
            if len(examples) < 10 and (len(spans) > 1 or included_days < expected or self.q.child):
                fields = ("start_date", "end_date", "parent_asin", "category", "category_revision", "included")
                examples.append({"child_asin": child, "assignment_history": [dict(zip(fields, x)) for x in links]})
        key = (*self.key, self.q.category, self.q.parent, self.q.child, str(self.first), str(self.last), row_keys)
        if self.focused:
            key += ([(p, sorted(focus.members(p))) for p in sorted(focus.PARENTS)],)
        # The identity consists only of strings, dates already converted to
        # ISO, integer revisions, bools and nulls. No metric or Decimal enters it.
        encoded=json.dumps(key,ensure_ascii=False,allow_nan=False,separators=(",",":"))
        return {"basis": "release_business_day", "category_basis": "current_parent_configuration",
                "sha256": v6_store.digest(encoded), "unique_children": len(children),
                "child_days": selected, "changed_parent_children": changed,
                "cross_category_children": recategorized, "partial_children": partial,
                "filtered_child_days": known-selected, "missing_child_days": len(children)*expected-known,
                "examples": examples}

    def matches(self, category):
        return {(p, c) for p, c in self.members
                if (not self.q.parent or self.q.parent == p) and (not self.q.child or self.q.child == c)
                and (category == "ALL" or self.codes[p] == category)}

    def filters(self, category=None):
        code = category or self.q.category
        args = dict(child_asin=self.q.child, stage=self.ctx["stage"])
        if self.q.parent:
            if code != "ALL" and self.codes.get(self.q.parent) != code:
                raise InvalidEvidence("scope_empty")
            args["parent_asin"] = self.q.parent
        elif code != "ALL":
            parents = sorted(p for p, c in self.codes.items() if p and c == code)
            orphan = self.codes.get(None) == code
            if parents:
                args["parent_asin"] = parents
                if orphan:
                    args["include_unassigned"] = True
            elif orphan:
                args["unassigned"] = True
            else:
                raise InvalidEvidence("scope_empty")
        elif self.focused:
            # Keep even the default ALL query explicitly scoped. Do not limit
            # the prior period to parents that also have rows in this period.
            args["parent_asin"] = sorted(focus.PARENTS)
        return args

    def overview(self, grain="day", *, category=None, first=None, last=None):
        report = v6_read.overview(self.db, *self.key, first or self.first, last or self.last,
                                  grain=grain, **self.filters(category))
        if first is None and last is None:
            # The independently grouped business-day intervals must cover
            # exactly the same child-day rows as the financial aggregation.
            expected = (self.category_days[category] if category and category != "ALL"
                        else self.membership["child_days"])
            if report["total"]["row_count"] != expected:
                raise InvalidEvidence("product_membership_mismatch")
        return report

    def products(self, level, page, size, day=None):
        result = v6_read.products(self.db, *self.key, day or self.first, day or self.last, level=level,
                                  page=page, page_size=size, **self.filters())
        if self.focused:
            # Validate the page before it can populate a leader card, CSV or
            # export revision. Never trim an unrelated page and keep its total.
            pairs = self.selected if day is None else {
                (p,c) for p,c in self.selected if any(owner==p and a<=day<=b for a,b,owner in self.intervals[c])}
            allowed = {p for p, _ in pairs} if level == "parent" else {c for _, c in pairs}
            expected = min(size,max(0,len(allowed)-(page-1)*size))
            if (result["total"] != len(allowed) or len(result["items"]) != expected
                    or len({r["group_key"] for r in result["items"]}) != expected):
                raise InvalidEvidence("product_membership_mismatch")
            for item in result["items"]:
                parent, child = item["parent_asin"], item["child_asin"]
                ident = parent if level == "parent" else child
                if (ident not in allowed or item["group_key"] != f"{level}:{ident}"
                        or (level == "child" and (parent, child) not in pairs)
                        or (level == "parent" and (child is not None
                                                   or item["child_count"] != sum(p==parent for p,_ in pairs)))):
                    raise InvalidEvidence("product_membership_mismatch")
        return result

    def receipts(self, daily):
        return self.period_receipts(daily, ())[0]

    def period_receipts(self, daily, previous):
        """Read both ranges with a single pinned lookup, retaining the actual dates."""
        days = (self.last - self.first).days + 1
        first = self.first - len(previous)*DAY
        if len(daily) != days or (previous and first != max(self.ctx["first"], self.first - days*DAY)):
            raise InvalidEvidence("release_day_gap")
        if self.daily_sources:
            rows=[self.daily_sources[first+i*DAY][:4] for i in range((self.last-first).days+1)]
        else:
            rows = self.db.execute(f"""
                SELECT r.report_date,r.batch_id,b.received_at,b.source_updated_at
                FROM {self.tables.days} r JOIN {self.tables.batches} b USING (store_id,scope_id,batch_id)
                WHERE r.store_id=%s AND r.scope_id=%s AND r.release_id=%s
                  AND r.report_date BETWEEN %s AND %s AND {focus.product_test(self.ctx,"b")}
                ORDER BY r.report_date
            """, (*self.key, first, self.last)).fetchall()
        if len(rows) != len(previous) + days:
            raise InvalidEvidence("release_day_gap")
        reviews={}
        if self.daily_sources and self.ctx.get("manifest_sha256"):
            from v6_review_history import read as review_history
            reviews=review_history(self.db,self.ctx,rows,{c for _,c in self.selected})
        current, earlier = [], []
        started, ended, moved = self.transitions
        local = set(self.ctx.get("local_closed_days", ()))
        # A historical release retains the rolling window in force when published.
        rolling = _rolling_closed_dates(self.ctx)
        for index, ((day, batch, stamp, updated), item) in enumerate(zip(rows, [*previous, *daily], strict=True)):
            if (day != first + index*DAY or str(day) != item["start"] or item["start"] != item["end"]
                    or self.ctx["batches"].get(day) != batch):
                raise InvalidEvidence("release_day_mismatch")
            is_previous = day < self.first
            if is_previous and not item["observed_days"]:
                # No matching child-day in this scope. A store-level receipt
                # cannot supply provenance for an absent comparison point.
                continue
            entry = {"day": str(day), "batch_id": batch,
                     "captured_at": stamp.astimezone(PT).isoformat(timespec="seconds"),
                     "source_updated_at": updated.astimezone(PT).isoformat(timespec="seconds") if updated else None,
                     "is_intraday": self.ctx["intraday"] and day == self.ctx["last"],
                     "child_count": item["row_count"] if item["observed_days"] else None,
                     # Assignment transitions were computed only for the selected window.
                     "membership_change": None if day <= self.first else
                         {"entered": started[day], "left": ended[day], "changed_parent": moved[day]},
                     "sources": item["sources"]}
            if self.daily_sources:
                info=self.source_info(day,day)
                entry.update(source_kind=info["source_kind"],source_endpoint=info["source_endpoint"],
                             source_updated_at=info["source_updated_at"],captured_at=info["source_received_at"])
                if day in reviews and item["observed_days"]:
                    if (day in self.manual_sources and
                            (reviews[day]["selected_at"]!=info["source_received_at"] or
                             reviews[day]["oldest_at"]!=info["source_oldest_at"])):
                        raise InvalidEvidence("release_day_mismatch")
                    entry["review"]=reviews[day]
            if "local_closed_days" in self.ctx:
                closed = self.ctx["closed_through"]
                single = day in local
                if single and not (closed and day <= closed and day <= stamp.astimezone(PT).date()
                                   and stamp <= self.ctx["published"]):
                    raise InvalidEvidence("invalid_local_receipt")
                entry.update(is_rolling=day in rolling,
                             is_single_receipt=single, is_carried=single and stamp.astimezone(PT).date()==day)
            (earlier if is_previous else current).append(entry)
        return current, earlier

    def previous(self, first, last):
        if last < self.ctx["first"]:
            return None
        try:
            return self.overview(first=max(first, self.ctx["first"]), last=last)
        except InvalidEvidence as exc:
            if str(exc) == "no_matching_rows":
                return None
            raise

    def context(self, report, *, include_parent_index=True):
        meta = report["meta"]
        info = self.source_info(self.first,self.last)
        if self.manual_sources:
            meta = dict(meta, captured_at=info["source_received_at"],oldest_capture=info["source_oldest_at"],
                        source_updated_at=info["source_updated_at"])
        parents = {p for p, _ in self.selected if p}
        index = ({"category_revisions":self.revisions,
                  "parents":[{"parent_asin":p,"category":self.codes[p]} for p in self.parents]}
                 if include_parent_index else {})
        return {**_identity(self.ctx, self.q), **info,
                "status": "ready", "meta": meta,
                "start_date": self.first, "end_date": self.last, "window_days": meta["days"],
                "requested_end_date": self.last, "is_intraday": meta["is_intraday"],
                "last_sync_pst": meta["captured_at"], "source_updated_at": meta["source_updated_at"],
                "realtime_pending": False, "settlement_available": False, "settlement_status": None,
                "profit_basis": {"display_enabled": False}, "parent_count": len(parents),
                "child_count": len({c for _, c in self.selected}),
                "unassigned_child_count": len({c for p, c in self.selected if not p}),
                "category_basis": "current_parent_configuration", "membership": self.membership, **index}


def _round(number):
    return number.quantize(Decimal(".01"), rounding=ROUND_HALF_UP) if number is not None else None


def _divide(a, b, *, percentage=True):
    return None if a is None or b is None or b <= 0 else Decimal(a) * (100 if percentage else 1) / Decimal(b)


def _change(value, baseline):
    if value is None or baseline is None:
        return None, None
    diff = Decimal(value) - Decimal(baseline)
    def rounded(change):
        result = _round(change)
        return result.copy_abs() if result == 0 else result
    return rounded(_divide(diff, abs(Decimal(baseline)))), rounded(diff)


def _comparison_value(measures, name):
    """Only compare covered metrics. Keep full precision until after subtraction."""
    value = measures[name]
    if value is None:
        return None
    if name in RATIOS:
        evidence = measures["ratio_evidence"][name]
        # Lingxing's zero-denominator sentinel is a display value, not a rate.
        if evidence["denominator"] is None or evidence["denominator"] <= 0 or evidence["raw"] is None:
            return None
        return Decimal(evidence["raw"]) * (1 if name == "roas" else 100)
    if name in DERIVED:
        numerator, denominator = DERIVED[name]
        return _divide(measures[MEASURE_NAMES[numerator]], measures[MEASURE_NAMES[denominator]],
                       percentage=name != "cpc")
    return value


def _available(metric, row):
    if not row or not row["observed_days"] or metric not in INPUTS:
        return False
    data = row["values"]
    if any(data[field] is None for field in INPUTS[metric]):
        return False
    return metric != "natural_order_share" or 0 <= data["nature_order_items"] <= data["order_items"]


def _measure(row):
    """Coverage gates presentation. Ratios and their source always come from v6_read."""
    complete = bool(row and row["observed_days"] == row["expected_days"])
    data = row["values"] if row else {}
    values = {k: data[v] if complete else None for k, v in FIELDS.items()}
    values.update(reserve=None, profit=None, settlement_profit=None)
    evidence = {}
    for k, (top, bottom) in RATIOS.items():
        a, b = data.get(top), data.get(bottom)
        raw = data.get(k)
        direct = bool(row and row["sources"][k] == "lingxing")
        reason = ("incomplete_period" if not complete else
                  "missing_inputs" if a is None or b is None else
                  None if direct and raw is not None else
                  "zero_denominator" if b == 0 else "negative_denominator" if b < 0 else
                  "not_returned" if raw is None else None)
        values[k] = row["display"][k] if not reason else None
        evidence[k] = {"source": row["sources"][k] if row else "not_returned",
                       "direct_zero_denominator": bool(direct and complete and b == 0),
                       "raw": raw, "display": values[k], "reason": reason,
                       "numerator": a if complete else None, "denominator": b if complete else None,
                       "numerator_field": top, "denominator_field": bottom}
    for k, (top, bottom) in DERIVED.items():
        values[k] = _round(_divide(data[top], data[bottom], percentage=k != "cpc")) \
            if complete and _available(k, row) else None
    costs = {k: data[k] if complete else None
             for k in ("ads_sp_cost", "ads_sd_cost", "shared_ads_sb_cost", "shared_ads_sbv_cost")}
    return {**values, "ad_costs": costs, "sources": {k: item["source"] for k, item in evidence.items()},
            "ratio_evidence": evidence, "basis": row["basis"] if row else "not_returned",
            "reference_batch": row["reference_batch"] if row else None}


def _coverage(series):
    return {k: sum(_available(k, row) for row in series) for k in (*INPUTS, "reserve", "profit", "settlement_profit")}


def _prior(window, start, days):
    first, last = start - days*DAY, start - DAY
    previous = window.previous(first, last)
    values = _measure(previous["total"] if previous and previous["meta"]["days"] == days else None)
    series = previous["series"] if previous else []
    return first, last, values, series


def _labels(first, last):
    return [str(first + i*DAY) for i in range((last-first).days+1)]


def _summary(window, *, keys=None, compare=None, report=None, include_parent_index=True):
    if report is None:
        report = window.overview()
    total, rows = _measure(report["total"]), report["series"]
    days = report["meta"]["days"]
    first, last, previous, prev_rows = _prior(window, window.first, days)
    coverage, prior_coverage = _coverage(rows), _coverage(prev_rows)
    q = window.q
    aliases = {"volume": q.mode}
    metrics = keys or (("orders", "units", *METRICS[1:]) if q.paired else METRICS)
    current_daily = [_measure(row) for row in rows]
    previous_daily = {r["start"]: _measure(r) for r in prev_rows}
    previous_labels = _labels(first, last)
    series, cards = {}, []
    intraday = report["meta"]["is_intraday"]
    for key in metrics:
        name = aliases.get(key, key)
        value, prior = total[name], previous[name]
        change, points = ((None, None) if intraday else
                          _change(_comparison_value(total, name), _comparison_value(previous, name)))
        # Lingxing's trend cards compare the displayed two-decimal rates. Keep
        # the raw comparisons above for existing consumers. A null difference
        # also excludes partial periods and direct zero-denominator sentinels.
        in_points = name in ("acos", "tacos")
        display_change = change
        if name in RATIOS and points is not None:
            relative, difference = _change(value, prior)
            display_change = difference if in_points else relative
        source = total["sources"].get(name)
        cards.append(dict(metric=key, value=value, previous=prior, change_pct=change,
                          change_amount=None if in_points else points,
                          change_points=points if in_points else None,
                          display_change=display_change, display_change_unit="pp" if in_points else "%",
                          observed_days=coverage[name], covered_days=coverage[name],
                          previous_covered_days=prior_coverage[name], observed_value=value,
                          source=source or FIELDS.get(name), evidence=total["ratio_evidence"].get(name)))
        series[key] = {"current": [r[name] for r in current_daily],
                       "previous": [previous_daily.get(day, {}).get(name) for day in previous_labels]}
    labels = [r["start"] for r in rows]
    receipts, previous_receipts = window.period_receipts(rows, prev_rows)
    # Date coverage is independent of metric comparability. A complete day
    # can still have a zero denominator or an unavailable optional field.
    previous_status = ("outside_release" if last < window.ctx["first"] else
                       "scope_empty" if not previous_receipts else
                       "partial" if len(previous_receipts) < days else "ready")
    result = {**window.context(report,include_parent_index=include_parent_index), "labels": labels, "series": series,
              "sources": total["sources"], "ratio_evidence": total["ratio_evidence"],
              "basis": total["basis"], "reference_batch": total["reference_batch"],
              "previous_start_date": first, "previous_end_date": last, "previous_labels": previous_labels,
              "previous_status": previous_status, "previous_covered_days": len(previous_receipts),
              "previous_receipts": previous_receipts, "previous_sources": previous["sources"],
              "previous_ratio_evidence": previous["ratio_evidence"], "previous_basis": previous["basis"],
              "previous_reference_batch": previous["reference_batch"],
              "has_provisional_tail": intraday, "provisional_dates": labels[-1:] if intraday else [],
              "provisional_start_index": len(labels)-1 if intraday else None,
              "ad_costs": total["ad_costs"], "receipts": receipts,
              "comparison_available": not intraday and total["sales"] is not None and previous["sales"] is not None,
              "granularity": "day"}
    if compare:
        result.update(compare_mode=compare)
    else:
        result.update(cards=cards)
    if intraday and days == 1:
        latest = current_daily[-1]
        result["today_observation"] = {"basis": "lingxing_asin", "report_date": labels[-1],
                                       "collected_at": report["meta"]["captured_at"],
                                       "child_count": result["child_count"],
                                       "sales": _sales(latest)}
    return result


def _window(q, preset, start, end, build, *, prior=False):
    def load(db, ctx, today):
        first, last = _range(ctx, today, preset, start, end)
        missing = _bounds(ctx, q, first, last, today)
        if missing:
            return missing
        before = first - ((last-first).days+1)*DAY if prior else first
        return build(Window(db, ctx, q, first, last, before))
    return _serve(q, load)


@router.get("/overview/summary-cards")
def summary_cards(q: Selection = Depends(_selection), date_preset: Preset | None = None,
                  start_date: str | None = None, end_date: str | None = None, include_parent_index: bool = True):
    return _window(q, date_preset, start_date, end_date,
                   lambda w: _summary(w,include_parent_index=include_parent_index),prior=True)


@router.get("/overview/trend")
def trend(q: Selection = Depends(_selection), date_preset: Preset | None = None,
          start_date: str | None = None, end_date: str | None = None,
          compare_mode: Literal["metric", "time"] = "metric", metrics: str = "sales,spend,acos"):
    keys = list(dict.fromkeys(k.strip() for k in metrics.split(",")))
    if any(k not in (*METRICS, "orders", "units") for k in keys) or compare_mode == "metric" and len(keys) > 4:
        _invalid()
    return _window(q, date_preset, start_date, end_date,
                   lambda w: _summary(w, keys=keys[:1] if compare_mode == "time" else keys,
                                      compare=compare_mode), prior=True)


def _sales(values):
    return {"total_sales": values["sales"], "total_orders": values["orders"], "total_units": values["units"]}


@router.get("/overview/today")
def today(q: Selection = Depends(_selection)):
    def live(w):
        report = w.overview()
        result = _summary(w, report=report)
        daily = _measure(report["total"])
        return {**result, "report_date": w.last, "collected_at": result["last_sync_pst"],
                "provisional": True, "sales": _sales(daily), "ready_children": result["child_count"],
                "ad_totals": {k: daily[k] for k in ("spend", "ad_sales", "ad_orders", "ad_units", "ad_clicks")},
                "sp": {"status": "unavailable", "has_scope_rows": False, "totals": {}, "campaigns": None},
                "is_partial_ad_scope": False, "hours": [], "hourly_available": False,
                "expires_in_seconds": None}
    return _window(q, "today", None, None, live, prior=True)


def _contribution(row, total_sales, **labels):
    values = _measure(row)
    return {**labels, **values, "sales_share_pct": _round(_divide(values["sales"], total_sales)),
            "settlement_gross_profit": None, "settlement_margin_pct": None,
            "observed_days": {k: row["observed_days"] if _available(k, row) else 0 for k in INPUTS}}


def _categories(w, *, include_parent_index=True):
    report = w.overview("period")
    total = _measure(report["total"])["sales"]
    items, unclassified = [], None
    for code in CATEGORIES:
        if w.q.category not in ("ALL", code):
            continue
        members = w.matches(code)
        if not members:
            continue
        row = report if len(members) == len(w.selected) else w.overview("period", category=code)
        category = _contribution(row["total"], total, category=code, child_count=len({c for _, c in members}))
        if code == "unclassified":
            unclassified = category
        else:
            items.append(category)
    leaders = []
    if not items and unclassified and total is not None and total > 0:
        # No configured category should be invented from a title. Provide
        # real, same-version contribution at the next available grain.
        for row in w.products("parent", 1, 3)["items"]:
            if row["observed_days"] != row["expected_days"]:
                leaders = []
                break
            leaders.append(_contribution(row,total, **{key:row[key] for key in
                ("group_key","parent_asin","child_asin","child_count","title","assignment")}))
    return {**w.context(report,include_parent_index=include_parent_index), "categories": items, "unclassified": unclassified,
            "parent_leaders":leaders, "total_sales": total}


@router.get("/overview/category-contribution")
def category_contribution(q: Selection = Depends(_selection), date_preset: Preset | None = None,
                          start_date: str | None = None, end_date: str | None = None,
                          include_parent_index: bool = True):
    return _window(q, date_preset, start_date, end_date,
                   lambda w:_categories(w,include_parent_index=include_parent_index))


@router.get("/overview/parent-contribution")
def parent_contribution(q: Selection = Depends(_selection), date_preset: Preset | None = None,
                        start_date: str | None = None, end_date: str | None = None,
                        page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=500)):
    def parents(w):
        report = w.overview("period")
        total = _measure(report["total"])["sales"]
        groups = w.products("parent", page, page_size)
        items = [_contribution(row, total, category=w.codes[row["parent_asin"]],
                               **{field: row[field] for field in
                                  ("group_key", "parent_asin", "child_asin", "child_count",
                                   "title", "assignment", "small_image_url")})
                 for row in groups["items"]]
        return {**w.context(report), "items": items, "page": page, "page_size": page_size,
                "total": groups["total"], "total_sales": total}
    return _window(q, date_preset, start_date, end_date, parents)


def _record(row, day_rows, grain, open_day):
    first, last = _day(row["start"]), _day(row["end"])
    calendar_first, calendar_end = _calendar(first, grain)
    covered = _coverage(day_rows)
    values = _measure(row)
    if covered["natural_order_share"] < row["expected_days"]:
        values["natural_order_share"] = None
    return {**values, "start_date": str(first), "end_date": str(last),
            "calendar_start_date": str(calendar_first), "calendar_end_date": str(calendar_end),
            "days": row["expected_days"], "period_to_date": last < calendar_end,
            "observed_days": row["observed_days"], "covered_days": covered,
            "provisional": open_day == last}


def _selected(w, item, compare):
    first, last = _day(item["start_date"]), _day(item["end_date"])
    days = item["days"]
    prior_days = 7 if compare == "avg7" else days
    lo, hi, base, rows = _prior(w, first, prior_days)
    coverage = _coverage(rows)
    quantities = ("orders", "units") if w.q.paired else (w.q.mode,)
    metrics = []
    for name in ("sales", *quantities, "spend", "natural_order_share", "cpc", "cvr"):
        current = item[name]
        baseline = base[name] if coverage[name] == prior_days else None
        if baseline is not None and name in FIELDS and days != prior_days:
            baseline = Decimal(baseline) * days / prior_days
        comparison = _comparison_value(base, name) if name in DERIVED and baseline is not None else baseline
        delta, points = ((None, None) if item["provisional"] else
                         _change(_comparison_value(item, name), comparison))
        metrics.append({"metric": name, "value": current,
                        "baseline": _round(baseline) if days != prior_days else baseline,
                        "change_pct": delta, "change_points": points if name in ("natural_order_share", "cvr") else None,
                        "input_covered": item["covered_days"][name] == days,
                        "baseline_covered_days": coverage[name]})
    return {"start_date": first, "end_date": last, "days": days, "metrics": metrics,
            "compare_base": compare, "baseline_days": prior_days, "baseline_start_date": lo,
            "baseline_end_date": hi, "provisional": item["provisional"],
            **({"rolling_dates": item["rolling_dates"]} if "rolling_dates" in item else {}),
            "export_revision": None if last != first or item["provisional"] or not item["observed_days"] else
                               _digest(_detail_csv(w, first))}


def _ledger(q, grain, limit, start, end, compare, *, snapshot=False, export=False):
    def load(db, ctx, today):
        if start is not None or end is not None:
            first, last = _range(ctx, today, "custom", start, end)
        else:
            first, last = _recent(ctx, grain, limit or WINDOWS[grain])
        missing = _bounds(ctx, q, first, last, today, export=export)
        if missing:
            return missing
        if snapshot and (not ctx["closed_through"] or last > ctx["closed_through"]):
            return _pending("awaiting_daily_evidence", _identity(ctx, q))
        latest = max(first, _calendar(last, grain)[0])
        prior = latest - (7 if compare == "avg7" else (last-latest).days+1)*DAY
        w = Window(db, ctx, q, first, last, min(prior, first))
        report = w.overview(grain)
        days = report if grain == "day" else w.overview("day")
        by_day = {r["start"]: r for r in days["series"]}
        live = last if report["meta"]["is_intraday"] else None
        entries = report["series"]
        count = limit or len(entries)
        items = [_record(row, [by_day[d] for d in _labels(_day(row["start"]), _day(row["end"]))], grain, live)
                 for row in reversed(entries[-count:])]
        if "local_closed_days" in ctx:
            # Weekly and monthly rows may straddle the cutoff. Account for
            # only the closed days actually observed in the selected scope.
            rolling = [str(day) for day in _rolling_closed_dates(ctx)
                       if str(day) in by_day and by_day[str(day)]["observed_days"]]
            for item in items:
                item["rolling_dates"] = [day for day in rolling if item["start_date"] <= day <= item["end_date"]]
        if w.daily_sources:
            for item in items:
                item.update(w.source_info(_day(item["start_date"]), _day(item["end_date"])))
        context = w.context(report)
        if export:
            return _download(_csv(w, items, {}), "operations-summary.csv")
        context.update(receipts=w.receipts(days["series"]), ad_costs=items[0]["ad_costs"])
        selected = _selected(w, items[0], compare or "t2") if compare or snapshot else None
        if snapshot:
            expected = today - DAY
            return {**context, **selected, "report_date": last, "expected_date": expected,
                    "lag_days": (expected-last).days, "brand_allocation_pending": None,
                    "sources": items[0]["sources"], "ratio_evidence": items[0]["ratio_evidence"]}
        return {**context, "items": items, "granularity": grain, "limit": count, "cutoff_date": last,
                "evidence_period": {k: items[0][k] for k in ("start_date", "end_date")},
                "sources": items[0]["sources"], "ratio_evidence": items[0]["ratio_evidence"],
                "truncated": count < len(entries), "selected_period": selected}
    return _serve(q, load, export=export)


@router.get("/daily/period-logs")
def period_logs(q: Selection = Depends(_selection), granularity: Grain = "day",
                start_date: str | None = None, end_date: str | None = None,
                limit: int | None = Query(None, ge=1, le=366), compare_base: Comparison | None = None,
                export: Literal["csv"] | None = None):
    return _ledger(q, granularity, limit, start_date, end_date, compare_base, export=export == "csv")


@router.get("/daily/snapshot")
def snapshot(q: Selection = Depends(_selection), report_date: str | None = None,
             compare_base: Comparison = "t2"):
    return _ledger(q, "day", 1, report_date, report_date, compare_base, snapshot=True)


CSV_FIELDS = {
    "start_date": "开始美西日", "end_date": "截止美西日", "observed_days": "有记录天数", "days": "应覆盖天数",
    "sales": "销售额", "orders": "订单", "units": "件数", "spend": "广告花费", "ad_sales": "广告销售额",
    "ad_clicks": "广告点击", "ad_orders": "广告订单", "ad_units": "广告件数", "acos": "ACOS%",
    "roas": "ROAS", "tacos": "TACOS%", "cpc": "CPC", "cvr": "CVR%", "natural_order_share": "自然订单占比%",
}


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _safe_cell(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return _json(value)


def _csv(w, rows, extra):
    columns = {**extra, **CSV_FIELDS}
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    label = ["统计范围"] if w.focused else []
    scope = [f"仅限授权 {len(focus.PARENTS)} 个父体及 {len(focus.CHILDREN)} 个子体"] if w.focused else []
    if w.daily_sources:
        label.extend(["来源接口","原件类型"])
    rolling = "local_closed_days" in w.ctx
    suffix = ["本行盘中暂定日（美西）", "本行可回补的已结束日（美西）"] if rolling else []
    if w.daily_sources:
        suffix.extend(["最早接收时刻（美西）","最后接收时刻（美西）"])
    writer.writerow(["店铺", "发布版本", "阶段", "币种", *label, "品类筛选", "父体筛选", "子体筛选",
                     *columns.values(), "ACOS来源", "TACOS来源", "ROAS来源", "盘中暂定", *suffix])
    for row in rows:
        source,clocks=[],[]
        if w.daily_sources:
            info=w.source_info(_day(str(row["start_date"])),_day(str(row["end_date"])),
                               child=row.get("child_asin"))
            source=[info["source_endpoint"],info["source_kind"]]
            clocks=[info["source_oldest_at"],info["source_received_at"]]
        writer.writerow([_safe_cell(v) for v in (
            w.ctx["store_id"], w.ctx["release_id"], w.ctx["stage"], "USD", *scope, *source, w.q.category,
            w.q.parent or "ALL", w.q.child or "ALL", *(row[k] for k in columns),
            *(row["sources"][k] for k in RATIOS), "是" if row["provisional"] else "否",
            *([row["end_date"] if row["provisional"] else "", " | ".join(row["rolling_dates"])] if rolling else []),
            *clocks)])
    return stream.getvalue().encode("utf-8-sig")


def _detail_csv(w, day):
    rolling = day in _rolling_closed_dates(w.ctx)
    def details():
        page, received = 1, 0
        while True:
            children = w.products("child", page, 500, day)
            if not children["items"]:
                raise InvalidEvidence("no_matching_rows")
            for item in children["items"]:
                yield {**_measure(item), "start_date": day, "end_date": day,
                       "observed_days": item["observed_days"], "days": 1,
                       "parent_asin": item["parent_asin"], "child_asin": item["child_asin"],
                       "provisional": False, "rolling_dates": [str(day)] if rolling and item["observed_days"] else []}
            received += len(children["items"])
            if received == children["total"]:
                return
            if received > children["total"]:
                raise InvalidEvidence("invalid_product_page")
            page += 1
    return _csv(w, details(), {"parent_asin": "父 ASIN", "child_asin": "子 ASIN"})


def _download(data, filename):
    return Response(data, media_type="text/csv", headers={
        **NO_STORE, "Content-Disposition": f'attachment; filename="{filename}"', "ETag": f'"{_digest(data)}"'})


@router.get("/daily/export")
def export_daily(q: Selection = Depends(_selection), report_date: str | None = None,
                 revision: str | None = Query(None, pattern="^[a-f0-9]{64}$")):
    def load(db, ctx, today):
        day = _day(report_date) if report_date is not None else ctx["closed_through"]
        if not day or not ctx["closed_through"] or day > ctx["closed_through"]:
            return _pending("date_unavailable", _identity(ctx, q), status_code=404)
        missing = _bounds(ctx, q, day, day, today, export=True)
        if missing:
            return missing
        data = _detail_csv(Window(db, ctx, q, day, day), day)
        if revision and revision != _digest(data):
            return _pending("export_changed", _identity(ctx, q), status_code=409)
        return _download(data, f"operations-{day}.csv")
    return _serve(q, load, export=True)


def _unavailable(ctx, q, **scope):
    return _pending("awaiting_rule_evidence", {**_identity(ctx, q), **scope,
                    "coverage": None, "reason": "no_release_bound_rule_evidence"})


@router.get("/overview/action-center")
def action_center(q: Selection = Depends(_selection), start_date: str | None = None,
                  end_date: str | None = None, date_preset: Preset | None = None):
    def load(db, ctx, today):
        first, last = _range(ctx, today, date_preset, start_date, end_date)
        return (_bounds(ctx, q, first, last, today)
                or _unavailable(ctx, q, start_date=first, end_date=last))
    return _serve(q, load)


@router.get("/daily/anomalies")
def anomalies(q: Selection = Depends(_selection), report_date: str | None = None):
    def load(db, ctx, today):
        day = _day(report_date) if report_date is not None else ctx["closed_through"]
        if not day:
            raise InvalidEvidence("awaiting_daily_evidence")
        return _bounds(ctx, q, day, day, today) or _unavailable(ctx, q, report_date=day)
    return _serve(q, load)
