"""Synthetic product receipts and a read-only projection fixture. No transport."""
from contextlib import nullcontext
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import test_v6_focus_openapi as sample
import v6_focus as focus
import v6_product_review_trail as trail
from v6_focus_recheck_rules import compare
from v6_metrics import InvalidEvidence, PERFORMANCE, PT
from v6_release import manifest_hash
from v6_store import canonical, digest


SHOP,SID,_ = SCOPE = sample.SCOPE
PARENT = sorted(focus.PARENTS)[0]
A,B = sorted(focus.members(PARENT))[:2]
RUN = datetime(2026,12,20,18,35,tzinfo=PT)
DAY = RUN.date()-timedelta(days=8)
HOUR = timedelta(hours=1)
VERSION = focus.MIN_RELEASE+20
SEED = digest("first")
CHECKED = RUN+timedelta(minutes=3)
LEDGER = ("amount","spend","ad_sales_amount","acos","tacos","roas")


def context(version,stamp,bid):
    scope=focus.data_scope(SID)
    batches={DAY:bid}
    return dict(stage="preview",release_kind="focus",store_id=SHOP,sid=SID,scope_id=scope,
                published=stamp,first=DAY,last=stamp.date(),effective_day=DAY,legacy_release_id=564,
                release_id=version,batches=batches,manifest_sha256=manifest_hash("preview",SHOP,scope,batches))


def packet(selected,changed):
    rows=[]
    for item in sample.document()["data"]["list"]:
        asin=item["asins"][0]["asin"]
        if asin not in selected:
            continue
        if asin in changed:
            item.update(amount="100",ad_sales_amount="20",spend="5.00",ads_sp_cost="5.00",ads_sp_sales="20",
                        acos="0.2500",tacos="0.0500",roas="4.00")
        rows.append(item)
    return canonical(dict(code=0,data=dict(total=len(rows),list=rows))).encode()


class ProductTrail(TestCase):
    def setUp(self):
        self.db=SimpleNamespace(info=SimpleNamespace(dbname="ruiyi"),execute=self.execute,transaction=nullcontext)
        self.enterContext(patch.object(focus,"independent",return_value=True))
        self.enterContext(patch.object(trail.calendar,"bound",return_value=SCOPE))
        self.enterContext(patch.object(trail.calendar,"_rows",side_effect=self.rows))
        self.enterContext(patch.object(trail.publication,"head",side_effect=lambda db,ctx,r:self.versions[r]))
        self.verify=self.enterContext(patch.object(trail.publication,"_verify_dates"))
        self.current=context(VERSION-1,RUN-HOUR,SEED)
        self.versions={VERSION-1:self.current}
        self.facts={SEED:trail.api.decode(SCOPE, DAY, trail.api.query(SID,DAY),packet(focus.CHILDREN,()))[1]}
        self.receipts={}
        self.steps=[]
        self.calls=[]

    def rows(self,db,ctx,day,bid):
        self.assertEqual(ctx["batches"][day],bid)
        return self.facts[bid]

    def execute(self,sql,args):
        self.calls.append(sql)
        if sql==trail._PATH:
            self.assertEqual(args["day"],DAY)
            self.assertEqual((args["cutoff"],args["release"]),(self.current["published"],self.current["release_id"]))
            return self.steps
        self.assertEqual(sql,trail._ORIGINAL)
        self.assertEqual((args[0],args[3]),(SHOP,PERFORMANCE))
        return SimpleNamespace(fetchone=lambda:self.receipts[args[1]])

    def publish(self,point,selected,changed,at=CHECKED):
        prior=self.current
        old=prior["batches"][DAY]
        when=max(prior["published"]+HOUR,at+HOUR)
        if point==-1:
            parent,child=(PARENT,None) if len(selected)>1 else (None,selected[0])
            query=trail.api.manual_query(SID,DAY,parent=parent,child=child)
            attrs=dict(day=str(DAY),job_id=digest("admin"),query=query,prior_batch_id=old,
                       kind="focus_manual_product_v1")
        else:
            attrs=trail.capture._attrs(SCOPE,DAY,prior,at,None,origin=trail.capture.OPENAPI_ORIGIN)
        raw=packet(selected,changed)
        sha=digest(raw)
        bid=digest(canonical([SHOP,trail.capture.OPENAPI_ORIGIN,PERFORMANCE,sha,attrs]))
        self.receipts[bid]=(raw,sha,attrs)
        rows=self.facts[bid]=trail.api.decode(SCOPE,DAY,trail.api.query(SID,DAY),packet(
            focus.CHILDREN,changed|{r["child_asin"] for r in self.facts[old] if r["amount"]==100}))[1]
        diff=compare(self.facts[old],rows)
        version=prior["release_id"]+1
        self.current=self.versions[version]=context(version,when,bid)
        self.steps.insert(0,trail._Step(version,version-1,when,when.date(),bid,when,prior["published"],prior["last"],
                                      old,when.date(),point,at,version-1,old,bid,diff,sha))

    def read(self,child=A):
        return trail.read(self.db,self.current,DAY,child)

    def test_automatic_reads_verified_full_roster_but_returns_one_child(self):
        self.publish(8,focus.CHILDREN,{A,B})
        data=self.read()
        self.assertEqual(data["status"],"ready")
        row,=data["items"]
        self.assertEqual(row["checkpoint"],8)
        self.assertEqual(row["run_day"],RUN.date())
        self.assertEqual((row["from_id"],row["to_id"]),(VERSION-1,VERSION))
        self.assertEqual(row["before_published_at"],RUN-HOUR)
        self.assertEqual(row["after_published_at"],self.current["published"])
        self.assertEqual(row["checked_at"],CHECKED)
        self.assertEqual(set(row["before"]),set(LEDGER))
        self.assertEqual(set(row["after"]),set(LEDGER))
        self.assertEqual([Decimal(row["after"][k]) for k in LEDGER],[100,5,20,25,5,4])
        self.assertEqual(row["before"]["acos"],"29.0100")
        self.assertEqual(row["before"]["tacos"],"20.2400")
        for item in row["fields"]:
            for side in ("before","after"):
                if item["key"] in LEDGER:
                    self.assertEqual(row[side][item["key"]], item[side])
        for private in (A,B,PARENT,SEED,digest("admin"),"job_id","raw_payload","token","source_sha256"):
            self.assertNotIn(private,str(data))

    def test_manual_prior_day_preview_then_unrelated_approval(self):
        self.publish(-1,[A],{A},at=RUN-timedelta(days=1))
        row,=self.read()["items"]
        self.assertEqual(row["checkpoint"],-1)
        self.assertLess(row["checked_at"],row["before_published_at"])
        self.assertNotEqual(row["checked_at"].date(),row["run_day"])
        self.assertEqual(self.read(B),dict(status="empty",items=[]))
        self.publish(-1,[B],{B},at=RUN+2*HOUR)
        self.assertEqual(self.read()["items"],[row])
        sibling,=self.read(B)["items"]
        self.assertEqual(sibling["from_id"],row["to_id"])
        self.assertNotIn(A,str(sibling))

    def test_family_coverage_can_be_a_match_for_one_child(self):
        self.publish(-1,sorted(focus.members(PARENT)),{B})
        same,=self.read()["items"]
        self.assertEqual(same["fields"],[])
        self.assertEqual(same["before"],same["after"])
        self.assertEqual(self.read(B)["items"][0]["after"]["spend"],"5.00")
        self.assertEqual(self.read(next(iter(focus.CHILDREN-focus.members(PARENT))))["status"],"empty")

    def test_no_change_check_after_publication_is_separate_from_replacement(self):
        self.publish(0,focus.CHILDREN,{A})
        prior=self.current
        bid=prior["batches"][DAY]
        later=prior["published"]+HOUR
        self.current=context(VERSION+1,later,bid)
        head=trail._Step(VERSION+1,VERSION,later,later.date(),bid,later,prior["published"],prior["last"],
                         bid,None,None,None,None,None,None,None,None)
        matched=self.steps[0]._replace(point=8,prior=VERSION,old=bid,changes={},later=later,
                                      checked=prior["published"]+timedelta(seconds=5),sha=digest("confirmed"))
        self.steps=[head,matched,*self.steps]
        first,second=self.read()["items"]
        self.assertEqual([first["checkpoint"],second["checkpoint"]],[8,0])
        self.assertGreater(first["checked_at"],first["after_published_at"])
        self.assertEqual(first["fields"],[])
        self.assertEqual(first["before"],second["after"])
        self.assertEqual(self.calls.count(trail._ORIGINAL),1)

    def test_no_change_in_batch_with_other_reviewed_dates(self):
        self.publish(8,focus.CHILDREN,{A})
        self.current=context(VERSION, self.current["published"], SEED)
        self.steps=[self.steps[0]._replace(bid=SEED,new=SEED,changes={})]
        row,=self.read()["items"]
        self.assertEqual((row["from_id"],row["to_id"]),(VERSION-1,VERSION))
        self.assertEqual(row["fields"],[])
        self.assertNotIn(trail._ORIGINAL,self.calls)

    def test_broken_day_chain_or_missing_accepted_edge_fails_closed(self):
        self.publish(-1,[A],{A})
        edge=self.steps[0]
        for changes in (dict(previous_at=None),dict(previous_bid=digest("other")),dict(point=60),
                        dict(prior=VERSION),dict(bid=digest("other")),dict(checked=edge.later+HOUR),
                        dict(point=None,prior=None,old=None,new=None,sha=None,changes=None)):
            with self.subTest(changes=changes):
                self.steps=[edge._replace(**changes)]
                self.assertEqual(self.read(),dict(status="unverified",items=[]))

    def test_tampered_bytes_or_projection_with_valid_looking_delta(self):
        self.publish(-1,[A],{A})
        step=self.steps[0]
        raw,sha,attrs=self.receipts[step.new]
        for entry in ((raw+b" ",sha,attrs),(raw,sha,dict(attrs,job_id=digest("other"))),None):
            self.receipts[step.new]=entry
            self.assertEqual(self.read(),dict(status="unverified",items=[]))
        self.receipts[step.new]=(raw,sha,attrs)
        single=next(r for r in self.facts[step.new] if r["child_asin"]==A)
        single["amount"]=Decimal("101")
        self.assertEqual(self.read(),dict(status="unverified",items=[]))

    def test_first_publication_without_history_and_scope_guards(self):
        self.steps=[trail._Step(VERSION-1,None,RUN-HOUR,RUN.date(),SEED,RUN-HOUR,None,None,None,
                                None,None,None,None,None,None,None,None)]
        self.assertEqual(self.read(),dict(status="empty",items=[]))
        self.verify.assert_called_once()
        self.calls.clear()
        for ctx,day,child in ((self.current,DAY,"B0ZZZZZZZZ"),(self.current,DAY,PARENT),
                              (self.current,DAY-timedelta(days=1),A),
                              (dict(self.current,manifest_sha256=digest("other")),DAY,A)):
            with self.assertRaises(InvalidEvidence):
                trail.read(self.db,ctx,day,child)
        self.assertFalse(self.calls)

    def test_rolling_day_has_no_published_review_but_requires_a_verified_day(self):
        self.current=context(VERSION,RUN-timedelta(days=6),SEED)
        self.assertEqual(self.read(),dict(status="empty",items=[]))
        self.assertFalse(self.calls)
        self.verify.side_effect=InvalidEvidence("invalid_focus_day")
        self.assertEqual(self.read(),dict(status="unverified",items=[]))
