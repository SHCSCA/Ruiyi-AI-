"""Resolve a deployment's store and read lane. Never accept a lane from a client."""
from __future__ import annotations
import os
from v6_deployment import ENV as DEPLOYMENT_ENV, designated_store
from v6_metrics import InvalidEvidence, PT
from v6_release import head, product_scope


def enabled():
    backend = os.environ.get("RUIYI_STORAGE_BACKEND", "").strip()
    if os.environ.get(DEPLOYMENT_ENV) and backend != "v6_pg":
        raise InvalidEvidence("pg_backend_not_enabled")
    if backend not in ("","v6_pg"):
        raise InvalidEvidence("unknown_storage_backend")
    return backend == "v6_pg"


def binding(db, store=None):
    if not enabled():
        raise InvalidEvidence("pg_backend_not_enabled")
    configured=os.environ.get("RUIYI_V6_STORE","").strip()
    if not configured:
        raise InvalidEvidence("store_not_authorized")
    stage=os.environ.get("RUIYI_V6_STAGE","verified")
    designated=designated_store(db,configured,store,stage)
    if designated is not None:
        shop,sid=designated
        return dict(store_id=shop,sid=sid,scope_id=product_scope(sid),stage=stage)
    if store is not None and store!=configured:
        raise InvalidEvidence("store_not_authorized")
    if stage not in ("preview","verified") or stage=="preview" and not (
            db.info.dbname.endswith("_test") or db.info.dbname.startswith("test_")):
        raise InvalidEvidence("invalid_read_stage")
    meta=db.execute("""SELECT sid,currency_code,timezone FROM v6.dim_stores WHERE store_id=%s
                     AND status=1 AND marketplace='US' AND country_code='US'""",
                    (configured,)).fetchone()
    if not meta or meta[1:]!=("USD",PT.key):
        raise InvalidEvidence("unregistered_scope")
    return dict(store_id=configured,sid=meta[0],scope_id=product_scope(meta[0]),stage=stage)


def current(db, store=None, *, release_id=None):
    ctx=binding(db,store)
    if release_id is not None and (type(release_id) is not int or release_id<1):
        raise InvalidEvidence("invalid_release_request")
    import v6_focus
    if v6_focus.independent():
        from v6_focus_release import head as focus_head
        return focus_head(db,ctx,release_id)
    release=head(db,ctx["store_id"],ctx["scope_id"],ctx["stage"],release_id)
    if not release:
        raise InvalidEvidence("release_unavailable")
    return {**ctx,**release}
