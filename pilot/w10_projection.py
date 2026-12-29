"""One product day in the existing four-domain W5 calendar, inside the source transaction."""
from v6_release import require
from v6_store import canonical,digest
from w5_publish import _scope,DAY

DOMAINS=("product","parent","ads","xiyou")


def replace_today(ctx,scope_hash,batches):
    day=ctx["last"]
    require(ctx["closed_through"]==day-DAY and tuple(batches)==DOMAINS,"intraday_calendar")
    dates=set(batches["product"])
    require(len(dates)==366 and min(dates)==ctx["first"] and max(dates)==day and
            all(set(m)==dates for m in batches.values()),"intraday_calendar")
    require(batches["parent"][day]=="absent","intraday_parent_not_closed")
    key=digest(canonical(["w5-products/1",scope_hash,str(day),ctx["batches"][day],None]))
    require(key!=batches["product"][day],"intraday_replay")
    batches["product"][day]=key
    ctx.update(publish_days=batches["product"],ad_days=batches["ads"],rank_key=batches["xiyou"][day])
    return digest(canonical([ctx["release_id"],ctx["manifest_sha256"],scope_hash,
        [[domain,str(d),batches[domain][d]] for domain in DOMAINS for d in sorted(dates)]]))


def maps(db,ctx,prior):
    """Inherit verified dimensions verbatim. Never restage ads or ranks for a product-only observation."""
    require(prior is not None,"intraday_missing_head")
    scope_hash=_scope(db,ctx)
    store,sid,release=ctx["store_id"],ctx["sid"],prior[0]
    pinned=db.execute("""SELECT m.scope_id,m.scope_version,m.last_day,m.closed_through,m.rank_cutoff,c.catalog_id,
                m.source_release_id,m.ad_cutoff FROM w5.publish_manifest m JOIN w5.ad_catalog_release c
                  USING(store_id,sid,marketplace,release_id)
            WHERE m.head AND m.store_id=%s AND m.sid=%s AND m.marketplace='US' AND m.release_id=%s""",
            (store,sid,release)).fetchone()
    require(pinned and pinned[:4]==(ctx["scope_id"],ctx["scope_version"],ctx["last"],ctx["closed_through"])
            and pinned[6]<ctx["release_id"],"intraday_head_changed")
    ctx["rank_cutoff"],ctx["ad_catalog_id"]=pinned[4:6]
    ctx["ad_cutoff"]=pinned[7]
    mapping={k:{} for k in DOMAINS}
    for domain,d,key,original in db.execute("""SELECT domain,pacific_date,batch_id,source_batch
        FROM w5.publish_day WHERE store_id=%s AND sid=%s AND marketplace='US' AND release_id=%s""",
        (store,sid,release)):
        if domain=="product" and d!=ctx["last"]:
            require(ctx["batches"][d]==original,"closed_day_changed")
        require(d not in mapping[domain],"duplicate_publication_day")
        mapping[domain][d]=key
    signature=replace_today(ctx,scope_hash,mapping)
    return signature,mapping


def project(db,ctx):
    from w5_product_project import project as products
    from w9_catalog import pin
    # The live reader uses precomputed 7/30/365 windows. Reuse all unchanged
    # windows and derive only current-ending ones from local approved DM rows.
    result=products(db,ctx)
    require((result["days_written"],result["children"],result["parents"],result["days_reused"])
            ==(1,28,4,365),"unexpected_intraday_projection")
    pin(db,ctx["store_id"],ctx["sid"],ctx["publish_id"],ctx["ad_catalog_id"])
    return result
