"""Optional compact search projection for already sealed #53 groups. Default is estimate-only."""
from __future__ import annotations

import argparse
from pathlib import Path

from v6_metrics import InvalidEvidence
from v6_store import canonical, connect


MIB = 1024 ** 2
ENGINE = """current_setting('server_version_num')||':'||
            coalesce(pg_database_collation_actual_version(oid),'')"""
# A derived record is useful only while the underlying snapshot is immutable.
# Unavailable or outdated DDL must not prevent exact queries of the source.
GUARDS = """(SELECT count(*)=4 FROM pg_trigger
             WHERE (tgrelid,tgname) IN (
                 (to_regclass('v6.negative_index'),'negative_index_append'),
                 (to_regclass('v6.negative_index'),'negative_index_immutable'),
                 (to_regclass('v6.negative_seal'),'negative_seal_append'),
                 (to_regclass('v6.negative_seal'),'negative_seal_immutable'))
               AND tgenabled IN ('O','A'))"""
KEY = """s.batch_id=n.batch_id AND s.page_no=n.page_no
         AND s.profile_id=n.profile_id AND s.campaign_id=n.campaign_id
         AND s.ad_group_id IS NOT DISTINCT FROM n.ad_group_id"""


def read_engine(db):
    """Resolve optional capability once, retaining the original reader's privileges."""
    version = db.execute(f"""
        SELECT CASE WHEN {GUARDS}
           AND has_table_privilege(to_regclass('v6.negative_terms_v1'),'SELECT')
           AND has_table_privilege(to_regclass('v6.negative_snapshot'),'SELECT')
           AND has_table_privilege(to_regclass('v6.negative_index'),'SELECT')
           AND EXISTS (SELECT FROM pg_trigger WHERE tgrelid=to_regclass('v6.negative_terms_v1')
                       AND tgname='negative_terms_derive_v1' AND tgenabled IN ('O','A'))
           THEN {ENGINE} END FROM pg_database WHERE datname=current_database()""").fetchone()[0]
    return version if isinstance(version, str) and version else None


def install(db):
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended('v6:negative-search-v1',0))")
        if not db.execute("SELECT " + GUARDS).fetchone()[0]:
            raise InvalidEvidence("immutable_negative_index_required")
        db.execute(Path(__file__).with_suffix(".sql").read_text("utf8"))


def _pending(db, store, batch, limit, version):
    args = []
    join = where = ""
    if version:
        join = f"LEFT JOIN v6.negative_terms_v1 s ON {KEY} AND s.engine=%s"
        where = "AND s.batch_id IS NULL"
        args.append(version)
    args.extend([store, batch, batch, limit])
    # The limit applies before expanding arrays. Only byte counts and opaque
    # group identities leave PG, never the private terms or receipt contents.
    return db.execute(f"""
        WITH pending AS MATERIALIZED (
            SELECT n.batch_id,n.page_no,n.profile_id,n.campaign_id,n.ad_group_id,n.entries
            FROM v6.negative_index n JOIN v6.negative_coverage c USING(batch_id,profile_id)
            {join}
            WHERE c.store_id=%s AND c.state='checked' AND (%s::text IS NULL OR c.batch_id=%s)
              AND (c.campaign_id IS NULL OR c.campaign_id=n.campaign_id) {where}
            ORDER BY c.received_at DESC,n.batch_id,n.page_no,n.profile_id,n.campaign_id,n.ad_group_id
            LIMIT %s
        )
        SELECT p.batch_id,p.page_no,p.profile_id,p.campaign_id,p.ad_group_id,z.n,z.bytes
        FROM pending p CROSS JOIN LATERAL (
            SELECT count(*) AS n,coalesce(sum(octet_length(lower(x.item#>>'{{1,negative_text}}'))),0)
                   +count(*) AS bytes FROM jsonb_array_elements(p.entries) AS x(item)
        ) z""", args).fetchall()


def _write(db, parts):
    keys = [dict(batch_id=b, page_no=p, profile_id=a, campaign_id=c, ad_group_id=g)
            for b, p, a, c, g, _, _ in parts]
    return db.execute("""
        WITH inserted AS (
            INSERT INTO v6.negative_terms_v1(batch_id,page_no,profile_id,campaign_id,ad_group_id)
            SELECT * FROM jsonb_to_recordset(%s::jsonb)
                AS k(batch_id text,page_no int,profile_id text,campaign_id text,ad_group_id text)
            RETURNING entry_count,octet_length(folded_terms) AS bytes
        )
        SELECT count(*),sum(entry_count),sum(bytes) FROM inserted""", (canonical(keys),)).fetchone()


def build(db, store, *, batch=None, limit=100, budget_mib=64, apply=False):
    """One bounded transaction. A missing projection always leaves exact readback available."""
    if not store or limit < 1 or budget_mib < 1:
        raise InvalidEvidence("invalid_negative_search_request")
    with db.transaction():
        if apply:
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended('v6:negative-search-v1',0))")
        version = read_engine(db)
        if apply and not version:
            raise InvalidEvidence("negative_search_not_installed_or_not_permitted")
        parts = _pending(db, store, batch, limit, version)
        rows = sum(p[-2] for p in parts)
        size = sum(p[-1] for p in parts)
        # Use uncompressed bytes, a per-group allowance and a separate WAL/IO
        # margin. This estimate is not a measurement of the PG volume's free space.
        estimate = 4 * (size + 2048 * len(parts)) + 2 * MIB if parts else 0
        result = dict(state="estimate", installed=bool(version), parts=len(parts), rows=rows,
                      text_bytes_upper=size, planning_bytes=estimate, budget_mib=budget_mib,
                      more_possible=len(parts) == limit)
        if not apply or not parts:
            if apply:
                result["state"] = "no_pending_groups"
            return result
        if estimate > budget_mib * MIB:
            raise InvalidEvidence("negative_search_budget_exceeded")
        count, observed, written = _write(db, parts)
        if (count, observed) != (len(parts), rows) or written is None or written > size:
            raise InvalidEvidence("negative_search_count_or_size_mismatch")
        result.update(state="derived", relation_bytes=db.execute(
            "SELECT pg_total_relation_size('v6.negative_terms_v1')").fetchone()[0])
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store")
    parser.add_argument("--batch")
    parser.add_argument("--limit", type=int, default=100, help="maximum page/group fragments per transaction")
    parser.add_argument("--budget-mib", type=int, default=64, help="planning envelope for this transaction")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--install", action="store_true")
    cfg = parser.parse_args()
    if not cfg.install and not cfg.store:
        parser.error("--store is required except for --install")
    with connect() as db:
        if cfg.install:
            install(db)
            result = {"state": "installed"}
        else:
            result = build(db, cfg.store, batch=cfg.batch, limit=cfg.limit,
                           budget_mib=cfg.budget_mib, apply=cfg.apply)
    print(canonical(result))


if __name__ == "__main__":
    main()
