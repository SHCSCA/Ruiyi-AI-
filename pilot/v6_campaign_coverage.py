"""Read-only comparison of #48 SP campaign inventory and #53 per-campaign receipts.

A full roster only proves which campaigns were inspected. Rolling observations
do not provide a simultaneous account snapshot or historical match evidence.
"""
from collections import Counter
import argparse

from lx_collect_routes import PATHS
from v6_context import current
from v6_metrics import PT, InvalidEvidence
from v6_store import connect, canonical, digest


def summary(catalog, rows, since, cutoff):
    expected = set(catalog)
    if not expected or len(expected) != len(catalog) or any(not c or not c.isdigit() for c in catalog):
        raise InvalidEvidence("invalid_campaign_roster")
    stats = {}
    for kind in ("keyword","target"):
        seen, conflicts, outside = {}, set(), set()
        for variant, campaign, batch, state, n, start, end, verified, indexed in rows:
            if variant != kind or not (since <= start <= end <= verified <= cutoff):
                continue
            if campaign not in expected:
                outside.add(campaign)
                continue
            if campaign in seen:
                conflicts.add(campaign)
                continue
            if not ((state=="empty" and n==indexed==0) or (state=="checked" and n==indexed and n>0)):
                conflicts.add(campaign)
                continue
            seen[campaign] = (batch,n,start,end)
        valid = {c:v for c,v in seen.items() if c not in conflicts}
        counts = Counter("nonempty" if x[1] else "empty" for x in valid.values())
        missing = sorted(expected-set(valid))
        first = min((v[2] for v in valid.values()),default=None)
        last = max((v[3] for v in valid.values()),default=None)
        stats[kind] = dict(roster_complete=not missing and not outside and not conflicts,
            expected_campaigns=len(expected),confirmed_campaigns=len(valid),
            missing_or_invalid=len(missing),outside_roster=len(outside),conflicts=len(conflicts),
            nonempty=counts["nonempty"],empty=counts["empty"],rows=sum(v[1] for v in valid.values()),
            first_seen=first.astimezone(PT).isoformat(timespec="seconds") if first else None,
            last_seen=last.astimezone(PT).isoformat(timespec="seconds") if last else None,
            binding_sha256=digest(canonical({k:v[0] for k,v in sorted(valid.items())})))
    return stats


def inspect(db, ctx, *, staged=False):
    cutoff = db.execute("SELECT statement_timestamp()").fetchone()[0] if staged else ctx["published"]
    args = (ctx["store_id"],ctx["sid"])
    batches = db.execute("""SELECT DISTINCT ON (scope->>'profile_id') batch_id,
            scope->>'profile_id',received_at,received_rows FROM v6.sys_batch
            WHERE store_id=%s AND sid=%s AND endpoint=%s AND received_at<=%s AND verified_at<=%s
              AND source_kind='response' AND state='captured' AND scope->>'profile_id' IS NOT NULL
              AND scope->'filters'=jsonb_build_object('sid',scope#>'{filters,sid}')
              AND scope#>>'{filters,sid}'=sid::text AND expected_rows=received_rows AND received_rows>0
              AND issues->'blocking'='[]'::jsonb
            ORDER BY scope->>'profile_id',received_at DESC,batch_id DESC""",
            (*args,PATHS[48],cutoff,cutoff)).fetchall()
    if not batches:
        raise InvalidEvidence("no_native_sp_roster")
    result = []
    for batch,profile,received,count in batches:
        from v6_settings_reuse import sql as settings_read
        catalog = db.execute(settings_read(db,"""SELECT raw_payload->>'campaign_id',raw_payload->>'profile_id'
                                FROM v6.ods_record WHERE batch_id=%s"""),(batch,)).fetchall()
        if len(catalog)!=count or any(p!=profile for _,p in catalog):
            raise InvalidEvidence("catalog_scope_mismatch")
        rows = db.execute("""SELECT c.target_type,c.campaign_id,c.batch_id,c.state,c.received_rows,
                 c.first_received_at,c.received_at,c.verified_at,coalesce(i.count,0)
             FROM v6.negative_coverage c
             LEFT JOIN LATERAL (
                 SELECT sum(jsonb_array_length(n.entries)) AS count FROM v6.negative_index n
                 WHERE n.batch_id=c.batch_id AND n.profile_id=c.profile_id AND n.campaign_id=c.campaign_id
             ) i ON true
             WHERE c.store_id=%s AND c.sid=%s AND c.profile_id=%s AND c.campaign_id IS NOT NULL
               AND c.first_received_at>=%s AND c.verified_at<=%s""", (*args,profile,received,cutoff)).fetchall()
        result.append(dict(roster_at=received.astimezone(PT).isoformat(timespec="seconds"),
            roster_sha256=batch, variants=summary([c for c,_ in catalog],rows,received,cutoff)))
    return dict(mode="staged" if staged else "published",release=None if staged else ctx["release_id"],
                cutoff=cutoff.astimezone(PT).isoformat(timespec="seconds"), rosters=result,
                simultaneous_snapshot=False)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    g=p.add_mutually_exclusive_group()
    g.add_argument("--release-id",type=int)
    g.add_argument("--staged",action="store_true")
    a=p.parse_args()
    with connect() as db, db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        db.execute("SET LOCAL max_parallel_workers_per_gather=0")
        db.execute("SET LOCAL statement_timeout='100s'")
        output=inspect(db,current(db,release_id=a.release_id),staged=a.staged)
        print(canonical(output))
        return 0 if all(v["roster_complete"] for r in output["rosters"] for v in r["variants"].values()) else 2


if __name__=="__main__":
    raise SystemExit(main())
