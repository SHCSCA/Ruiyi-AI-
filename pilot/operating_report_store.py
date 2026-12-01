"""Store immutable pairs of verified ASIN and operating reports in PostgreSQL."""
import hashlib
import json

from pydantic import PrivateAttr

from asin_matrix import Matrix
from overview_evidence import OverviewEvidence
from reconcile_30d import ScopeError
from warehouse import DSN_ENV, WarehouseUnavailable, configured_store, connect, store_identity, warehouse_inputs


class PublishedMatrix(Matrix):
    _overview: OverviewEvidence = PrivateAttr()
    _publication_sha256: str = PrivateAttr()
    _lingxing_sid: int = PrivateAttr()

    @property
    def published_overview(self):
        return self._overview

    @property
    def publication_sha256(self):
        return self._publication_sha256

    @property
    def lingxing_sid(self):
        return self._lingxing_sid


def publish(dsn, spec, matrix, overview, source_sha256):
    try:
        import psycopg
    except ImportError as exc:
        raise WarehouseUnavailable("PostgreSQL 运营报表驱动未就绪") from exc

    identity = store_identity(spec)
    matrix_data = matrix.model_dump(mode="json")
    overview_data = overview.model_dump(mode="json", exclude_none=True)
    sources = json.dumps(source_sha256, sort_keys=True)
    encoded = json.dumps([matrix_data, overview_data, source_sha256], sort_keys=True, separators=(",", ":"))
    sha = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    try:
        with connect(dsn) as db, db.transaction():
            row = db.execute("""SELECT store_id FROM public.dwd_store_scope
                WHERE store_id=%s AND sid=%s AND scope_sha256=%s FOR UPDATE""", identity).fetchone()
            if row is None:
                raise ScopeError("请先在试点数仓入库同一 SID 和父子体范围")
            key, = row
            inserted = db.execute("""INSERT INTO public.dwd_operating_report_publication
                (store_id,end_date,sha256,matrix,overview,source_sha256)
                VALUES (%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb)
                ON CONFLICT (store_id,sha256) DO NOTHING RETURNING id""",
                (key, matrix.sales_end_date, sha, json.dumps(matrix_data), json.dumps(overview_data), sources)).fetchone()
            current, = db.execute("""SELECT sha256 FROM public.dwd_operating_report_publication
                WHERE store_id=%s ORDER BY end_date DESC,id DESC LIMIT 1""", (key,)).fetchone()
    except psycopg.Error as exc:
        raise WarehouseUnavailable("运营报表发布事务失败") from exc
    return {"status":"published" if inserted else "already_published", "active":sha == current, "sha256":sha}


def published_matrix(env):
    dsn = env.get(DSN_ENV)
    inputs = warehouse_inputs(env)
    if not dsn or not inputs:
        return None
    try:
        import psycopg
    except ImportError as exc:
        raise WarehouseUnavailable("PostgreSQL 运营报表驱动未就绪") from exc
    try:
        with connect(dsn) as db:
            row = db.execute("""SELECT p.matrix,p.overview,p.sha256,s.sid FROM public.dwd_operating_report_publication p
                JOIN public.dwd_store_scope s USING (store_id)
                WHERE s.store_id=%s AND s.sid=%s AND s.scope_sha256=%s
                ORDER BY p.end_date DESC,p.id DESC LIMIT 1""", configured_store(inputs)).fetchone()
        if row is None:
            return None
        matrix = PublishedMatrix.model_validate(row[0])
        matrix._overview = OverviewEvidence.model_validate(row[1])
        matrix._publication_sha256 = row[2]
        matrix._lingxing_sid = row[3]
        return matrix
    except (psycopg.Error, OSError, ValueError) as exc:
        raise WarehouseUnavailable("已发布的运营报表暂不可读") from exc
