"""Resolve a scoped W5 advertising cutoff independently from the immutable product clock."""
from v6_metrics import PT
from v6_release import require


def advertising(db,ctx,*,historical=False):
    """Return a separate ad context. No new evidence can leak into an old product publication."""
    published=ctx.get("product_published",ctx["published"])
    params=(ctx["store_id"],ctx["sid"],ctx["scope_id"],ctx["release_id"],
            ctx["manifest_sha256"],published,ctx["last"],ctx["closed_through"],historical)
    row=db.execute("""SELECT release_id,ad_cutoff,transaction_timestamp()
          FROM w5.publish_manifest
         WHERE store_id=%s AND sid=%s AND marketplace='US' AND scope_id=%s
           AND source_release_id=%s AND product_digest=%s AND published_at=%s
           AND last_day=%s AND closed_through=%s AND (head OR %s)
         ORDER BY release_id DESC LIMIT 1""",params).fetchone()
    if historical and (row is None or row[1]<published):
        # A pre-W5 product version has only its original observation boundary.
        return dict(ctx,published=published,product_published=published,ad_cutoff=published,ad_release_id=None)
    require(row and published<=row[1]<=row[2] and row[1].astimezone(PT).date()==ctx["last"],
            "unverified_ad_cutoff")
    return dict(ctx,product_published=published,published=row[1],ad_cutoff=row[1],ad_release_id=row[0])
