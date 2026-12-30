"""Offline-only, post-publication proof projection. Never run by the web or eval role."""
from collections import defaultdict
import json
from pathlib import Path
import re

from m1_rule import STORE, DAY, PT, stamp, fingerprint


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str, allow_nan=False)


def _receipt(receipts, endpoint, day, cutoff, *, closed=False):
    """Identify the acquisition independently of its projection/catalog and replay path."""
    rows = [r for r in receipts if r.get("endpoint") == endpoint and r.get("day") == str(day)]
    if len(rows) != 1:
        return None
    row = rows[0]
    hashes = row.get("body_sha256")
    if (not isinstance(hashes, list) or not hashes
            or not all(re.fullmatch("[0-9a-f]{64}", text or "") for text in (row.get("proof"), *hashes))):
        return None
    at = stamp(row["observed_at"])
    local_day = at.astimezone(PT).date()
    if at > cutoff or (local_day <= day if closed else local_day != day):
        return None
    return at, fingerprint(STORE, endpoint, day, at, hashes)


def _head(db):
    import v6_focus as focus
    if db.info.dbname == "ruiyi":
        focus.require_private_roster()
        if not focus.independent():
            raise RuntimeError("outside_independent_pilot")
    row = db.execute("""SELECT m.sid,m.release_id,m.scope_version,m.last_day,m.closed_through,
               m.ad_cutoff,m.rank_cutoff,m.scope_id,a.catalog_id,p.data_version,transaction_timestamp(),m.source_release_id
        FROM w5.publish_manifest m JOIN w5.preference_version p USING(store_id)
        LEFT JOIN w5.ad_catalog_release a USING(store_id,sid,marketplace,release_id)
        WHERE m.store_id=%s AND m.marketplace='US' AND m.head AND m.published_at<=transaction_timestamp()""",
                     (STORE,)).fetchone()
    if not row:
        raise RuntimeError("no_published_head")
    args = dict(zip(("sid", "release", "version", "day", "closed", "cut", "rank_cut",
                     "scope_id", "catalog", "prefs", "now", "source_release"), row))
    args["store"] = STORE
    roster = dict(db.execute("""SELECT child_asin,parent_asin FROM w5.sys_scope_rule
            WHERE store_id=%(store)s AND sid=%(sid)s AND marketplace='US' AND active
              AND scope_version=%(version)s""", args))
    if (roster != {c: p for p in focus.PARENTS for c in focus.members(p)}
            or args["scope_id"] != focus.data_scope(args["sid"]) or args["cut"] > args["now"]):
        raise RuntimeError("invalid_approved_scope")
    db.execute("""SELECT set_config('w5.store',%s,true),set_config('w5.all_parents','1',true),
                  set_config('w5.release',%s,true),set_config('w5.parents',%s,true)""",
               (STORE, str(args["release"]), ",".join(sorted(set(roster.values())))))
    return args, roster


class Writer:
    def __init__(self, db, args, roster):
        self.db, self.args, self.roster = db, args, roster
        self.parents = sorted(set(roster.values()))
        self.items = []
        self.day = args["day"]
        self.closed = args["closed"]
        self.now = args["now"]
        self.version = args["version"]
        self.head = {}
        self.titles = {}
        self.targets = {}
        self.watch = {}
        self.receipts = []
        self.known = set()

    def put(self, kind, key, day, payload, *, parents=None, proof=None, at=None):
        scope = self.parents if parents is None else sorted(set(parents))
        if not scope or not set(scope) <= set(self.parents):
            raise ValueError("outside_pilot")
        # For aggregates, compare just the current immutable content before appending.
        # For timed facts, two independent receipts with equal values remain distinct.
        when = at or self.now
        body = dict(payload, _scope=self.version)
        identity = proof or fingerprint(kind, key, day, body, when)
        self.items.append((STORE, kind, key, day, when, scope, identity, _json(body), proof is not None))

    def flush(self):
        if not self.items:
            return 0
        with self.db.cursor() as cur:
            cur.executemany("""INSERT INTO alerting.source_proof
                 (store_id,kind,object_key,day,observed_at,parents,source_digest,payload)
               SELECT s,k,o,d,t,p,h,b FROM (VALUES
                 (%s::text,%s::text,%s::text,%s::date,%s::timestamptz,%s::text[],%s::text,%s::jsonb))
                 AS incoming(s,k,o,d,t,p,h,b)
               WHERE %s OR (SELECT old.payload FROM alerting.source_proof old
                     WHERE old.store_id=s AND old.kind=k AND old.object_key=o AND old.day=d
                     ORDER BY old.observed_at DESC,old.source_digest DESC LIMIT 1) IS DISTINCT FROM b
               ON CONFLICT DO NOTHING""", self.items)
            return cur.rowcount


def _settings(w):
    args, db = w.args, w.db
    row = db.execute("""SELECT revision,(settings#>>'{search_term_rules,click_waste}')::integer,
                        (settings#>>'{search_term_rules,scale_acos_max}')::numeric
                     FROM v6.sys_business_rules WHERE store_id=%s AND marketplace_id='US'""",
                     (STORE,)).fetchone()
    if row and row[1] is not None and row[2] is not None:
        w.put("settings", "rules", w.day, dict(revision=row[0], click_waste=row[1], scale_acos_max=row[2]))
    for child, target, words in db.execute("""SELECT child_asin,target_acos,rank_keywords FROM w5.profiles
                   WHERE store_id=%(store)s AND child_asin=ANY(%(children)s::text[])""",
                                         dict(args, children=sorted(w.roster))):
        w.targets[child] = target
        w.watch[child] = [s.strip().lower() for s in words or []]
    for p, title in db.execute("""SELECT f.parent_asin,f.title FROM w5.publish_day d
        JOIN w5.dm_parent_daily f USING(store_id,sid,marketplace,pacific_date,batch_id)
        WHERE d.store_id=%(store)s AND d.release_id=%(release)s AND d.domain='product'
          AND d.pacific_date=%(closed)s""", args):
        if p in w.parents:
            from w5_product_read import _protected
            w.titles[p] = _protected(title, {x for x, parent in w.roster.items() if parent == p}, {p}) or p


def _directory(w):
    args, db = w.args, w.db
    if not args["catalog"]:
        return
    catalog = db.execute("""SELECT r.evidence#>'{evidence,receipts}' FROM w5.ad_catalog_receipt r
         WHERE store_id=%(store)s AND sid=%(sid)s AND marketplace='US'
           AND scope_version=%(version)s AND catalog_id=%(catalog)s AND through_day=%(day)s
           AND verified_at<=transaction_timestamp()""", args).fetchone()
    if not catalog:
        return
    w.receipts = catalog[0] or []
    groups = defaultdict(list)
    states = defaultdict(dict)
    # A directory entry alone is insufficient permission to open a SP group timeline.
    eligible = {(c, g) for c, g in db.execute("""SELECT a.campaign_id,a.group_id FROM w5.publish_day d
           JOIN w5.dm_ad_group_daily a USING(store_id,sid,marketplace,pacific_date,batch_id)
          WHERE d.store_id=%(store)s AND d.release_id=%(release)s AND d.domain='ads'
            AND d.pacific_date=%(day)s AND cardinality(a.campaign_parents)>0""", args)}
    for cid, kind, gid, parents, children, name, state, budget, template, base in db.execute("""
        SELECT campaign_id,ad_type,group_id,parents,asins,name,state,daily_budget,template,base_budget
        FROM w5.ad_directory WHERE store_id=%(store)s AND catalog_id=%(catalog)s
          AND observed_day=%(day)s ORDER BY campaign_id,group_id""", args):
        if not parents or not set(parents) <= set(w.parents):
            raise ValueError("outside_directory")
        if any(w.roster.get(c) not in parents for c in children):
            raise ValueError("incomplete_directory")
        if gid:
            if kind == "SP":
                states[cid][gid] = dict(state=state, parents=sorted(parents), name=name or gid)
            if kind == "SP" and (cid, gid) in eligible:
                groups[cid].append(dict(id=gid, name=name or gid))
            continue
        goals = {w.targets.get(c) for c in children}
        target = next(iter(goals)) if len(goals) == 1 else None
        w.head[cid] = dict(name=name or cid, parents=sorted(parents), state=state, ad_type=kind,
                           budget=budget, target=target, template=template, base=base)
    for cid, item in w.head.items():
        if cid in groups:
            item["groups"] = groups[cid]
        if item["ad_type"] == "SP":
            if any(g["parents"] != item["parents"] for g in states[cid].values()):
                raise ValueError("group scope mismatch")
            item["group_states"] = states[cid]
    w.put("directory", "ads", w.day, dict(titles=w.titles, heads=w.head, targets=w.targets))


def _spend(w):
    spend = _receipt(w.receipts, 3, w.day, w.args["cut"])
    settings = _receipt(w.receipts, 48, w.day, w.args["cut"])
    if not spend or not settings:
        return False
    rows = {}
    # Neither group rows nor portfolio amounts contribute to the campaign numerator.
    for cid, amount, clicks, impressions, budget, state, parents in w.db.execute("""
        SELECT a.campaign_id,a.spend,a.clicks,a.impressions,c.daily_budget,c.state,c.parents
          FROM w5.ad_channel_day a JOIN w5.ad_channel_coverage k
               USING(store_id,catalog_id,ad_type,pacific_date)
          JOIN w5.ad_directory c ON c.store_id=a.store_id AND c.catalog_id=a.catalog_id
            AND c.ad_type=a.ad_type AND c.campaign_id=a.campaign_id AND c.group_id=''
          WHERE a.store_id=%(store)s AND a.catalog_id=%(catalog)s AND a.ad_type='SP'
            AND a.pacific_date=%(day)s AND c.observed_day=a.pacific_date AND k.complete
            AND a.group_id='' AND a.child_asin='' AND a.parents=c.parents
          ORDER BY a.campaign_id""", w.args):
        if (cid not in w.head or w.head[cid]["parents"] != sorted(parents)
                or any(v is None or v < 0 for v in (amount, clicks, impressions))):
            continue
        rows[cid] = [amount, clicks, impressions, budget, state, sorted(parents)]
    if not rows:
        return False
    w.put("spend", "SP", w.day, dict(rows=rows, setting_at=settings[0].isoformat(),
                                      setting_digest=settings[1]), proof=spend[1], at=spend[0])
    return True


def project(db):
    """The caller owns a capacity-fenced repeatable-read transaction."""
    args, roster = _head(db)
    # The release directory changes once per deployment, even when the source is unchanged.
    position = fingerprint("m1.1", Path(__file__).resolve().parent.name,
                           args["release"], args["prefs"], args["version"])
    if not db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended('m1:proof',0))").fetchone()[0]:
        return 0
    db.execute("SET LOCAL ROLE ruiyi_alert_project")
    if db.execute("""SELECT position FROM alerting.eval_cursor WHERE store_id=%s
                      AND kind='project'""", (STORE,)).fetchone() == (position,):
        return 0
    known = {r[0] for r in db.execute("""SELECT source_digest FROM alerting.source_proof
                WHERE store_id=%s AND kind IN ('operation','slot') AND day BETWEEN %s AND %s""",
                 (STORE, args["day"]-2*DAY, args["day"]))}
    db.execute("RESET ROLE")
    w = Writer(db, args, roster)
    w.known = known
    _settings(w)
    _directory(w)
    covered = _spend(w)
    from m1_source_daily import channel_days, rank_days, term_days
    from m1_source_schedule import project_days
    if w.head:
        channel_days(w)
    term_days(w)
    rank_days(w)
    project_days(w)
    w.put("head", "current", w.day, dict(version_tag="m1.1", covered=covered, closed=str(w.closed),
                                        directory=bool(w.head), watch=w.watch, titles=w.titles,
                                        owners={a:p for a,p in sorted(w.roster.items()) if w.watch.get(a)}))
    db.execute("SET LOCAL ROLE ruiyi_alert_project")
    count = w.flush()
    db.execute("""INSERT INTO alerting.eval_cursor(store_id,kind,position,checked_at)
       VALUES(%s,'project',%s,%s) ON CONFLICT(store_id,kind) DO UPDATE
       SET position=EXCLUDED.position,checked_at=EXCLUDED.checked_at""", (STORE, position, w.now))
    return count
