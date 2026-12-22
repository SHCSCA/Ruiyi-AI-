"""Daily #53 selection with in-memory authorized roster and synthetic PG rows."""
from dataclasses import replace
from datetime import date, timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from fastapi import HTTPException

from lx_collect_routes import Job
from lx_contract import strict_loads
import v6_ad_routes as ads
import v6_focus as focus
import v6_focus_negative_days as subject
from v6_metrics import InvalidEvidence, bounds
from v6_release import days, manifest_hash
from v6_store import canonical, digest, scope_of


SHOP, SID, PROFILE = SCOPE = ("GOTONOVO-US", 37, "723456789123456789")
CID, GID = "910000000000011", "920000000000012"
FIRST, OLD, NEW = date(2026,12,7), date(2026,12,13), date(2026,12,20)
DAY = timedelta(days=1)
SEC = timedelta(seconds=1)
RELEASE = focus.MIN_RELEASE + 111
Q = ads.Scope(FIRST, OLD, PROFILE, CID, GID, SHOP, RELEASE)
CHILD = "B0QA000014"
FOREIGN = "B0ZZZZZZZZ"


def at(day):
    return bounds(day)[0] + timedelta(hours=3, microseconds=128)


class Rows(list):
    def __init__(self, rows):
        self.description=[SimpleNamespace(name=key) for key in rows[0]]
        super().__init__(tuple(r.values()) for r in rows)


class NegativeDays(TestCase):
    def setUp(self):
        self.enterContext(patch.object(focus,"active",return_value=True))
        self.enterContext(patch.object(focus,"independent",return_value=True))
        self.enterContext(patch.object(subject.campaign,"bound",return_value=SCOPE))
        self.enterContext(patch("v6_lingxing_pg.bound",return_value=SCOPE))
        self.proofs=self.enterContext(patch("v6_product_terms.focus_links",side_effect=self.links))
        self.blocked=set()
        self.denied_campaign=False
        self.installed=True
        first=NEW-364*DAY
        batches={d:digest("published/"+str(d)) for d in days(first,NEW)}
        self.ctx=dict(store_id=SHOP,sid=SID,stage="preview",scope_id=focus.data_scope(SID),
                      release_kind="focus",release_id=RELEASE,batches=batches,first=first,last=NEW,
                      published=at(NEW)+timedelta(hours=3))
        self.ctx["manifest_sha256"]=manifest_hash("preview",SHOP,self.ctx["scope_id"],batches)
        self.headers,self.bulks,self.pages,self.objects,self.calls=[],[],{},[],[]
        self.corrupt=False

    def links(self,db,ctx,profile,dates,opts,*,campaign_wide):
        self.assertEqual((db,ctx,profile,opts.campaign_id,opts.ad_group_id),(self,self.ctx,PROFILE,CID,GID))
        linked={(d,CID,GID):([CHILD],[CHILD]) for d in dates if d not in self.blocked
                and not (campaign_wide and self.denied_campaign)}
        return linked,{}, {}

    def bulk(self,day=OLD,role="keyword",cid=None,n=235093,offset=0,first=None,bad=False):
        stamp=at(day)+offset*SEC
        bid=digest("sealed"+str(len(self.bulks)))
        signature=Job(53,SID,str(day),PROFILE,target_type=role,campaign_id=cid).key
        self.bulks.append((role,bid,digest("bad") if bad else signature,cid,"checked" if n else "empty",
                           n,first or stamp,stamp,stamp+SEC))
        return bid

    def original(self,day=OLD,role="keyword",cid=CID,n=2,offset=0,first=None,**patches):
        stamp=at(day)+offset*SEC
        bid=digest("native"+str(len(self.headers)))
        job=Job(53,SID,str(day),PROFILE,target_type=role,campaign_id=cid)
        scope=dict(scope_of(job.path,job.filters),profile_id=PROFILE)
        row=dict(bid=bid,sig=digest(canonical(scope)),scope=scope,currency="USD",source="response",
                 state="captured" if n else "empty",start=day,end=day,at=stamp,verified=stamp+SEC,
                 total=n,n=n,count=1,valid=True,first=first or stamp)
        self.headers.append(tuple({**row,**patches}.values()))
        self.pages[bid]=[[bid,1,job.request(1000,1,0,None),n,n,stamp,n,n,True]]
        return bid

    def item(self,bid,day=OLD,gid=GID,text="shower",i=1):
        self.objects.append((gid,dict(level="group" if gid else "campaign",batch_id=bid,page_no=1,row_no=i,
            observed_at=at(day),object_id=str(80000+i),text=text,match_type="negativePhrase",
            negative_type="negativeKeyword",state="enabled")))

    def execute(self,sql,args=None):
        self.calls.append((sql,args))
        self.assertNotIn("body_gzip",sql)
        if "to_regclass" in sql:
            return SimpleNamespace(fetchone=lambda:(self.installed,))
        if sql==subject._BULK:
            self.assertEqual(args[:4],(*SCOPE,CID))
            lo,hi,cutoff,verified=args[-4:]
            return [r for r in self.bulks if lo<=r[7]<hi and r[7]<=cutoff and r[8]<=verified]
        if sql==subject._HEADS:
            self.assertEqual(args[:6],(SHOP,SID,subject._PATH,subject.campaign._VERSION,PROFILE,CID))
            lo,hi,cutoff,verified=args[-4:]
            return [r for r in self.headers if lo<=r[8]<hi and r[8]<=cutoff and (not r[9] or r[9]<=verified)]
        if sql==subject._PAGES:
            self.assertEqual(args[2],PROFILE)
            self.assertEqual({r["bid"] for r in strict_loads(args[0])},set(args[1]))
            self.assertEqual(args[1],args[3])
            return [row for bid in args[1] for row in self.pages[bid]]
        self.assertIn("WITH src AS (",sql)
        self.assertIn("observed_at>=%s AND observed_at<%s",sql)
        self.assertIn(PROFILE,args)
        self.assertIn(CID,args)
        self.assertIn(GID,args)
        self.assertIn("LIMIT %s OFFSET %s",sql)
        self.assertIn("campaign_id",sql)
        search=args[-3] if "strpos" in sql else ""
        limit,offset=args[-2:]
        filtered=[r for gid,r in self.objects if r["batch_id"] in args and
                  (gid==GID or gid is None and True in args[:-2]) and search.lower() in r["text"].lower()]
        rows=[dict(n=len(filtered),present=True,**r) for r in filtered[offset:offset+limit]]
        if rows and self.corrupt:
            rows[0]["observed_at"]=at(NEW)
        return Rows(rows or [dict(n=len(filtered),present=None)])

    def read(self,q=Q,**kwargs):
        return subject.read(self,self.ctx,q,**kwargs)

    def test_later_campaign_capture_does_not_hide_historical_store_snapshot(self):
        old=self.bulk()
        self.bulk(role="target",n=0,offset=3)
        self.item(old)
        self.item(old,gid="77",text="another group")
        self.item(old,gid=None,text="campaign scope")
        new=self.original(NEW)
        self.item(new,NEW,text="new snapshot")
        for release,published in ((RELEASE-1,at(OLD)+60*SEC),(RELEASE,at(NEW)+60*SEC)):
            self.ctx.update(release_id=release,published=published)
            out=self.read(replace(Q,release_id=release))
            self.assertEqual((out["detail_date"],out["status"],out["total"]),(str(OLD),"ready",1))
            self.assertFalse(out["historical_match_inference"])
            self.assertEqual([r["day"] for r in out["days"]],list(map(str,days(FIRST,OLD))))
            self.assertEqual([r["status"] for r in out["days"]],["missing"]*6+["ready"])
            self.assertEqual(out["evidence"][0]["source"],"bulk_store")
            self.assertEqual(out["items"][0]["text"],"shower")
            for marker in (new,"235093","batch_rows","new snapshot","another group","campaign scope"):
                self.assertNotIn(marker,str(out))
        recent=self.read(replace(Q,end=NEW))
        self.assertEqual((recent["detail_date"],recent["items"][0]["text"]),(str(NEW),"new snapshot"))
        older=self.read(replace(Q,end=NEW),detail_date=OLD)
        self.assertEqual(older["items"][0]["text"],"shower")
        missing=self.read(replace(Q,end=NEW),detail_date=OLD+DAY)
        self.assertEqual((missing["status"],missing["total"],missing["items"]),("missing",0,[]))

    def test_empty_day_is_selectable_and_does_not_borrow_an_older_hit(self):
        earlier=self.bulk(OLD-DAY,cid=CID)
        self.item(earlier,OLD-DAY)
        self.bulk(role="keyword",n=0,cid=CID)
        self.bulk(role="target",n=0,cid=CID,offset=2)
        out=self.read()
        self.assertEqual((out["detail_date"],out["status"],out["items"]),(str(OLD),"empty",[]))
        self.assertEqual(out["days"][-2]["status"],"partial")
        self.assertEqual(out["evidence"][0]["source"],"bulk_campaign")
        self.assertEqual(self.read(detail_date=OLD-DAY)["total"],1)

    def test_partial_conflicts_scope_and_overlap_do_not_resurrect_stale_content(self):
        bid=self.bulk(FIRST)
        self.item(bid,FIRST)
        self.original(FIRST,offset=2,valid=False)
        self.bulk(FIRST+DAY,role="target",cid=CID)
        self.original(FIRST+DAY,first=at(FIRST+DAY)-DAY)
        self.bulk(FIRST+2*DAY)
        self.original(FIRST+2*DAY,offset=1,first=at(FIRST+2*DAY))
        self.bulk(FIRST+3*DAY,bad=True)
        self.original(FIRST+4*DAY,offset=3)
        self.bulk(FIRST+4*DAY,role="target")
        out=self.read(detail_date=FIRST)
        self.assertEqual([r["status"] for r in out["days"]],
                         ["conflict","partial","conflict","conflict","partial","missing","missing"])
        self.assertEqual(out["days"][2]["keyword"]["reason"],"ambiguous_negative_snapshot")
        self.assertEqual(out["days"][4]["target"]["state"],"missing")
        self.assertEqual(out["days"][0]["keyword"]["received_at"],None)
        self.assertNotIn(bid,str(out))
        self.assertFalse(out["items"])

    def test_blocked_incomplete_or_mixed_pages_are_not_displayed(self):
        self.installed=False
        for mutation in (dict(valid=False),dict(state="partial"),dict(state="quarantine"),dict(source="extracted"),
                         dict(sig=digest("wrong")),dict(count=2),dict(total=5),dict(verified=None)):
            with self.subTest(mutation=mutation):
                self.headers.clear()
                bid=self.original(**mutation)
                out=self.read()
                self.assertEqual((out["status"],out["total"]),("conflict",0))
                self.assertNotIn(bid,str(out))
        self.headers.clear()
        bid=self.original(first=at(OLD)-SEC,count=2)
        first=self.pages[bid][0]
        first[3:]=[1,2,at(OLD)-SEC,1,1,True]
        second=[bid,2,dict(first[2],cursor_sha256=digest("a")),1,2,at(OLD),1,1,True]
        self.pages[bid].append(second)
        self.assertEqual(self.read()["status"],"partial")
        second[-1]=False
        self.assertEqual(self.read()["status"],"conflict")
        second[-1]=True
        second[2]["campaign_id"]=11
        self.assertEqual(self.read()["status"],"conflict")

    def test_conflicting_or_late_receipts_are_not_disclosed(self):
        bid=self.original()
        self.original()
        self.original(verified=self.ctx["published"]+DAY)
        out=self.read()
        self.assertEqual(out["status"],"conflict")
        self.assertNotIn(bid,str(out))
        self.assertIsNone(out["evidence"][0]["batch_id"])

    def test_page_pin_covers_day_scope_level_and_search_and_masks_others(self):
        bid=self.original()
        self.item(bid,text="shower "+FOREIGN)
        self.item(bid,text="Shower black",i=2)
        out=self.read(page_size=1,search="Shower")
        self.assertEqual((out["total"],out["has_more"]),(2,True))
        self.assertNotIn(FOREIGN,str(out))
        self.assertRegex(out["evidence_id"],"^[a-f0-9]{64}$")
        pinned=replace(Q,evidence_id=out["evidence_id"])
        page=dict(page=2,page_size=1,search="Shower",detail_date=OLD)
        self.assertEqual(self.read(pinned,**page)["items"][0]["text"],"Shower black")
        for changes in (dict(detail_date=FIRST),dict(include_campaign=True),dict(search="black"),dict(page_size=20)):
            with self.assertRaises(HTTPException) as exc:
                self.read(pinned,**{**page,**changes})
            self.assertEqual(exc.exception.status_code,409)
        with self.assertRaises(HTTPException):
            self.read(**page)
        with self.assertRaises(HTTPException):
            self.read(search=FOREIGN)

    def test_full_authorization_precedes_every_observation_query(self):
        for changes in (dict(profile_id="30"),dict(store_id="another"),dict(release_id=RELEASE-1)):
            with self.assertRaises(HTTPException) as exc:
                self.read(replace(Q,**changes))
            self.assertEqual(exc.exception.status_code,403)
        self.assertFalse(self.calls)
        self.blocked={OLD-DAY}
        with self.assertRaises(HTTPException) as exc:
            self.read(detail_date=OLD)
        self.assertEqual(exc.exception.status_code,403)
        self.assertFalse(self.calls)
        self.blocked.clear()
        self.denied_campaign=True
        with self.assertRaises(HTTPException):
            self.read(include_campaign=True)
        self.assertFalse(self.calls)
        with self.assertRaises(HTTPException):
            self.read(detail_date=NEW)
        with self.assertRaises(HTTPException):
            self.read(replace(Q,ad_type="SD"))
        self.assertFalse(self.calls)

    def test_parent_campaign_rows_require_second_layer_and_matching_date(self):
        bid=self.original()
        self.item(bid,gid=None)
        self.assertFalse(self.read()["items"])
        out=self.read(include_campaign=True)
        self.assertEqual((out["total"],out["items"][0]["level"]),(1,"campaign"))
        self.assertTrue(self.proofs.call_args.kwargs["campaign_wide"])
        self.corrupt=True
        with self.assertRaises(InvalidEvidence):
            self.read(include_campaign=True)

    def test_365_days_use_one_ods_validation_and_a_single_detail_query(self):
        year=replace(Q,start=NEW-364*DAY,end=NEW)
        for day in days(year.start,year.end):
            self.original(day)
            self.original(day,role="target",n=0,offset=1)
        out=self.read(year)
        self.assertEqual((len(out["days"]),out["detail_date"],out["status"]),(365,str(NEW),"ready"))
        self.assertEqual(self.proofs.call_count,1)
        self.assertEqual(sum(sql==subject._PAGES for sql,_ in self.calls),1)
        self.assertEqual(sum("WITH src AS (" in sql for sql,_ in self.calls),1)
        self.assertEqual(len(self.calls),5)
