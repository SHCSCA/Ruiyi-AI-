"""Offline, single-profile operation log pages. Never initialize a live reader."""
from contextlib import nullcontext
from datetime import date, timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import call, patch

from psycopg.pq import TransactionStatus

from test_v6_execution_routes import SCOPE, D, T, source
from v6_metrics import InvalidEvidence, PT, bounds
from v6_store import canonical


KINDS=("created","archived","state","date","bidding_strategy","bidding","bidding_placement","other")
SECOND=timedelta(seconds=1)
PROFILE=SCOPE[2]


def params(day=D,no=1):
    # An independent contract fixture, not a copy of the implementation's query.
    return dict(profile_id=PROFILE,log_type="api_log",order=[],report_date=f"{day} - {day}",
                page=no,show_child="1",operate_type=list(KINDS))


def event(i=1,**fields):
    item=source(id=i,from_source="网页操作",old_logs=["状态 : ENABLED"],new_logs=["状态 : PAUSED"])
    return {**item,**fields}


def packet(rows,*,day=D,no=1,total=None,stamp=T,outer=None,inner=None):
    data=dict(success=True,code=1,recordsFiltered=len(rows) if total is None else total,data=rows)
    data.update(inner or {})
    doc=dict(success=True,code=1,data=data)
    doc.update(outer or {})
    return stamp,params(day,no),canonical(doc).encode()


def inspect(packets,*,day=D,scope=SCOPE):
    from v6_log_supplement import _inspect
    return _inspect(scope,day,packets)


class LogSupplement(TestCase):
    def test_exact_request_excludes_existing_bid_and_budget_filters(self):
        from v6_log_supplement import query
        for no in (1,2,100):
            self.assertEqual(query(PROFILE,D,no),params(D,no))
        for who,day,page in (("0",D,1),("1,2",D,1),(PROFILE,T,1),(PROFILE,D,0),
                             (PROFILE,D,True),(PROFILE,D,101)):
            with self.assertRaises(InvalidEvidence):
                query(who,day,page)
        original=packet([event()])
        stamp,q,raw=original
        for alteration in (dict(show_child="0"),dict(show_child=1),dict(show_child=True),
                dict(profile_id="42"),dict(profile_id=int(PROFILE)),dict(profile_ids=[PROFILE]),
                dict(report_date=f"{D} - {D+timedelta(days=1)}"),dict(order=["id"]),
                dict(campaign_id=["230"]),dict(module_name=["TimingTactics"]),
                dict(log_type="operation"),dict(page=2),dict(page=True),
                dict(operate_type=["bid"]),dict(operate_type=[*KINDS,"budget"]),
                dict(operate_type=list(KINDS[:-1])),dict(operate_type=list(reversed(KINDS)))):
            with self.subTest(alteration=alteration),self.assertRaises(InvalidEvidence):
                inspect([(stamp,{**q,**alteration},raw)])
        for name in q:
            with self.subTest(removed=name),self.assertRaises(InvalidEvidence):
                inspect([(stamp,{k:v for k,v in q.items() if k!=name},raw)])

    def test_explicit_empty_is_one_real_response_not_absent_or_incomplete(self):
        result=inspect([packet([])])
        self.assertEqual((result["rows"],result["pages"],result["events"]),(0,1,[]))
        for bad in ([],[packet([],total=1)],[packet([event()],total=0)],
                    [packet([],total=False)],[packet([],total=-1)],
                    [packet([]),packet([],no=2)]):
            with self.assertRaises(InvalidEvidence):
                inspect(bad)

    def test_manual_and_unknown_objects_survive_without_inventing_a_filter_kind(self):
        raw=[event(),event(2,operate_object="new_entity",from_source="new_source",code="UNKNOWN",
                           old_logs=[],new_logs=[]),event(3,code="FAIL")]
        self.assertFalse(any("operate_type" in row for row in raw))
        result=inspect([packet(raw)])
        self.assertEqual((result["rows"],result["pages"]),(3,1))
        self.assertIsInstance(result["events"],list)
        self.assertEqual(len(result["events"]),3)
        for i,item in enumerate(result["events"]):
            self.assertIsInstance(item,dict)
            self.assertEqual((item["page"],item["row"],item["raw"]),(1,i+1,raw[i]))
            self.assertNotIn(item.get("kind"),(*KINDS[:-1],"budget","bid"))

    def test_hourly_receipt_can_cover_equal_times_but_never_duplicate_ids(self):
        rows=[event(i) for i in range(1,101)]
        result=inspect([packet(rows)])
        self.assertEqual((result["rows"],result["pages"],len(result["events"])),(100,1,100))
        first=packet(rows,total=101)
        last=packet([event("101")],no=2,total=101,stamp=T+SECOND)
        result=inspect([first,last])
        self.assertEqual((result["rows"],result["pages"],len(result["events"])),(101,2,101))
        self.assertEqual((result["events"][-1]["page"],result["events"][-1]["row"]),(2,1))
        self.assertEqual(len({e["event_id"] for e in result["events"]}),101)
        for bad in ([packet([event(1),event("1")])],
                    [first,packet([event("100")],no=2,total=101,stamp=T+SECOND)],
                    [first],[last],[last,first],[first,last,last],
                    [packet(rows[:-1],total=101),last],[packet(rows+[event(101)])],
                    [first,packet([event(101),event(102)],no=2,total=102,stamp=T+SECOND)]):
            with self.assertRaises(InvalidEvidence):
                inspect(bad)

    def test_one_hundred_page_limit(self):
        packets=[packet([event(100*n+i+1) for i in range(100)],no=n+1,total=10000,stamp=T+n*SECOND)
                 for n in range(100)]
        result=inspect(packets)
        self.assertEqual((result["pages"],result["rows"]),(100,10000))
        with self.assertRaises(InvalidEvidence):
            inspect([*packets,packet([event(10001)],no=101,total=10001,stamp=T+100*SECOND)])

    def test_scope_identity_and_event_ids_are_strict(self):
        inspect([packet([event(profile_id=PROFILE,store_name=SCOPE[0].lower(),store_country="US")])])
        for field,value in (("profile_id","123"),("profileId","123"),("store_country","CA"),
                            ("store_name","other-US"),("log_type","other"),("id",True),
                            ("id",None),("id",""),("id"," 1"),("id","01")):
            with self.subTest(field=field,value=value),self.assertRaises(InvalidEvidence):
                inspect([packet([event(**{field:value})])])
        with self.assertRaises(InvalidEvidence):
            inspect([packet([event()])],scope=(*SCOPE[:2],"123"))

    def test_outer_and_business_envelopes_must_both_confirm_success(self):
        for layer in ("outer","inner"):
            for change in (dict(code=0),dict(code=True),dict(code="1"),dict(success=False),dict(success=1)):
                with self.subTest(layer=layer,change=change),self.assertRaises(InvalidEvidence):
                    inspect([packet([event()],**{layer:change})])

    def test_explicit_envelope_identity_or_currency_conflict_blocks_even_an_empty_page(self):
        for layer in ("outer","inner"):
            for change in (dict(profile_id="88"),dict(currency_code="EUR"),
                           dict(store_country="CA"),dict(report_date=str(D-timedelta(days=1)))):
                with self.subTest(layer=layer,change=change),self.assertRaises(InvalidEvidence):
                    inspect([packet([],**{layer:change})])

    def test_corrupt_bytes_and_aggregate_byte_cap_fail_closed(self):
        import v6_log_supplement as supplement
        for invalid in (b"",b"not json",b"\xff",b'{"code":1,"code":1}'):
            with self.assertRaises(InvalidEvidence):
                inspect([(T,params(),invalid)])
        first=packet([event(i) for i in range(1,101)],total=101)
        second=packet([event(101)],no=2,total=101,stamp=T+SECOND)
        with patch.object(supplement,"MAX_BYTES",len(first[2])+len(second[2])-1), \
                self.assertRaises(InvalidEvidence):
            inspect([first,second])

    def test_reject_sensitive_fields_in_original_envelope_or_nested_rows(self):
        bad={"access_token":"synthetic"}
        for reply in (packet([event()],outer={"private":bad}),
                      packet([event()],inner={"private":[bad]}),
                      packet([event(extra={"nested":[bad]})])):
            with self.assertRaises(InvalidEvidence):
                inspect([reply])

    def test_event_may_equal_but_never_postdate_its_receiving_page(self):
        def at(stamp):
            return stamp.astimezone(PT).strftime("%Y-%m-%d %H:%M:%S")
        self.assertEqual(inspect([packet([event(local_time=at(T))])])["rows"],1)
        for wall in (at(T+SECOND),f"{D} 27:90:00",f"{D-timedelta(days=1)} 01:22:33",
                     f"{D+timedelta(days=1)} 01:22:33",None):
            with self.subTest(wall=wall),self.assertRaises(InvalidEvidence):
                inspect([packet([event(local_time=wall)])])
        # Earlier than the LAST receipt but later than its own page.
        first=[event(i) for i in range(1,100)]+[event(100,local_time=at(T+SECOND))]
        with self.assertRaises(InvalidEvidence):
            inspect([packet(first,total=101),packet([event(101)],no=2,total=101,stamp=T+2*SECOND)])

    def test_no_naive_or_reversed_clock_and_no_mixing_business_dates(self):
        with self.assertRaises(InvalidEvidence):
            inspect([packet([event()],stamp=T.replace(tzinfo=None))])
        first=packet([event(i) for i in range(1,101)],total=101)
        for last in (packet([event(101)],no=2,total=101,stamp=T-SECOND),
                     packet([event(101)],no=2,total=101,stamp=bounds(D)[1]),
                     packet([event(101)],day=D-timedelta(days=1),no=2,total=101,stamp=T+SECOND)):
            with self.assertRaises(InvalidEvidence):
                inspect([first,last])

    def test_replayed_history_uses_the_true_later_receipt_day(self):
        seen=T+timedelta(days=6)
        report=inspect([packet([event()],stamp=seen)])
        self.assertEqual((report["events"][0]["day"],report["events"][0]["at"]),(D,seen))
        with self.assertRaises(InvalidEvidence):
            inspect([packet([],stamp=bounds(D)[0]-SECOND)])

    def test_daylight_saving_gap_and_repeated_hour(self):
        spring=date(2026,3,8)
        autumn=date(2026,11,1)
        with self.assertRaises(InvalidEvidence):
            inspect([packet([event(local_time=f"{spring} 02:15:00")],day=spring,
                            stamp=bounds(spring)[1]-SECOND)],day=spring)
        repeated=event(local_time=f"{autumn} 01:10:00")
        for minutes in (75,135):
            stamp=bounds(autumn)[0]+timedelta(minutes=minutes)
            result=inspect([packet([repeated],day=autumn,stamp=stamp)],day=autumn)
            self.assertEqual(result["rows"],1)
            self.assertIs(result["events"][0]["ambiguous"],True)


class OperationDayRollover(TestCase):
    """Only simulate the two requests. Never start a reader or a real collection."""
    def setUp(self):
        import v6_log_supplement as ops
        self.ops=ops
        self.yesterday=date(2026,12,15)
        self.today=date(2026,12,16)
        self.slot=bounds(self.today)[0]
        self.now=self.slot+timedelta(minutes=12)
        self.db=SimpleNamespace(autocommit=True,info=SimpleNamespace(transaction_status=TransactionStatus.IDLE))
        ctx=self.ctx=dict(last=self.today,intraday=True,closed_through=self.yesterday,
                           batches={self.today:"new",self.yesterday:"old"})
        self.enterContext(patch.object(ops,"snapshot",return_value=nullcontext()))
        self.enterContext(patch.object(ops,"_product_calendar",return_value=ctx))
        self.enterContext(patch.object(ops,"_scope",return_value=SCOPE))
        self.enterContext(patch("v6_intraday_refresh._service"))
        self.enterContext(patch("v6_history_worker._reserved",return_value=None))
        self.clock=self.enterContext(patch.object(ops,"_stamp",return_value=self.now))
        self.review=self.enterContext(patch.object(ops,"review"))
        self.enterContext(patch.object(ops,"Reader",side_effect=AssertionError("provider forbidden")))

    def test_old_event_loss_or_change_never_blocks_new_day_or_retries_completed_hour(self):
        old=event(17,local_time="2026-12-15 17:05:06")
        prior=inspect([packet([old],day=self.yesterday,stamp=self.slot-SECOND)],day=self.yesterday)
        for replacement,source,note in (([],"new","prior_conflict_today_archived"),
                ([dict(old,code="FAIL")],"archive","prior_conflict_today_preserved"),
                ([dict(old,adGroupId="478")],"unchanged","prior_conflict_today_preserved")):
            with self.subTest(source=source):
                observed=inspect([packet(replacement,day=self.yesterday,stamp=self.now)],day=self.yesterday)
                def simulate(db,day,*,collect,intraday):
                    if day==self.yesterday:
                        self.ops._extends(prior,observed)
                        self.fail("a conflicting closed day was accepted")
                    return dict(source=source)
                self.review.reset_mock()
                self.review.side_effect=simulate
                self.assertEqual(self.ops.tick(self.db),(note,self.slot))
                self.assertEqual(self.ops.tick(self.db,self.slot),("idle",self.slot))
                self.assertEqual(self.review.call_args_list,[
                    call(self.db,self.yesterday,collect=True,intraday=False),
                    call(self.db,self.today,collect=True,intraday=True)])
                self.assertEqual(prior["events"][0]["raw"],old)

    def test_scope_auth_throttling_capacity_and_archive_errors_do_not_continue(self):
        self.ctx["batches"][self.today-timedelta(days=2)]="older"
        for reason in ("mcp_profile_mismatch","store_binding_changed","mcp_http_rejected",
                       "mcp_tool_unavailable","mcp_connection_failed","history_disk_reserve",
                       "history_near_capacity","business_day_changed","operation_response_outside_guard",
                       "invalid_operation_projection","invalid_operation_receipt","live_priority",
                       "operation_lock_lost","changed_prior_operation_extra"):
            with self.subTest(reason=reason):
                self.review.reset_mock()
                self.review.side_effect=InvalidEvidence(reason)
                with self.assertRaisesRegex(InvalidEvidence,"^"+reason+"$"):
                    self.ops.tick(self.db)
                self.review.assert_called_once_with(self.db,self.yesterday,collect=True,intraday=False)

    def test_second_close_does_not_relabel_todays_evidence(self):
        older=self.today-timedelta(days=2)
        self.ctx["batches"][older]="older"
        conflict=InvalidEvidence("changed_prior_operation")
        with patch.object(self.ops,"_stored",return_value=None):
            for prior,oldest,kind in ((conflict,dict(source="new"),"prior_conflict"),
                    (dict(source="new"),conflict,"d2_conflict"),(conflict,conflict,"both_prior_conflict")):
                for live,status in (("new","archived"),("unchanged","preserved")):
                    self.review.reset_mock()
                    self.review.side_effect=[prior,dict(source=live),oldest]
                    self.assertEqual(self.ops.tick(self.db),(f"{kind}_today_{status}",self.slot))
                    self.assertEqual([c.args[1] for c in self.review.call_args_list],[self.yesterday,self.today,older])

    def test_damaged_older_receipt_never_triggers_collection_or_masks_identity_failure(self):
        self.ctx["batches"][self.today-timedelta(days=2)]="older"
        self.review.side_effect=[dict(source="archive"),dict(source="new")]
        with patch.object(self.ops,"_stored",side_effect=InvalidEvidence("invalid_operation_projection")), \
             self.assertRaisesRegex(InvalidEvidence,"invalid_operation_projection"):
            self.ops.tick(self.db)
        self.assertEqual([c.args[1] for c in self.review.call_args_list],[self.yesterday,self.today])
        with patch.object(self.ops,"_stored",return_value=None):
            for reason in ("mcp_profile_mismatch","mcp_http_rejected","mcp_connection_failed","history_disk_reserve"):
                self.review.side_effect=[dict(source="archive"),dict(source="new"),InvalidEvidence(reason)]
                with self.assertRaisesRegex(InvalidEvidence,"^"+reason+"$"):
                    self.ops.tick(self.db)

    def test_today_conflict_and_non_evidence_errors_still_propagate(self):
        self.review.side_effect=[InvalidEvidence("changed_prior_operation"),
                                 InvalidEvidence("changed_prior_operation")]
        with self.assertRaisesRegex(InvalidEvidence,"^changed_prior_operation$"):
            self.ops.tick(self.db)
        self.assertEqual(self.review.call_count,2)
        self.review.reset_mock()
        self.review.side_effect=RuntimeError("changed_prior_operation")
        with self.assertRaises(RuntimeError):
            self.ops.tick(self.db)
        self.assertEqual(self.review.call_count,1)

    def test_defer_if_the_window_closed_while_reviewing_yesterday(self):
        for later in (self.slot+timedelta(minutes=50),self.now+timedelta(hours=1),self.now+timedelta(days=1)):
            self.clock.side_effect=[self.now,self.now,later]
            self.review.reset_mock()
            self.review.side_effect=InvalidEvidence("changed_prior_operation")
            self.assertEqual(self.ops.tick(self.db),("deferred",None))
            self.assertEqual(self.review.call_count,1)

    def test_no_conflict_preserves_the_original_status_contract(self):
        for earlier,current,expected in (("new","archive","archived"),("archive","new","archived"),
                                         ("archive","unchanged","preserved")):
            self.review.side_effect=[dict(source=earlier),dict(source=current)]
            self.assertEqual(self.ops.tick(self.db),(expected,self.slot))
