"""Finite group recovery over a synthetic ledger. Never instantiate real transports."""
from contextlib import contextmanager,nullcontext,redirect_stdout
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from io import StringIO
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock,patch

from psycopg.pq import TransactionStatus

from test_v6_group_archive import (Ledger,SHOP,SID,PROFILE,SCOPE,DAY,CID,GID,CHILD,OTHER,NOW,
                                   RID,ad,make,sample,products)
import v6_focus_capture as host
import v6_group_job as job
from v6_ad_routes import Batch
from v6_metrics import InvalidEvidence,PT,bounds
from v6_store import canonical,digest


DELTA=timedelta(days=1)
TODAY=NOW.astimezone(PT).date()
FIRST,LAST=DAY-3*DELTA,TODAY-3*DELTA
DATES=job.days(FIRST,LAST)
PRIVATE="private_fixture_access_token_123"


class JobDB(Ledger):
    def __init__(self):
        super().__init__()
        self.holds={}
        self.clicked={}
        self.queries_by_source=[]
        self.unlock=True

    @contextmanager
    def transaction(self):
        before=self.info.transaction_status
        self.info.transaction_status=TransactionStatus.INTRANS
        holds=self.holds.copy()
        try:
            with super().transaction():
                yield
        except BaseException:
            self.holds=holds
            raise
        finally:
            self.info.transaction_status=before

    def execute(self,sql,args=None):
        if "pg_advisory_unlock" in sql and not self.unlock:
            return SimpleNamespace(fetchone=lambda:(False,))
        if "SELECT DISTINCT campaign_id" in sql:
            assert "clicks>0" in sql and "ad_type='SP'" in sql and args[-1]==sorted(job.focus.CHILDREN)
            if "v6.dwd_ad_product_daily" in sql:
                assert args[:3]==SCOPE and "source_report='SP_PRODUCT_AD'" in sql and "scope_id=%s" in sql
                batch=args[4]
            else:
                assert "lx_source.product_day_item" in sql and args[0]==SHOP
                batch=args[1]
            self.queries_by_source.append(batch)
            return self.clicked.get(batch,[])
        if "INSERT INTO lx_source.focus_group_hold" in sql:
            assert self.info.transaction_status==TransactionStatus.INTRANS and args[:3]==SCOPE
            key=args[3:7]
            created=key not in self.holds
            self.holds.setdefault(key,args[-1])
            return SimpleNamespace(fetchone=lambda:args if created else None)
        if "FROM lx_source.focus_group_hold" in sql:
            assert args[:3]==SCOPE
            return SimpleNamespace(fetchall=lambda:[(*k,v) for k,v in self.holds.items() if args[3]<=k[0]<=args[4]])
        return super().execute(sql,args)


class GroupJob(TestCase):
    def setUp(self):
        self.db=JobDB()
        self.ctx=dict(store_id=SHOP,sid=SID,release_kind="focus",stage="preview",release_id=RID,
                      first=FIRST,last=TODAY,closed_through=TODAY-DELTA,scope_id=job.focus.data_scope(SID),
                      batches={day:digest(str(day)) for day in job.days(FIRST,TODAY)})
        self.members={(d,c):p for d in DATES for p in job.focus.PARENTS for c in job.focus.members(p)}
        self.prices={k:(self.ctx["batches"][k[0]],bounds(k[0])[1],Decimal(0)) for k in self.members}
        self.refs={(d,job.PRODUCT,""):Batch(d,job.PRODUCT,"") for d in DATES}
        self.account={}
        self.words={}
        self.links={}
        self.messages=[]
        self.pause=Mock()
        self.enterContext(patch.object(host,"os",SimpleNamespace(name="posix")))
        self.enterContext(patch.object(job.focus,"independent",return_value=True))
        self.enterContext(patch.object(job.focus,"enable"))
        self.enterContext(patch.object(job.archive,"bound",return_value=SCOPE))
        self.enterContext(patch.object(products,"bound",return_value=SCOPE))
        self.enterContext(patch.object(job.hold,"_scope",return_value=SCOPE))
        self.current=self.enterContext(patch.object(job,"current",return_value=self.ctx))
        self.target=self.enterContext(patch.object(job,"_members",return_value=(self.members,self.prices)))
        self.enterContext(patch.object(job,"_selected",return_value=self.account))
        self.enterContext(patch.object(job,"_period",return_value=self.words))
        self.enterContext(patch.object(job,"select_batches",return_value=self.refs))
        self.prove=self.enterContext(patch.object(job,"focus_links",side_effect=self.linked))
        self.quiet=self.enterContext(patch.object(job,"_available"))
        self.reader=self.enterContext(patch.object(job,"Reader"))
        self.enterContext(patch("v6_history_requests._transport",side_effect=lambda *a:a[-1]()))
        self.capture=self.enterContext(patch.object(job,"capture",side_effect=self.collected))
        self.connection=self.enterContext(patch.object(job,"host_connection",return_value=nullcontext(self.db)))

    def linked(self,db,ctx,profile,dates,options):
        day,=dates
        self.assertEqual((profile,options.ad_type,options.profile_id),(PROFILE,"SP",PROFILE))
        ref=self.refs[day,job.PRODUCT,""]
        return self.links.get(day,{}),{day:ref},{day:self.account[day]} if day in self.account else {}

    def seed(self,d=DAY,child=CHILD,groups=(GID,),clicks=2):
        rows=[dict(ad(i,child,g),report_date=str(d),clicks=clicks) for i,g in enumerate(groups,1)]
        doc=json.loads(make(rows)[0])
        doc["data"]["data"][0]["clicks"]=clicks*len(rows)
        body=canonical(doc).encode()
        query=products.source.parameters(PROFILE,d,1,child)
        cost=Decimal("1.23")*len(rows)
        pages,_=products.source.replay(SCOPE,d,[(NOW,query,body)],child,cost)
        batch,at,_=self.prices[d,child]
        self.prices[d,child]=(batch,at,cost)
        meta,=products._attributes(SCOPE,d,self.members[d,child],child,batch,pages)
        products.receipt(self.db,SHOP,"lingxing-mcp",job.archive.AD_PRODUCT,NOW,body,meta)

    def saved(self):
        packets=[(NOW,job.archive.words.parameters(PROFILE,DAY,i,CID,GID),body)
                 for i,(body,_) in enumerate(sample(201),1)]
        pages,_=job.archive.words.replay(SCOPE,DAY,packets,CID,GID)
        return job.archive.persist(self.db,self.ctx,job.archive.WORDS,(DAY,CID,GID),pages)

    def collected(self,db,release,d,cid,gid,child,*,reader,pause):
        self.assertTrue(db.active)
        self.assertEqual(release,RID)
        self.assertIs(reader,self.reader.return_value)
        return dict(day=str(d),campaign=cid,group=gid,term_rows=2,proof=(digest(PRIVATE),),
                    created=True,raw=PRIVATE)

    def run_pass(self,write=True):
        return job.run(self.db,RID,write=write,pause=self.pause,emit=self.messages.append)

    def test_scoped_days_positive_clicks_multiple_ads_and_children_become_one_group(self):
        self.seed(DAY,CHILD,(GID,GID,"90"))
        self.seed(DAY,OTHER,(GID,))
        self.seed(LAST,OTHER)
        self.seed(FIRST,CHILD,clicks=0)
        self.seed(FIRST+DELTA,OTHER)
        self.words[FIRST+DELTA]=("account-words",)
        scope,today,pending,info,batches=job.plan(self.db,RID)
        self.assertEqual((scope,today,batches),(SCOPE,TODAY,self.ctx["batches"]))
        self.assertEqual((info["first"],info["last"],info["supported_days"]),(str(FIRST),str(LAST),2))
        self.assertEqual(pending,[(LAST,CID,GID,OTHER),(DAY,CID,GID,min(CHILD,OTHER)),(DAY,CID,"90",CHILD)])
        self.assertEqual(self.run_pass(False)["status"],"planned")
        self.reader.assert_not_called()
        self.capture.assert_not_called()
        self.assertFalse(self.db.active)

    def test_existing_verified_pages_and_reasons_are_not_queried_again(self):
        self.seed(groups=(GID,"91","92","93","94"))
        self.saved()
        for index,reason in enumerate(sorted(job.hold.REASONS),91):
            self.db.holds[DAY,CID,str(index),self.ctx["batches"][DAY]]=reason
        self.db.holds[DAY,CID,"94",digest("other batch")]="empty_group_words"
        info=self.run_pass(False)
        self.assertEqual(info["already"],{"saved":1,**dict.fromkeys(job.hold.REASONS,1)})
        self.assertEqual(info["pending"],1)
        result=self.run_pass()
        self.assertEqual(result["created"],1)
        self.assertEqual(self.capture.call_args.args[2:],(DAY,CID,"94",CHILD))

    def test_truncated_archive_stops_instead_of_counting_as_already_complete(self):
        self.seed()
        ids=self.saved()
        del self.db.ledger[ids[-1]]
        with self.assertRaises(InvalidEvidence):
            self.run_pass()
        self.reader.assert_not_called()
        self.assertFalse(self.db.holds)
        self.assertFalse(self.db.active)

    def test_account_rosters_must_be_qualified_clicked_and_uncovered(self):
        native=digest("native")
        common=digest("mcp")
        self.refs[FIRST,job.PRODUCT,""]=Batch(FIRST,job.PRODUCT,"","captured",native,"scope",source="response")
        self.account[DAY]=dict(capture_id=common,row_count=8)
        for day,batch in ((FIRST,native),(DAY,common)):
            self.links[day]={(day,CID,GID):([CHILD,OTHER],[CHILD]),(day,CID,"99"):([CHILD],[CHILD])}
            self.db.clicked[batch]=[(CID,GID,CHILD),(CID,GID,CHILD),(CID,"99",OTHER),(CID,"100",CHILD)]
        self.account[LAST]=dict(pending=True,row_count=2)
        self.account[FIRST+DELTA]=dict(row_count=0)
        self.words[FIRST+DELTA]=("already covered",)
        self.seed(FIRST,CHILD,("65",))
        self.seed(DAY,CHILD,("66",))
        self.seed(LAST)
        pending=job.plan(self.db,RID)[2]
        self.assertEqual(pending,[(DAY,CID,GID,None),(FIRST,CID,GID,None)])
        self.assertCountEqual(self.db.queries_by_source,[native,common])
        self.assertNotIn([FIRST+DELTA],[c.args[3] for c in self.prove.call_args_list])
        self.assertFalse(self.db.holds)

    def test_unknown_source_and_conflicts_never_fall_back_to_the_child_query(self):
        for day in DATES:
            self.seed(day)
        for day,status in zip(DATES,("conflict","unprojected","intraday_only","empty","missing"),strict=True):
            self.refs[day,job.PRODUCT,""]=replace(self.refs[day,job.PRODUCT,""],state=status,
                reason="empty_profile_unproven" if status=="missing" else None)
        self.assertEqual(self.run_pass()["status"],"no_candidates")
        self.capture.assert_not_called()
        self.reader.assert_not_called()

    def test_seed_conflict_missing_products_and_mismatched_controls_are_fatal(self):
        self.seed()
        d,child=DAY,CHILD
        batch,at,_=self.prices[d,child]
        self.prices[d,child]=(batch,at,Decimal(999))
        with self.assertRaisesRegex(InvalidEvidence,"group_control_mismatch"):
            self.run_pass()
        self.members.pop((DAY,CHILD))
        with self.assertRaisesRegex(InvalidEvidence,"missing_group_archive_members"):
            self.run_pass()
        target={(DAY,CHILD):([(NOW,{},b"",[("SP",CID,GID,"1",CHILD,None,None,None,None,1,1)])],{},[])}
        with self.assertRaisesRegex(InvalidEvidence,"duplicate_group_candidate"):
            job._queue(target,{}, {},self.ctx["batches"],{(DAY,CID,GID)})
        self.reader.assert_not_called()
        self.assertFalse(self.db.active)

    def test_only_fixed_business_rejections_are_held_then_continue_without_amounts(self):
        self.seed(groups=("11","12","13","14"))
        reasons=sorted(job.hold.REASONS)
        outcome=self.collected
        def collect(*args,**kwargs):
            if args[4]!="14":
                raise InvalidEvidence(reasons[int(args[4])-11])
            return outcome(*args,**kwargs)
        self.capture.side_effect=collect
        result=self.run_pass()
        self.assertEqual(result,dict(status="pass_finished",processed=4,created=1,held=3,term_rows=2,
                                     remaining=0,reasons=dict.fromkeys(reasons,1)))
        self.assertEqual(set(self.db.holds.values()),set(reasons))
        self.assertEqual([m["status"] for m in self.messages],["started","collecting"])
        self.assertEqual(self.pause.call_count,3)
        self.assertEqual(self.quiet.call_count,4)
        self.reader.assert_called_once()
        self.assertFalse(self.db.active)
        self.assertEqual(self.run_pass(False)["pending"],1)
        for token in (CHILD,PROFILE,PRIVATE,digest(PRIVATE)):
            self.assertNotIn(token,str([self.messages,result]))

    def test_other_failures_and_untrusted_exception_classes_stop_before_second_group(self):
        self.seed(groups=("11","12"))
        for error in (InvalidEvidence("mcp_http_rejected"),InvalidEvidence("mcp_query_rejected"),
                      InvalidEvidence("group_scope_mismatch"),
                      InvalidEvidence("group_recovery_busy"),InvalidEvidence("history_near_capacity"),
                      InvalidEvidence("missing_product_measure_detail"),PermissionError("empty_group_words"),
                      RuntimeError(PRIVATE)):
            self.capture.reset_mock()
            self.capture.side_effect=error
            with self.assertRaises(type(error)):
                self.run_pass()
            self.capture.assert_called_once()
            self.assertFalse(self.db.active)
            self.assertFalse(self.db.holds)
            self.assertNotIn(PRIVATE,str(self.messages))
        self.pause.assert_not_called()

    def test_transient_errors_are_bounded_and_do_not_advance_group_or_hold(self):
        self.seed(groups=("11","12"))
        for reason in ("mcp_tool_unavailable","mcp_connection_failed"):
            self.capture.reset_mock()
            self.pause.reset_mock()
            self.capture.side_effect=InvalidEvidence(reason)
            with self.assertRaisesRegex(InvalidEvidence,reason):
                self.run_pass()
            self.assertEqual(self.capture.call_count,3)
            self.assertEqual(len(set(x.args[3:5] for x in self.capture.call_args_list)),1)
            self.assertEqual([c.args[0] for c in self.pause.call_args_list],[45,180])
            self.assertFalse(self.db.active)
            self.assertFalse(self.db.holds)

    def test_write_lock_host_authorization_and_priority_gates_precede_network(self):
        self.seed()
        for write in (1,"yes",None):
            with self.assertRaises(InvalidEvidence):
                self.run_pass(write)
        self.db.blocked=True
        with self.assertRaisesRegex(InvalidEvidence,"group_pass_busy"):
            self.run_pass()
        self.db.blocked=False
        self.db.allowed=False
        with self.assertRaisesRegex(InvalidEvidence,"not_focus_host_session"):
            self.run_pass()
        self.db.allowed=True
        for change in (dict(stage="verified"),dict(sid=SID+1),dict(release_id=RID+1),
                       dict(scope_id=digest("wrong")),dict(release_kind="archive"),
                       dict(first=TODAY-DELTA)):
            with patch.dict(self.ctx,change),self.assertRaises(InvalidEvidence):
                self.run_pass()
            self.assertFalse(self.db.active)
        self.quiet.side_effect=InvalidEvidence("business_day_changed")
        with self.assertRaisesRegex(InvalidEvidence,"business_day_changed"):
            self.run_pass()
        self.reader.assert_not_called()
        self.capture.assert_not_called()
        self.assertFalse(self.db.active)

    def test_hold_requires_unchanged_product_and_successful_transaction_readback(self):
        self.seed()
        self.capture.side_effect=InvalidEvidence("missing_product_measure")
        changed=dict(self.ctx,batches={DAY:digest("new version")})
        self.current.side_effect=[self.ctx,changed]
        with self.assertRaisesRegex(InvalidEvidence,"group_control_changed"):
            self.run_pass()
        self.current.side_effect=None
        with patch.object(job.hold,"held",return_value={}),self.assertRaisesRegex(InvalidEvidence,"group_hold_failed"):
            self.run_pass()
        self.assertFalse(self.db.holds)
        self.assertFalse(self.db.active)

    def test_result_identity_and_lock_release_are_checked(self):
        self.seed()
        self.capture.side_effect=None
        good=dict(day=str(DAY),campaign=CID,group=GID,term_rows=1,proof=(digest("x"),),created=False)
        for bad in (dict(day=str(TODAY)),dict(campaign="945"),dict(group="945"),dict(term_rows=0),dict(proof=())):
            self.capture.return_value=dict(good,**bad)
            with self.assertRaisesRegex(InvalidEvidence,"invalid_group_result"):
                self.run_pass()
        self.capture.return_value=good
        self.db.unlock=False
        with self.assertRaisesRegex(InvalidEvidence,"group_pass_lock_lost"):
            self.run_pass()

    def test_empty_recheck_only_picks_unsealed_identical_batch_and_explicit_reason(self):
        self.seed(groups=(GID,"91","92","93","94"))
        self.saved()
        batch=self.ctx["batches"][DAY]
        for group in (GID,"91"):
            self.db.holds[DAY,CID,group,batch]="empty_group_words"
        self.db.holds[DAY,CID,"92",batch]="group_roster_not_exclusive"
        self.db.holds[DAY,CID,"93",digest("old")]="empty_group_words"
        before=dict(self.db.holds)
        regular=job.plan(self.db,RID)[2]
        self.assertEqual([r[2] for r in regular],["93","94"])
        args=dict(recover_empty=True,pause=self.pause)
        status=job.run(self.db,RID,**args)
        self.assertEqual((status["mode"],status["pending"]),("recover_empty",1))
        self.reader.assert_not_called()
        self.capture.assert_not_called()
        self.capture.side_effect=None
        self.capture.return_value=dict(day=str(DAY),campaign=CID,group="91",term_rows=0,empty=True,
            proof=(digest("page"),),clicks=None,spend=None,sales=None,created=True)
        got=job.run(self.db,RID,write=True,**args)
        self.assertEqual(self.capture.call_args.args[2:6],(DAY,CID,"91",CHILD))
        self.assertEqual((got["verified_empty"],got["created"],got["term_rows"],got["remaining"]),(1,1,0,0))
        self.assertEqual(self.db.holds,before)

    def test_false_zero_and_ambiguous_empty_success_rejected(self):
        self.seed()
        good=dict(day=str(DAY),campaign=CID,group=GID,term_rows=0,empty=True,created=True,
                  proof=(digest("page"),),clicks=None,spend=None,sales=None)
        self.capture.side_effect=None
        for patch_value in (dict(empty=False),dict(empty=1),dict(term_rows=1),dict(term_rows=False),
                            dict(clicks=0),dict(spend=Decimal(0)),dict(sales=0),dict(proof=("a","b"))):
            self.capture.return_value={**good,**patch_value}
            with self.assertRaisesRegex(InvalidEvidence,"invalid_group_result"):
                self.run_pass()

    def test_legacy_hold_that_cannot_be_reverified_stays_pending(self):
        self.seed()
        key=DAY,CID,GID,self.ctx["batches"][DAY]
        self.db.holds[key]="empty_group_words"
        self.capture.side_effect=InvalidEvidence("group_roster_not_exclusive")
        out=StringIO()
        with redirect_stdout(out):
            self.assertEqual(job.main(["--recover-empty",str(RID)]),3)
        result=json.loads(out.getvalue().splitlines()[-1])
        self.assertEqual(result["reason"],"empty_recheck_held")
        self.assertEqual((result["processed"],result["remaining"],result["held"]),(0,1,1))
        self.assertEqual(self.db.holds,{key:"empty_group_words"})
        self.assertEqual(job.plan(self.db,RID,recover_empty=True)[3]["pending"],1)

    def test_cli_only_accepts_explicit_bounded_release_and_exact_mode(self):
        for args in ([],["--all",str(RID)],["--plan"],["--plan","564"],
                     ["--missing-groups",str(RID),"--force"],["--plan","+"+str(RID)],
                     ["--plan",str(RID-1)],["--plan",str(job.focus.MAX_RELEASE+1)]):
            self.assertEqual(job.main(args),2)
        self.connection.assert_not_called()
        for mode,number,write in (("--plan",RID,False),("--missing-groups",job.focus.MAX_RELEASE,True),
                                  ("--plan-empty",RID,False),("--recover-empty",RID,True)):
            with patch.object(job,"run",return_value={"status":"planned"}) as run,redirect_stdout(StringIO()):
                self.assertEqual(job.main([mode,str(number)]),0)
                self.assertEqual(run.call_args.args,(self.db,number))
                self.assertIs(run.call_args.kwargs["write"],write)
                self.assertIs(run.call_args.kwargs["recover_empty"],mode.endswith("-empty"))
                self.assertEqual(self.connection.call_args.args,("check",))
        self.reader.assert_not_called()

    def test_cli_never_serializes_arbitrary_lowercase_diagnostics_or_upstream_error_text(self):
        for failure,reason in ((InvalidEvidence(PRIVATE),"host_failure"),
                (InvalidEvidence("private: token=123"),"host_failure"),(PermissionError(PRIVATE),"host_failure"),
                (InvalidEvidence("mcp_http_rejected"),"mcp_http_rejected")):
            stream=StringIO()
            with patch.object(job,"run",side_effect=failure),redirect_stdout(stream):
                self.assertEqual(job.main(["--missing-groups",str(RID)]),3)
            self.assertEqual(json.loads(stream.getvalue()),dict(status="stopped",reason=reason))
            self.assertNotIn(PRIVATE,stream.getvalue())
