"""PostgreSQL-only settings and release-bound ASIN directory for the v6_pg lane."""
from __future__ import annotations

import argparse
import v6_focus as focus
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import re
from types import SimpleNamespace

from fastapi import HTTPException
from pydantic import Field, PrivateAttr, TypeAdapter, computed_field

from asin_matrix import Advertising, Child, Lifecycle, Matrix, Parent
from asin_profiles import CategoryName, Profile, read_settings
from business_rules import BusinessRules, RulesConflict, RulesState, defaults
from core import StorageError
from v6_context import binding, current, enabled
from v6_metrics import InvalidEvidence, PT, instant
from v6_read import products, snapshot
from v6_store import canonical, connect

CATEGORY = TypeAdapter(CategoryName)
_ASIN = re.compile(r"[A-Z0-9]{10}")
_PROFILE = "child_asin,variant_role,target_acos,return_reserve_rate,rank_keywords,revision"
_LEGACY = {"asin_profiles": "child", "parent_categories": "parent", "cfg_business_rules": "rules"}
_PREFIX = "asin-profiles/profiles.sqlite3#"


def actor(request, *, admin=False):
    principal = getattr(request.state, "principal", None)
    roles = {"admin"} if admin else {"admin", "operator"}
    if getattr(principal, "role", None) not in roles or not getattr(principal, "username", None):
        raise HTTPException(403, "当前账号无权修改此项")
    return principal.username


def _store(store):
    return store.strip().upper() if isinstance(store, str) else store


@contextmanager
def _connection():
    try:
        with connect() as db:
            yield db
    except (RulesConflict, StorageError, InvalidEvidence):
        raise
    except Exception:
        raise StorageError("商品档案或运营规则暂不可用") from None


def install(db):
    with db.transaction():
        binding(db)
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended('v6:profile-schema',0))")
        db.execute(Path(__file__).with_suffix(".sql").read_text("utf-8"))


def _account(db, store):
    return binding(db, _store(store))["store_id"]


def _profiles(db, store, children=None):
    sql = f"SELECT {_PROFILE} FROM v6.dim_asin_profiles WHERE store_id=%s"
    args = [store]
    if focus.active():
        children = sorted(focus.CHILDREN if children is None else focus.CHILDREN.intersection(children))
    if children is not None:
        sql += " AND child_asin=ANY(%s::text[])"
        args.append(list(children))
    return {asin: (Profile(variant_role=role, target_acos=target, return_reserve_rate=reserve,
                           rank_keywords=words), revision)
            for asin, role, target, reserve, words, revision in db.execute(sql, tuple(args)).fetchall()}


def profiles(store):
    with _connection() as db:
        return {k: p for k, (p, _) in _profiles(db, _account(db, store)).items()}


def _categories(db, store):
    extra = " AND parent_asin=ANY(%s::text[])" if focus.active() else ""
    args = (store, sorted(focus.PARENTS)) if focus.active() else (store,)
    return {parent: (CATEGORY.validate_python(value) if value is not None else None, revision)
            for parent, value, revision in db.execute("""
                SELECT parent_asin,category,revision FROM v6.dim_parent_categories WHERE store_id=%s"""+extra,
                args).fetchall()}


def categories(store):
    with _connection() as db:
        return {k: v for k, (v, _) in _categories(db, _account(db, store)).items() if v is not None}


def rule_context(store):
    """Rules are store configuration and remain available before the first release."""
    try:
        with _connection() as db:
            key = _account(db, store)
            active = {v for v, _ in _categories(db, key).values() if v}
            return "ready", SimpleNamespace(store_id=key, category_return_rates={}, settlement=None,
                                            parents=[SimpleNamespace(category=v) for v in sorted(active)])
    except InvalidEvidence as exc:
        return ("store_unavailable" if str(exc) == "store_not_authorized" else "data_unavailable"), None


def _rules(db, store, rates=None):
    row = db.execute("""SELECT settings,revision,updated_at FROM v6.sys_business_rules
                        WHERE store_id=%s AND marketplace_id='US'""", (store,)).fetchone()
    if row is None:
        return RulesState(defaults(rates or {}))
    return RulesState(BusinessRules.model_validate(row[0]), row[1], row[2].isoformat())


def rules(store, rates=None):
    with _connection() as db:
        return _rules(db, _account(db, store), rates)


def _lock(db, store, who):
    if not isinstance(who, str) or not who.strip():
        raise InvalidEvidence("profile_actor_required")
    # Also serializes first inserts when no row exists for SELECT FOR UPDATE.
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("profile:" + store,))


def _owns(db, store, kind, keys, release_id):
    if focus.active() and not set(keys) <= (focus.PARENTS if kind=="parent" else focus.CHILDREN):
        raise HTTPException(403,"仅可维护四个试点父体及其已核验子体。")
    ctx = current(db, store, release_id=release_id)
    column = {"child": "child_asin", "parent": "parent_asin"}[kind]
    rows = db.execute(f"""
        SELECT DISTINCT d.{column} FROM {focus.tables(ctx).days} r
        JOIN {focus.tables(ctx).batches} b USING(store_id,scope_id,batch_id)
        JOIN {focus.tables(ctx).day_facts} d USING(store_id,scope_id,batch_id,report_date)
        WHERE r.release_id=%s AND r.store_id=%s AND r.scope_id=%s
          AND b.state='checked' AND b.verified_at IS NOT NULL AND b.sid=%s AND d.sid=b.sid
          AND b.first_day=r.report_date AND b.last_day=r.report_date
          AND d.report_date BETWEEN %s AND %s AND d.{column}=ANY(%s::text[]) AND {focus.SQL_FOCUS('d')}""",
        (ctx["release_id"], store, ctx["scope_id"], ctx["sid"], ctx["first"], ctx["last"], list(keys))).fetchall()
    if not keys or {x[0] for x in rows} != set(keys):
        raise InvalidEvidence("product_not_in_release")


def _put(db, store, kind, key, value, revision, who, *, batch=None, when=None):
    """The current record and its immutable revision share one caller-owned transaction."""
    if kind == "child":
        fields = ("variant_role", "target_acos", "return_reserve_rate", "rank_keywords")
        table, column, body = "dim_asin_profiles", "child_asin", value.model_dump()
        values = [body[k] for k in fields]
    elif kind == "parent":
        fields = ("category",)
        table, column, body = "dim_parent_categories", "parent_asin", {"category": value}
        values = [value]
    elif kind == "rules":
        fields = ("settings",)
        table, column, body = "sys_business_rules", "marketplace_id", value.model_dump(mode="json")
        values = [canonical(body)]
    else:
        raise InvalidEvidence("invalid_profile_kind")
    names = (*fields, "revision", "updated_by", "updated_at")
    placeholders = ["%s::jsonb" if field == "settings" else "%s" for field in fields]
    update = "DO NOTHING" if batch else "DO UPDATE SET " + ",".join(f"{k}=excluded.{k}" for k in names)
    row = db.execute(f"""
        INSERT INTO v6.{table}(store_id,{column},{','.join(names)})
        VALUES (%s,%s,{','.join(placeholders)},%s,%s,coalesce(%s::timestamptz,clock_timestamp()))
        ON CONFLICT(store_id,{column}) {update} RETURNING revision,updated_at""",
        (store, key, *values, revision, who, when)).fetchone()
    if not row:
        return None
    db.execute("""INSERT INTO v6.sys_profile_history
                    (store_id,kind,object_id,revision,values_json,updated_by,updated_at,source_batch)
                  VALUES (%s,%s,%s,%s,%s::jsonb,%s,%s,%s)""",
               (store, kind, key, row[0], canonical(body), who, row[1], batch))
    return row


def save_profile(store, asin, patch, who, *, release_id=None, expected=None):
    with _connection() as db, db.transaction():
        store = _account(db, store)
        _lock(db, store, who)
        _owns(db, store, "child", [asin], release_id)
        old, revision = _profiles(db, store, [asin]).get(asin, (Profile(), 0))
        if expected is not None and revision != expected:
            raise RulesConflict("单品档案已有新版本")
        new = Profile.model_validate({**old.model_dump(), **patch.model_dump(exclude_unset=True)})
        _put(db, store, "child", asin, new, revision + 1, who)
        return new, revision + 1


def save_categories(store, change, who, *, release_id=None):
    with _connection() as db, db.transaction():
        store = _account(db, store)
        _lock(db, store, who)
        parents = sorted(set(change.parent_asins))
        _owns(db, store, "parent", parents, release_id)
        existing = _categories(db, store)
        revisions = {}
        for parent in parents:
            revision = existing.get(parent, (None, 0))[1] + 1
            _put(db, store, "parent", parent, change.category, revision, who)
            revisions[parent] = revision
        return revisions


def save_rules(store, values, expected, who):
    with _connection() as db, db.transaction():
        store = _account(db, store)
        _lock(db, store, who)
        original = _rules(db, store)
        if expected is not None and expected != original.revision:
            raise RulesConflict("规则已有新版本")
        if original.revision and "ai_model_config" not in values.model_fields_set:
            values = values.model_copy(update={"ai_model_config": original.values.ai_model_config})
        revision, updated = _put(db, store, "rules", "US", values, original.revision + 1, who)
        return RulesState(values, revision, updated.isoformat())


def _legacy_value(table, payload, store):
    if payload.get("store_id") != store:
        raise InvalidEvidence("legacy_store_mismatch")
    if table == "cfg_business_rules":
        revision = payload["revision"]
        if payload["marketplace_id"] != "US" or type(revision) is not int or revision <= 0:
            raise InvalidEvidence("legacy_rule_identity")
        return "US", BusinessRules.model_validate_json(payload["settings_json"]), revision, instant(payload["updated_at"])
    field = "child_asin" if table == "asin_profiles" else "parent_asin"
    key = payload[field]
    if not isinstance(key, str) or not _ASIN.fullmatch(key):
        raise InvalidEvidence("legacy_asin_identity")
    if table == "asin_profiles":
        fields = ("variant_role", "target_acos_bp", "return_reserve_bp", "rank_keywords_json")
        value = read_settings(tuple(payload.get(k) for k in fields))
    else:
        value = CATEGORY.validate_python(payload["category"])
    return key, value, 1, None


def _verified_sources(db, batch, store, sid):
    # Only read the source inventory and the three approved settings tables.
    # No account, session, archive or other payload is needed here.
    import v6_legacy as legacy
    meta = db.execute("""SELECT mapping_version FROM v6.legacy_batch WHERE batch_id=%s
                          AND store_id=%s AND sid=%s AND verified_at IS NOT NULL""",
                      (batch, store, sid)).fetchone()
    if not meta or meta[0] != legacy.VERSION:
        raise InvalidEvidence("invalid_legacy_batch")
    records = db.execute("""
        SELECT s.source_id,s.origin,s.source_kind,s.disposition,s.descriptor::text,s.content_sha256,
               s.row_count,s.loaded_count,s.rejected_count,s.excluded_count,s.first_day,s.last_day
        FROM v6.legacy_manifest m JOIN v6.legacy_source s USING(source_id,store_id,origin)
        WHERE m.batch_id=%s AND m.store_id=%s ORDER BY s.origin""", (batch, store)).fetchall()
    receipts, selected = [], {}
    for key, origin, source, state, desc, sha, count, loaded, rejected, excluded, first, last in records:
        receipt = legacy.Receipt(origin, source, state, legacy.parse_json(desc), sha, count, loaded,
                                 rejected, excluded, str(first) if first else None, str(last) if last else None)
        if receipt.identity(store, sid) != key:
            raise InvalidEvidence("source_identity_mismatch")
        receipts.append(receipt)
        table = origin.removeprefix(_PREFIX)
        if origin.startswith(_PREFIX) and table in _LEGACY:
            if (source != "sqlite" or state not in ("loaded", "uninitialized") or
                    state == "uninitialized" and (count or table not in legacy.LAZY) or
                    count != loaded or rejected or excluded):
                raise InvalidEvidence("incomplete_legacy_profiles")
            selected[table] = (key, receipt)
    if legacy.snapshot_id(receipts, store, sid) != batch or selected.keys() != _LEGACY.keys():
        raise InvalidEvidence("legacy_manifest_mismatch")
    for table, (key, receipt) in selected.items():
        rows = db.execute("""SELECT ordinal,source_key::text,business_day,raw_payload::text,row_sha256
                             FROM v6.legacy_row WHERE source_id=%s ORDER BY ordinal""", (key,)).fetchall()
        items = []
        for index, (ordinal, row_key, day, data, sha) in enumerate(rows, 1):
            item = legacy.Item.accepted(legacy.parse_json(row_key), legacy.parse_json(data), str(day) if day else None)
            if ordinal != index or sha != item.sha:
                raise InvalidEvidence("legacy_profile_row_mismatch")
            items.append(item)
        src = legacy.Source(receipt.origin, "sqlite", receipt.descriptor, receipt.row_count,
                            disposition=receipt.disposition)
        if legacy.summarize(src, items) != receipt:
            raise InvalidEvidence("legacy_profile_digest_mismatch")
        yield table, items


def import_snapshot(db, batch, store=None):
    with db.transaction():
        ctx = binding(db, _store(store))
        store = ctx["store_id"]
        _lock(db, store, "legacy-import")
        results = {}
        for table, items in _verified_sources(db, batch, store, ctx["sid"]):
            totals = Counter(inserted=0, retained=0)
            seen = set()
            for item in items:
                key, value, revision, stamp = _legacy_value(table, item.payload, store)
                if key in seen:
                    raise InvalidEvidence("duplicate_legacy_object")
                seen.add(key)
                inserted = _put(db, store, _LEGACY[table], key, value, revision, "legacy-import",
                                batch=batch, when=stamp)
                totals["inserted" if inserted else "retained"] += 1
            results[table] = dict(totals)
        return results


class DirectoryAdvertising(Advertising):
    # The V5 presentation model rounds monetary strings to four decimals.
    # Published amounts can have finer precision and feed exported evidence.
    total_sales: str | None
    spend: str | None
    ad_sales: str | None
    direct_ad_sales: str | None
    roas: str | None = None
    ctr_pct: str | None = None
    ratio_sources: dict[str, str]
    ratio_basis: str | None = None
    reference_batch: str | None = None
    observed_days: int | None = None
    expected_days: int | None = None
    order_items: int | None = None
    volume: int | None = None
    impressions: int | None = None
    ads_sp_cost: str | None = None
    ads_sd_cost: str | None = None
    shared_ads_sb_cost: str | None = None
    shared_ads_sbv_cost: str | None = None


class DirectoryChild(Child):
    advertising: DirectoryAdvertising
    child_asin: str
    lifecycle_stage: Lifecycle | None = None
    title: str | None = None
    thumbnail_url: str | None = None
    seller_skus: list[str]
    profile_revision: int
    keywords_configured: bool
    parent_asins: list[str | None]
    assignment_history: list[dict]
    captured_at: str | None
    source_updated_at: str | None

    @computed_field
    @property
    def rank_keyword_count(self) -> int:
        # The directory omits the phrases. Explicitly cleared and never set
        # both have zero active phrases but retain different revision states.
        return len(self.rank_keywords)


class DirectoryParent(Parent):
    advertising: DirectoryAdvertising
    parent_asin: str | None
    group_key: str
    title: str | None
    category_revision: int
    children: list[DirectoryChild]
    child_count: int = 0
    thumbnail_url: str | None = None
    seller_skus: list[str] = Field(default_factory=list)


class Directory(Matrix):
    inventory_date: None = None
    scope_id: str
    release_id: int
    release_stage: str
    assignment_basis: str = "release_business_day"
    category_basis: str = "current_parent_configuration"
    parents: list[DirectoryParent]
    _mixed: dict = PrivateAttr(default_factory=dict)
    _saved: dict = PrivateAttr(default_factory=dict)
    _rule_values: BusinessRules | None = PrivateAttr(default=None)
    _rolling_day: date | None = PrivateAttr(default=None)


def _all(db, ctx, start, end, level, *, sort=None, descending=False, **filters):
    """Page through a pinned release. No store-size guess or pilot ASIN list."""
    page, seen, expected = 1, set(), None
    while True:
        result = products(db, ctx["store_id"], ctx["scope_id"], ctx["release_id"], start, end,
                          stage=ctx["stage"], level=level, page=page, page_size=500,
                          sort=sort or level + "_asin", descending=descending, **filters)
        if expected is None:
            expected = result["total"]
        if expected != result["total"]:
            raise InvalidEvidence("unstable_product_count")
        for item in result["items"]:
            if item["group_key"] in seen:
                raise InvalidEvidence("unstable_product_page")
            seen.add(item["group_key"])
            yield item
        if len(seen) == result["total"]:
            break
        if not result["items"] or len(seen) > result["total"]:
            raise InvalidEvidence("incomplete_product_page")
        page += 1


def _format(value):
    return None if value is None else str(Decimal(value).quantize(Decimal(".0001"), rounding=ROUND_HALF_UP))


def _amount(value):
    if value is None:
        return None
    whole, _, fraction = format(Decimal(value), "f").partition(".")
    return whole + "." + fraction.ljust(4, "0")


def _metrics(item):
    v, ratios = item["values"], item["display"]
    ad = dict(total_sales=_amount(v["amount"]), spend=_amount(v["spend"]), ad_sales=_amount(v["ad_sales_amount"]),
              order_items=v.get("order_items"), volume=v.get("volume"), impressions=v.get("impressions"),
              **{key: _amount(v.get(key)) for key in ("ads_sp_cost", "ads_sd_cost",
                                                       "shared_ads_sb_cost", "shared_ads_sbv_cost")},
              ad_orders=v["ad_order_quantity"], ad_units=v["ads_sales_volume_quantity"], ad_clicks=v["clicks"],
              acos_pct=_format(ratios["acos"]), tacos_pct=_format(ratios["tacos"]),
              roas=_format(ratios["roas"]), ratio_sources=item["sources"],
              ratio_basis=item.get("basis"), reference_batch=item.get("reference_batch"),
              observed_days=item.get("observed_days"), expected_days=item.get("expected_days"),
              ad_order_value=_format(v["ad_sales_amount"] / v["ad_order_quantity"] if v["ad_order_quantity"] else None),
              ctr_pct=_format(Decimal(v["clicks"])*100/v["impressions"]
                              if v.get("impressions") and v["clicks"] is not None else None),
              cpc=_format(v["spend"]/v["clicks"] if v["clicks"] else None),
              cvr_pct=_format(Decimal(v["ad_order_quantity"])*100/v["clicks"]
                              if v["clicks"] and v["ad_order_quantity"] is not None else None),
              direct_ad_sales=_amount(v["ad_direct_sales_amount"]))
    return dict(advertising=ad, fba_available=None, fba_inbound=None, dos_days=None,
                profit_ready=False, settlement_gross_profit=None)


def _child(item, saved, categories):
    profile, revision = saved.get(item["child_asin"], (Profile(), 0))
    history = []
    for span in item.get("assignment_history", []):
        code, rev = categories.get(span["parent_asin"], (None, None))
        history.append({**span, "category": code or "unclassified", "category_revision": rev})
    return DirectoryChild(
        **_metrics(item), child_asin=item["child_asin"], title=item["title"], seller_skus=item["seller_skus"],
        thumbnail_url=item["small_image_url"], captured_at=item["captured_at"],
        source_updated_at=item["source_updated_at"], parent_asins=item["parent_asins"], assignment_history=history,
        rank_keywords=profile.rank_keywords or [], keywords_configured=profile.rank_keywords is not None,
        profile_revision=revision, dos_state="pending_coverage", profit_blockers=["settlement_unavailable"])


def _parent(item, categories, members):
    key = item["parent_asin"]
    category, revision = categories.get(key, (None, 0))
    if item["assignment"] == "mixed":
        codes = {categories.get(p, (None, 0))[0] or "unclassified" for p in item["parent_asins"]}
        category = next(iter(codes)) if len(codes) == 1 else "mixed"
    return DirectoryParent(
        **_metrics(item), group_key=item["group_key"], title=item["title"], parent_asin=key, category=category,
        category_revision=revision, missing_child_dos=item.get("child_count", len(members)), children=members,
        child_count=item.get("child_count", len(members)), thumbnail_url=item.get("small_image_url"),
        seller_skus=item.get("seller_skus") or [])


def _directory(db, ctx, start, end, child_asin=None, *, page_items=None, summary_tail=()):
    store = ctx["store_id"]
    filters = {}
    if child_asin:
        # Resolve one item's family before loading related variants, never the full catalog.
        filters["child_asin"] = child_asin.upper()
        matches = list(_all(db, ctx, start, end, "child", **filters))
        if matches and matches[0]["assignment"] == "assigned":
            filters = {"parent_asin": matches[0]["parent_asin"]}
    if page_items is None:
        parents = list(_all(db, ctx, start, end, "parent", **filters))
        children = list(_all(db, ctx, start, end, "child", **filters))
    else:
        # A matching SKU selects the whole family; don't filter its revenue to a single SKU.
        parents = page_items
        ids = [p["parent_asin"] for p in parents if p["parent_asin"]]
        orphans = [p["child_asin"] for p in parents if not p["parent_asin"]]
        children = []
        if ids:
            children.extend(_all(db, ctx, start, end, "child", parent_asin=ids))
        if orphans:
            children.extend(_all(db, ctx, start, end, "child", unassigned=True, child_asin=orphans))
    saved = _profiles(db, store, [item["child_asin"] for item in children])
    categories = _categories(db, store)
    groups, moved, combined = defaultdict(list), defaultdict(list), {}
    for item in children:
        asin = item["child_asin"]
        if item["assignment"] == "mixed":
            # Detail across a move has no single owner. Group totals below use each day's relationship.
            combined[asin] = _parent(item, categories, [_child(item, saved, categories)])
            for parent in item["parent_asins"]:
                moved[parent].append(asin)
        else:
            key = "parent:" + item["parent_asin"] if item["parent_asin"] else "unassigned:" + asin
            groups[key].append(_child(item, saved, categories))
    for parent, asins in moved.items():
        for item in _all(db, ctx, start, end, "child", parent_asin=parent,
                         unassigned=parent is None, child_asin=asins):
            key = "parent:" + parent if parent else "unassigned:" + item["child_asin"]
            groups[key].append(_child(item, saved, categories))
    if set(groups) != {p["group_key"] for p in parents} or any(
            len(groups[p["group_key"]]) != p["child_count"] for p in parents):
        raise InvalidEvidence("directory_membership_mismatch")
    # A child assigned to two visible parents is rebuilt per relationship above.
    # Keep it in ASIN order even when a different page includes only one parent.
    for members in groups.values():
        members.sort(key=lambda child: child.child_asin)
    matrix = Directory(
        purpose="v5_pilot_asin_matrix", store_id=store, currency="USD", scope_id=ctx["scope_id"],
        release_id=ctx["release_id"], release_stage=ctx["stage"], sales_start_date=start, sales_end_date=end,
        settlement=None, inventory_snapshot_missing=True, advertising_basis="lingxing_published_daily",
        parents=[_parent(p, categories, groups[p["group_key"]]) for p in parents]
                + [_parent(p, categories, []) for p in summary_tail])
    matrix._mixed = combined
    matrix._saved = {asin: p for asin, (p, _) in saved.items()}
    return matrix


def _compact_directory(db, ctx, start, end, selected, flat):
    """Overview needs no child profiles. Flat results keep each ASIN's dated assignments."""
    store = ctx["store_id"]
    categories = _categories(db, store)
    saved = _profiles(db, store, [r["child_asin"] for r in selected]) if flat else {}
    parents = [_parent(r, categories, [_child(r, saved, categories)] if flat else []) for r in selected]
    matrix = Directory(purpose="v5_pilot_asin_matrix", store_id=store, currency="USD", scope_id=ctx["scope_id"],
                       release_id=ctx["release_id"], release_stage=ctx["stage"], sales_start_date=start,
                       sales_end_date=end, settlement=None, inventory_snapshot_missing=True,
                       advertising_basis="lingxing_published_daily", parents=parents)
    matrix._saved = {asin: p for asin, (p, _) in saved.items()}
    return matrix


def matrix_page(store, start, end, release_id, category, search, sort, page, size, *, with_rules=False,
                view="parent", summary_only=False, family_key=None, unassigned=False, limits=None,
                first_family=False):
    """Select families once, preserving historical title/SKU matches and SQL tie breaks.

    A null page requests all matching families, including for export and for
    alert/stage filters that need child settings before the final pagination.
    """
    with _connection() as db, snapshot(db):
        ctx = current(db, _store(store), release_id=release_id)
        if start is None and end is None:
            end = ctx["last"]
            start = max(ctx["first"], end - timedelta(days=29))
        # DOS and settlement are unavailable in the PG directory. Their only
        # ordering today is the parent key, followed by unassigned child keys.
        order = {"spend_desc":"spend", "acos_desc":"acos", "tacos_desc":"tacos",
                 "sales_desc":"amount", "roas_desc":"roas", "count_desc":"child_count",
                 "dos_asc":"parent_asin", "profit_desc":"parent_asin"}[sort]
        options = dict(category=category or "ALL", search=search, sort=order,
                       descending=order!="parent_asin")
        if limits:
            options["limits"] = limits
        if unassigned:
            options["unassigned"] = True
        if family_key:
            kind, ident = family_key.split(":", 1)
            if kind == "parent":
                options["parent_asin"] = ident
            else:
                options.update(unassigned=True, child_asin=ident)
        if page is None:
            selected = list(_all(db, ctx, start, end, view, **options))
            total = len(selected)
        else:
            listing = products(db,ctx["store_id"],ctx["scope_id"],ctx["release_id"],start,end,
                               stage=ctx["stage"],level=view,page=page,page_size=size,**options)
            selected, total = listing["items"], listing["total"]
        # Reuse the winning page and its transaction. Only the first family
        # can trigger the same scoped child read as a manual expansion.
        preload = (first_family and summary_only and view=="parent" and page is not None
                   and not family_key and bool(selected) and selected[0]["child_count"] <= 50)
        if preload:
            directory = _directory(db, ctx, start, end, page_items=selected[:1], summary_tail=selected[1:])
        elif summary_only or view=="child":
            directory = _compact_directory(db, ctx, start, end, selected, view=="child")
        else:
            directory = _directory(db, ctx, start, end, page_items=selected)
        if with_rules or preload:
            directory._rule_values = _rules(db, ctx["store_id"], directory.category_return_rates).values
        # Historical replays use their own Pacific date, not the PC's clock.
        if "local_closed_days" in ctx and ctx["stage"]=="preview":
            directory._rolling_day=ctx["published"].astimezone(PT).date()
        return directory, total


def catalog(store=None, requested=None, *, child_asin=None, release_id=None):
    focus.require_scope(child=child_asin.upper() if child_asin else None)
    try:
        with _connection() as db, snapshot(db):
            ctx = current(db, _store(store), release_id=release_id)
            first, last = ctx["first"], ctx["last"]
            start, end = requested or (max(first, last - timedelta(days=29)), last)
            if not first <= start <= end <= last:
                return "range_unavailable", SimpleNamespace(sales_start_date=first, sales_end_date=last)
            return "ready", _directory(db, ctx, start, end, child_asin=child_asin)
    except InvalidEvidence as exc:
        status = {"store_not_authorized": "store_unavailable", "release_unavailable": "awaiting_data"}
        return status.get(str(exc), "data_unavailable"), None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="创建档案历史表及父体分类表")
    load = commands.add_parser("import", help="从指定的 PG 存量快照导入，保留现有值")
    load.add_argument("--batch", required=True)
    load.add_argument("--store")
    args = parser.parse_args(argv)
    try:
        if not enabled():
            raise InvalidEvidence("pg_backend_not_enabled")
        with connect() as db:
            if args.command == "init":
                install(db)
                result = {"status": "ready"}
            else:
                result = import_snapshot(db, args.batch, args.store)
    except Exception:
        parser.exit(2, "未完成，请检查 PG 绑定、档案表、快照完整性和源记录格式。\n")
    print(canonical(result))


if __name__ == "__main__":
    main()
