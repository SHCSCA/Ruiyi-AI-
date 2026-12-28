"""Offline inventory fixtures. Never open a production connection or fetch a report."""
from datetime import date, timedelta
import json
from unittest import TestCase
from unittest.mock import patch

from lx_collect_routes import Job, PATHS
import v6_annual_settings as settings
from v6_metrics import InvalidEvidence, PT, bounds
from v6_release import product_scope
from v6_store import canonical, digest, scope_of


SCOPE=("GOTONOVO-US",77,"786231662233")
SHOP,SID,PROFILE=SCOPE
DAY=timedelta(days=1)
FIRST=date(2026,11,1)
START,END=bounds(FIRST)
SEEN=END-timedelta(minutes=15)
NOW=END+DAY
CTX=dict(store_id=SHOP,sid=SID,scope_id=product_scope(SID),stage="preview",
         first=FIRST,last=FIRST+DAY,published=NOW-timedelta(minutes=5))


def batch(ep=48,*,stamp=SEEN,bid="one",variant="",extra=None,version="v3",profile=PROFILE,
          detected=None,state="captured",pages=1,n=1,verified=True,kind="response"):
    filters=dict(sid=SID,**({"target_type":variant} if variant else {}))
    filters.update(extra or {})
    doc=scope_of(PATHS[ep],filters)
    if profile:
        doc["profile_id"]=profile
    return (PATHS[ep],bid,doc,digest(canonical(doc)),detected,stamp,version,kind,state,pages,n,n,verified)


def page(bid="one",*,stamp=SEEN,variant="",n=1,actual=None,no=1,total=None,valid=True,extra=None):
    q=dict(sid=SID,offset=no-1)
    if variant:
        q.update(target_type=variant)
    q.update(extra or {})
    actual=n if actual is None else actual
    return (bid,no,q,n,n if total is None else total,actual,actual,valid,stamp)


def negative(variant="keyword",*,campaign=None,n=1,first=SEEN,last=SEEN,prior=None,
             indexed=None,valid=True):
    signature=Job(53,SID,str(FIRST),PROFILE,target_type=variant,campaign_id=campaign).key
    return (variant,signature,campaign,"checked" if n else "empty",n,
            first,last,last,prior,n if indexed is None else indexed,valid)


class Rows(list):
    def fetchone(self):
        return self[0]


class DB:
    def __init__(self,batches=(),pages=(),negatives=(),flags=(True,True,True)):
        self.flags=flags
        self.batches=batches
        self.pages=pages
        self.negatives=negatives
        self.queries=[]
        self.chosen=[]

    def execute(self,sql,args=()):
        self.queries.append((sql,args))
        if sql==settings._GUARD:
            return Rows([self.flags])
        if sql==settings._BATCHES:
            assert args[1:5]==(SHOP,SID,CTX["published"],CTX["published"])
            assert args[-1]==PROFILE and args[-3]<args[-2]
            return Rows(b for b in self.batches if args[-3]<=b[5]<args[-2] and b[5]<=args[3])
        if sql==settings._PAGES:
            self.chosen=args[1]
            assert args[2]==PROFILE
            return Rows(p for p in self.pages if p[0] in args[1])
        if sql==settings._BULK:
            assert args[:3]==SCOPE and args[5:]==(CTX["published"],)*2
            return Rows(self.negatives)
        raise AssertionError("unexpected SQL")


class AnnualSettings(TestCase):
    def setUp(self):
        self.enterContext(patch.object(settings,"bound",return_value=SCOPE))

    def read(self,db,first=FIRST,last=FIRST,ctx=CTX):
        data=settings.calendar(db,ctx,SCOPE,first,last,NOW)
        self.assertEqual(data["day_count"],(last-first).days+1)
        self.assertEqual(len(data["feeds"]),14)
        return {f["key"]:[r["state"] for r in f["days"]] for f in data["feeds"]}

    def test_all_configuration_paths_one_set_query_for_year_and_no_profile_in_result(self):
        rows=[]
        pages=[]
        for ep,variant in settings._LABELS:
            key=f"{ep}_{variant}"
            rows.append(batch(ep,variant=variant,bid=key))
            pages.append(page(key,variant=variant))
        db=DB(rows,pages)
        first=FIRST-363*DAY
        data=settings.calendar(db,dict(CTX,first=first),SCOPE,first,FIRST+DAY,NOW)
        self.assertEqual((data["day_count"],len(db.queries)),(365,4))
        self.assertEqual([f["key"] for f in data["feeds"]],
                         ["sp_48","sp_49","sp_50","sp_53_keyword","sp_53_target",
                          "sb_54","sb_55","sb_57","sb_58","sb_59","sd_60","sd_61","sd_62","sd_64"])
        for feed in data["feeds"]:
            self.assertEqual(len(feed["days"]),365)
            self.assertEqual(feed["days"][1],dict(day=FIRST,state="captured"))
            self.assertEqual(sum(row["state"]=="missing" for row in feed["days"]),364)
        self.assertNotIn(PROFILE,json.dumps(data,default=str))
        for sql,args in db.queries:
            self.assertEqual(sql.count("%s"),len(args))
            self.assertNotRegex(sql.lower(),r"\b(insert|update|delete|alter|drop|create|grant|body_gzip|bulk_page)\b")

    def test_fall_back_day_and_observations_do_not_cross_calendar_boundaries(self):
        self.assertGreater(SEEN-START,DAY)
        db=DB([batch(),batch(55,bid="group",stamp=END)],
              [page(),page("group",stamp=END)])
        feeds=self.read(db,FIRST-DAY,FIRST+2*DAY)
        self.assertEqual(feeds["sp_48"],["outside","missing","captured","outside"])
        self.assertEqual(feeds["sb_55"],["outside","captured","missing","outside"])
        self.assertEqual(db.queries[1][1][-3:-1],(START,bounds(FIRST+DAY)[1]))

    def test_rank_before_validation_no_revival_of_the_earlier_batch(self):
        older=batch(stamp=START)
        for current,state in ((batch(bid="winner",state="empty",n=0),"empty"),
                              (batch(bid="winner",state="partial"),"partial"),
                              (batch(bid="winner",kind="extracted"),"extracted_only"),
                              (batch(bid="winner",verified=False),"conflict"),
                              (batch(bid="winner",state="quarantine"),"conflict")):
            with self.subTest(state=state):
                db=DB([older,current],[page("winner",n=current[11]),page(stamp=START)])
                self.assertEqual(self.read(db)["sp_48"],[state])
                self.assertNotIn("one",db.chosen)
        for newer in (batch(bid="tie"),(*batch(bid="tie")[:3],"0"*64,*batch()[4:])):
            self.assertEqual(self.read(DB([batch(),newer],[page()]))["sp_48"],["conflict"])
        db=DB([batch(version="v1"),batch(bid="new",version="v2")],[page("new")])
        self.assertEqual(self.read(db)["sp_48"],["captured"])
        self.assertEqual(db.chosen,["new"])

    def test_missing_rows_mixed_profile_and_bad_page_scope_do_not_qualify(self):
        for records,state in (([],"conflict"),([page(actual=0)],"unprojected"),
                              ([page(valid=False)],"conflict"),([page(extra=dict(sid=81))],"conflict"),
                              ([page(stamp=START)],"conflict")):
            self.assertEqual(self.read(DB([batch()],records))["sp_48"],[state])
        for claims,state in ((dict(profile="11"),"missing"),(dict(profile=None),"missing"),
                             (dict(profile=None,detected=PROFILE),"captured"),
                             (dict(extra={"state":"enabled"}),"partial")):
            self.assertEqual(self.read(DB([batch(**claims)],[page()]))["sp_48"],[state])
        self.assertEqual(self.read(DB([batch(profile=None,state="empty",n=0)],[page(n=0)]))["sp_48"],["missing"])

    def test_cross_day_page_chain_is_partial_not_two_daily_snapshots(self):
        db=DB([batch(pages=2,n=2,stamp=END)],[page(stamp=SEEN,total=2),page(stamp=END,no=2,total=2)])
        self.assertEqual(self.read(db,FIRST,FIRST+DAY)["sp_48"],["partial","missing"])
        db=DB([batch(pages=2,n=2)],[page(total=2),page(stamp=START,no=2,total=2)])
        self.assertEqual(self.read(db)["sp_48"],["conflict"])

    def test_unrecognized_scope_cannot_claim_profile_wide_coverage_even_with_valid_hash(self):
        raw=list(batch())
        raw[2]["campaign_ids"]=[123]
        raw[3]=digest(canonical(raw[2]))
        self.assertEqual(self.read(DB([tuple(raw)],[page()]))["sp_48"],["conflict"])

    def test_negative_fragments_are_never_summed_into_whole_profile(self):
        parts=[negative(campaign="100"),negative(campaign="101",n=0)]
        base=self.read(DB(negatives=parts))
        self.assertEqual(base["sp_53_keyword"],["partial"])
        self.assertEqual(base["sp_53_target"],["missing"])
        for n,state in ((0,"empty"),(1,"captured")):
            db=DB(negatives=[*parts,negative(n=n),negative("target",indexed=0)])
            result=self.read(db)
            self.assertEqual(result["sp_53_keyword"],[state])
            self.assertEqual(result["sp_53_target"],["unprojected"])
        self.assertEqual(self.read(DB(negatives=[negative(valid=False)]))["sp_53_keyword"],["conflict"])
        self.assertEqual(self.read(DB(negatives=[negative(prior=SEEN)]))["sp_53_keyword"],["conflict"])
        self.assertEqual(self.read(DB(negatives=[negative(first=START-DAY)]))["sp_53_keyword"],["partial"])

    def test_competing_bulk_and_native_negative_rosters_observe_overlap_and_empty_rules(self):
        for t,expected in ((START,"captured"),(SEEN,"conflict"),(SEEN+timedelta(seconds=1),"empty")):
            raw=batch(53,variant="keyword")
            db=DB([raw],[page(variant="keyword")],[negative(n=0,first=t,last=t)])
            self.assertEqual(self.read(db)["sp_53_keyword"],[expected])
        db=DB([batch(53,variant="target",extra={"campaign_id":122})])
        self.assertEqual(self.read(db)["sp_53_target"],["partial"])

    def test_binding_cutoff_snapshot_and_window(self):
        for ctx in (dict(CTX,stage="verified"),dict(CTX,sid=2),dict(CTX,published=NOW+DAY)):
            with self.assertRaises(InvalidEvidence):
                self.read(DB(),ctx=ctx)
        for last in (FIRST-DAY,FIRST+365*DAY):
            with self.assertRaises(InvalidEvidence):
                self.read(DB(),last=last)
        with self.assertRaisesRegex(InvalidEvidence,"snapshot"):
            self.read(DB(flags=(False,True,True)))
        db=DB(flags=(True,False,False))
        self.assertEqual(self.read(db)["sp_53_target"],["missing"])
        self.assertFalse(any(sql==settings._BULK for sql,_ in db.queries))
