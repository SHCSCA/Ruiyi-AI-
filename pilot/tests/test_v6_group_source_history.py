"""Offline SP source-history boundaries, plus a disposable rollback-only PG check."""
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest import TestCase
from unittest.mock import MagicMock, patch

from fastapi import HTTPException

import test_v6_native_group_window as base
import v6_ad_routes as ads
import v6_focus as focus
import v6_group_archive as archive
import v6_group_source_history as history
import v6_native_group_window as native
import v6_sp_group_references as references
from v6_group_compare import _blank, _side
from v6_metrics import PT, InvalidEvidence, bounds
from v6_release import days, manifest_hash
from v6_store import canonical, digest


DAY = base.PRIOR
D = timedelta(days=1)
CID, GID = base.CID, base.GID
SHOP, SID, PROFILE = base.SCOPE
PRODUCT = DAY, ads.PRODUCT, ""
KEY = DAY, CID, GID
MEMBERS = frozenset((base.CHILD, base.OTHER))
BASE = focus.MIN_RELEASE + 30
LIVE, NEXT, SECOND, NOW = (BASE+i for i in (3, 4, 6, 8))


class History(TestCase):
    """Use the actual window comparator and source-detail serialization."""
    def setUp(self):
        self.db = MagicMock()
        self.db.transaction.side_effect = nullcontext
        self.db.execute.side_effect = self.execute
        self.versions, self.refs, self.by_id, self.chain = {}, {}, {}, []
        self.bad_rows, self.bad_rosters, self.denied = set(), set(), set()
        self.members = {}
        for i,(age,hour) in enumerate([(-1,21),(0,8),(0,23),(1,0),(1,11),(2,0),(2,7),(3,11)],1):
            rid, tail = BASE+i, DAY+age*D
            at = bounds(tail)[0]+timedelta(hours=hour,minutes=23,microseconds=123456)
            start = DAY-4*D
            mapping = {d:digest(str(d)+str(i)) for d in days(start,tail)}
            scope = focus.data_scope(SID)
            self.versions[rid] = dict(store_id=SHOP,stage="preview",release_kind="focus",
                sid=SID,scope_id=scope,release_id=rid,first=start,last=tail,closed_through=tail-D,
                effective_day=start+D,legacy_release_id=1,intraday=True,published=at,
                batches=mapping,manifest_sha256=manifest_hash("preview",SHOP,scope,mapping))
            self.chain.insert(0,(rid,rid-1 if i>1 else None,tail,at))
            self.refs[rid] = {}
            for key, ref in base.refs().items():
                bid = digest(str(rid)+ref.batch_id)
                ref = replace(ref,batch_id=bid,first_received_at=at-timedelta(minutes=9),
                              received_at=at-timedelta(minutes=8),
                              reason="intraday_as_of_release" if not age else None)
                self.refs[rid][key] = ref
                self.by_id[bid] = rid
        self.ctx = self.versions[NOW]
        self.q = ads.Scope(DAY, DAY, PROFILE, CID, GID, SHOP, NOW, window=7)
        self.enterContext(patch.object(focus,"independent",return_value=True))
        self.enterContext(patch.object(archive,"bound",return_value=base.SCOPE))
        self.head = self.enterContext(patch.object(history.publication,"head",
            side_effect=lambda db,ctx,rid:self.versions[rid]))
        self.closed = self.enterContext(patch.object(history.campaigns,"require_focus_group",
                                                     side_effect=self.approve))
        self.intraday = self.enterContext(patch.object(history,"_intraday",side_effect=self.live))
        self.enterContext(patch.object(ads,"select_batches",side_effect=self.select))
        self.sources = self.enterContext(patch.object(references,"read",side_effect=self.extra))
        self.detail = self.current()
        self.q = replace(self.q,evidence_id=self.detail["evidence_id"])
        self.sources.reset_mock()
        self.db.execute.reset_mock()

    def execute(self, sql, args):
        result = MagicMock()
        if sql == history._CHAIN:
            self.assertEqual(args["day"],DAY)
            self.assertEqual(args["signature"],self.ctx["manifest_sha256"])
            result.fetchall.return_value = self.chain
            return result
        if sql == history._ROSTER:
            self.assertEqual(set(args["children"]), MEMBERS)
            self.assertEqual((args["cid"],args["gid"],args["profile"]), (CID,GID,PROFILE))
            rid = self.by_id[args["bid"]]
            result.fetchone.return_value = (2,1 if rid in self.bad_rosters else 2,True)
            return result
        self.assertIn("FULL JOIN projected",sql)
        self.assertEqual((args["cid"],args["gid"],args["profile"]), (CID,GID,PROFILE))
        output = []
        for bid, kind in zip(args["bids"],args["kinds"],strict=True):
            rid = self.by_id[bid]
            ref = self.refs[rid][DAY,ads.QUERY if kind else ads.PRODUCT,kind]
            for i in range(ref.rows):
                row = base.make(kind,i=i)
                if i:
                    row.update(impressions=0,clicks=0,cost="0.00")
                    for w in ads.WINDOWS:
                        row.update({f"sales_{w}d":"0.00",f"orders_{w}d":0,f"units_{w}d":0})
                output.append((DAY,bid,kind,1,i+1,ref.rows,ref.received_at,canonical(row),
                               rid not in self.bad_rows,*base.values(row,self.q.window)))
        return output

    def select(self, db, ctx, start, end, profile, endpoints):
        self.assertEqual((start,end,profile),(DAY,DAY,PROFILE))
        return {k:v for k,v in self.refs[ctx["release_id"]].items() if k[1] in endpoints}

    def approve(self, db, ctx, profile, cid, gid, first, last, **opts):
        rid = ctx["release_id"]
        self.assertEqual((profile,cid,gid,first,last),(PROFILE,CID,GID,DAY,DAY))
        self.assertEqual(opts,dict(ad_type="SP",campaign_wide=False,return_links=True))
        self.assertGreater(ctx["last"],DAY)
        if rid in self.denied:
            raise HTTPException(403)
        return PROFILE,self.members.get(rid,base.LINKS),{DAY:self.refs[rid][PRODUCT]}

    def live(self, db, ctx, q, day, children):
        self.assertEqual((day,q.start,q.end,q.release_id,children),(DAY,DAY,DAY,LIVE,MEMBERS))
        self.assertEqual(ctx["last"],DAY)
        if LIVE in self.denied:
            raise InvalidEvidence("unverified_group_observation")
        return self.members.get(LIVE,base.LINKS)

    def extra(self, db, ctx, q, day, links):
        rid=ctx["release_id"]
        self.assertEqual((q.release_id,q.start,q.end,q.window),(rid,DAY,DAY,self.q.window))
        self.assertIsNone(q.evidence_id)
        at = ctx["published"]-timedelta(minutes=1)
        amounts = (10,1,Decimal("1.01"),2,2,Decimal("96.50") if rid==NEXT else Decimal("0.00"))
        return dict(group=_side(day,"openapi",at,3,1,amounts),
                    keyword=_side(day,"openapi",at,2,1,amounts),
                    target=_blank("missing")),digest(str(rid))

    def current(self):
        group=native.compare(self.db,self.ctx,base.SCOPE,CID,GID,[DAY],self.q.window,base.LINKS,
                             refs=self.refs[NOW],source_day=DAY)
        headers=ads._headers(self.ctx,self.q,[],"terms",dict(window_sources=group["evidence_id"]))
        headers["window_compare_at"]=self.ctx["published"].isoformat(timespec="microseconds")
        return ads._source_detail(self.db,self.ctx,self.q,DAY,base.LINKS,headers,group)

    def read(self):
        data=history.read(self.db,self.ctx,self.q,DAY,base.LINKS,self.detail)
        self.assertEqual(set(data),{"day","current_digest","items"})
        self.assertEqual(data["day"],str(DAY))
        self.assertEqual(data["current_digest"],self.detail["detail_digest"])
        self.assertNotRegex(str(data),r"raw_payload|batch_id|child_asin|private")
        return data["items"]

    def test_last_intraday_then_first_two_closed_publications_and_exact_clocks(self):
        records=self.read()
        self.assertEqual([r["phase"] for r in records],["intraday","next_day","second_day"])
        self.assertEqual([r["release_id"] for r in records],[LIVE,NEXT,SECOND])
        self.assertEqual([call.args[1]["release_id"] for call in self.closed.call_args_list],
                         [NOW,NEXT,SECOND])
        self.intraday.assert_called_once()
        self.assertEqual(len({r["detail_digest"] for r in records}),3)
        for r in records:
            version=self.versions[r["release_id"]]
            self.assertEqual(set(r),{"phase","release_id","published_at","targeted_as_of","status",
                                     "reports","detail_digest"})
            self.assertEqual(r["status"],"ready")
            at=version["published"]
            self.assertEqual(r["published_at"],at.astimezone(PT).isoformat(timespec="microseconds"))
            self.assertEqual(r["targeted_as_of"],at.astimezone(timezone.utc).isoformat(timespec="microseconds"))
            self.assertEqual(set(r["reports"]),set(self.detail["reports"]))
            product=r["reports"]["product"]
            self.assertEqual(product["rows"],2)
            self.assertEqual(product["status"],"intraday" if r["phase"]=="intraday" else "ready")
            self.assertEqual(product["values"]["sales"],7)
            self.assertIsNone(r["reports"]["target"]["values"])
        self.assertEqual(records[1]["reports"]["keyword"]["values"]["sales"],Decimal("96.50"))

    def test_invalid_current_receipt_or_scope_cannot_open_older_reports(self):
        for bad in ({"window":14},{"campaign_id":"89"},{"group_id":"99"},{"stage":"verified"},
                    {"day":str(DAY-D)},{"release_id":NOW-1},{"evidence_id":digest("wrong")}):
            with self.subTest(bad=bad),patch.dict(self.detail,bad):
                self.assertEqual(self.read(),[])
        product=self.detail["reports"]["product"]
        for bad in ({"rows":1},{"status":"intraday"},{"source":"account"},
                    {"values":dict(product["values"],sales=Decimal(50))}):
            with self.subTest(bad=bad),patch.dict(product,bad):
                self.assertEqual(self.read(),[])
        ref=self.refs[NOW][PRODUCT]
        for bad in (replace(ref,source="extracted"),replace(ref,reason="intraday_as_of_release")):
            with patch.dict(self.refs[NOW],{PRODUCT:bad}):
                self.assertEqual(self.read(),[])
        self.bad_rosters.add(NOW)
        self.assertEqual(self.read(),[])
        self.bad_rosters.clear()
        self.denied.add(NOW)
        self.assertEqual(self.read(),[])
        self.head.assert_not_called()
        self.intraday.assert_not_called()
        self.sources.assert_not_called()

    def test_denied_intraday_and_damaged_closed_receipts_disclose_no_metadata(self):
        self.denied.add(LIVE)
        self.bad_rows.add(NEXT)
        self.refs[SECOND][PRODUCT]=replace(self.refs[SECOND][PRODUCT],source="extracted")
        self.assertEqual(self.read(),[dict(phase=p,status="unavailable") for p in history._PHASES])
        self.sources.assert_not_called()

    def test_inactive_or_unknown_siblings_block_only_the_affected_version(self):
        self.members[LIVE]={KEY:([base.CHILD],[base.CHILD])}
        self.members[NEXT]={KEY:([base.CHILD,base.OTHER,"B0ZZZZZZZZ"],[base.CHILD])}
        self.bad_rosters.add(SECOND)
        self.assertEqual(self.read(),[dict(phase=p,status="unavailable") for p in history._PHASES])
        self.sources.assert_not_called()
        self.members.clear()
        live,first,bad=self.read()
        self.assertEqual((live["release_id"],first["release_id"]),(LIVE,NEXT))
        self.assertEqual(bad,dict(phase="second_day",status="unavailable"))

    def test_fork_missing_parent_or_replaced_manifest_cannot_supply_prior_values(self):
        with patch.dict(self.versions[NEXT],manifest_sha256=digest("unrelated")):
            self.assertEqual(self.read()[1],dict(phase="next_day",status="unavailable"))
        self.chain.pop(2)
        self.assertEqual(self.read(),[])
        self.intraday.assert_called_once()

    def test_version_on_second_day_cannot_reuse_itself_or_a_future_publication(self):
        # This is the first D+2 release. No earlier D+2 sample exists.
        self.chain=[(NOW,NEXT,DAY+2*D,self.ctx["published"]),*self.chain[4:]]
        self.ctx["last"]=DAY+2*D
        self.ctx["published"]=bounds(DAY+2*D)[0]+timedelta(hours=2)
        self.detail["targeted_as_of"]=history._cutoff(self.ctx)
        self.chain[0]=(NOW,NEXT,self.ctx["last"],self.ctx["published"])
        self.refs[NOW][PRODUCT]=replace(self.refs[NOW][PRODUCT],
              first_received_at=self.ctx["published"]-timedelta(minutes=9),
              received_at=self.ctx["published"]-timedelta(minutes=8))
        self.detail["reports"]["product"]["received_at"]=self.refs[NOW][PRODUCT].received_at.astimezone(PT).isoformat(timespec="microseconds")
        self.assertEqual([r["phase"] for r in self.read()],["intraday","next_day"])


class HistoryPG(TestCase):
    def test_recursive_selector_ignores_unrelated_forks_and_includes_inactive_asins(self):
        import test_v6_product_rolling_trail_pg as rolling
        fixture=rolling.ProductRollingTrailPG()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        db=fixture.db
        before=fixture.publish(None,0,1)
        live=fixture.publish(before,0,2,child=2)
        fixture.publish(before,0,3,child=3)
        first=fixture.publish(live,1,2)
        middle=fixture.publish(first,1,3)
        second=fixture.publish(middle,2,2)
        latest=fixture.publish(second,2,3)
        chosen=history._phases(db,latest,rolling.BUSINESS)
        self.assertEqual([chosen[k][0] for k in history._PHASES],
                         [x["release_id"] for x in (live,first,second)])
        db.execute("CREATE TABLE v6.ods_record(batch_id text,raw_payload jsonb)")
        for i in (0,1):
            raw=base.make("",i=i)
            raw.update(report_date=str(rolling.BUSINESS),impressions=0,clicks=0,cost="0")
            db.execute("INSERT INTO v6.ods_record VALUES ('demo',%s::jsonb)",(canonical(raw),))
        args=dict(bid="demo",cid=CID,gid=GID,profile=PROFILE,day=str(rolling.BUSINESS),children=sorted(MEMBERS))
        self.assertEqual(db.execute(history._ROSTER,args).fetchone(),(2,2,True))
        args.update(children=[base.CHILD])
        self.assertEqual(db.execute(history._ROSTER,args).fetchone(),(2,2,False))
