"""Offline responses only; no provider transport or external database."""
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import v6_focus as focus
import w4_cache_job as job
import w4_rank_diag as diag
import w8_rank_backfill as fill
from xiyou_rank_history import CheckError, parse_daily_ranks

WORD = "synthetic private word"
TERM = "another synthetic phrase"
ASIN = min(focus.CHILDREN)
DAY = date(2026, 12, 29)
NOW = datetime(2026, 12, 30, 8, 41, tzinfo=timezone.utc)
SLOT = job.slot(NOW)


def point(at,position="or",rank=5,page=1):
    return dict(position=position,rankTime=at,totalRank=rank,page=page,pageRank=5)


def sample(*points, day=DAY):
    return dict(status=200,cost_credits=1,data=dict(
        queryPeriod=dict(startDate=str(day),endDate=str(day)),total=1,
        list=[dict(country="US",searchTerm="  "+WORD.upper()+" ",ranks=list(points))]))


class DB:
    """Never accept writes to the original and the diagnostic table in the same transaction."""
    def __init__(self):
        self.auth=True
        self.lock=True
        self.size=0
        self.autocommit=True
        self.info=SimpleNamespace(transaction_status=0)
        self.number=0
        self.costs=[]
        self.ranks=[]
        self.observations=[]
        self.fail_commit=False
        self.fail_diag=False

    @contextmanager
    def transaction(self):
        assert not self.info.transaction_status
        self.number+=1
        self.info.transaction_status=2
        try:
            yield
            if self.fail_commit:
                raise RuntimeError("rollback")
        finally:
            self.info.transaction_status=0

    def execute(self, query, args=None):
        assert self.info.transaction_status==2
        if "FROM w4.xiyou_rank_backfill" in query:
            return []
        if query==fill.INSERT_CACHE:
            self.ranks.append((self.number,args))
        elif "INSERT INTO w4.xiyou_cost" in query:
            self.costs.append((self.number,args))
        elif query==diag.INSERT:
            assert self.costs and self.number>self.costs[-1][0]
            if self.fail_diag:
                raise ValueError("synthetic disk full")
            self.observations.append((self.number,args))
        elif "to_regclass" in query:
            return SimpleNamespace(fetchone=lambda:(self.auth,))
        elif "pg_try_advisory" in query:
            return SimpleNamespace(fetchone=lambda:(self.lock,))
        elif "pg_total_relation_size" in query:
            return SimpleNamespace(fetchone=lambda:(self.size,))
        elif "set_config" not in query and "SET LOCAL" not in query:
            raise AssertionError(query)
        return self


class ShadowDates(TestCase):
    def test_utc_midnight_does_not_change_rank_classification(self):
        payload=sample(point("2026-12-30T02:00:00Z"))
        before=parse_daily_ranks([payload],[WORD],DAY,NOW.isoformat())
        evidence=diag.metrics(payload,WORD,DAY)
        self.assertEqual(evidence["reason"],"pacific_only")
        self.assertEqual((evidence["offset_hits"],evidence["pacific_hits"]),(0,1))
        self.assertEqual((evidence["pacific_pairs"],evidence["offset_pairs"]),(1,0))
        self.assertEqual(before[WORD]["source_days"],0)
        self.assertEqual(parse_daily_ranks([payload],[WORD],DAY,NOW.isoformat()),before)

    def test_reverse_crossing_keeps_original_day(self):
        payload=sample(point("2026-12-29T02:00:00Z"))
        evidence=diag.metrics(payload,WORD,DAY)
        self.assertEqual((evidence["offset_only"],evidence["pacific_only"]),(1,0))
        self.assertEqual(parse_daily_ranks([payload],[WORD],DAY,NOW.isoformat())[WORD]["source_days"],1)

    def test_dst_spring_and_both_autumn_offsets(self):
        for day,times in ((date(2026,3,8),["2026-03-08T01:59:00-08:00","2026-03-08T03:00:00-07:00"]),
                          (date(2026,11,1),["2026-11-01T01:30:00-07:00","2026-11-01T01:30:00-08:00"])):
            payload=sample(point(times[0]),point(times[1],"sp"),day=day)
            evidence=diag.metrics(payload,WORD,day)
            self.assertEqual((evidence["offset_hits"],evidence["pacific_hits"],evidence["page_pairs"]),(2,2,2))
            self.assertEqual(evidence["reason"],"observed")

    def test_no_assumed_timezone_and_no_assumed_page(self):
        for item,code in ((point("2026-12-29T03:00:00"),"no_offset"),
                          (point("2026-12-28T20:00:00-08:00"),"outside_day"),
                          (point("2026-12-29T20:00:00-08:00",page=0),"no_page_pair"),
                          (point("2026-12-29T20:00:00-08:00",rank=0),"no_page_pair")):
            observed=diag.metrics(sample(item),WORD,DAY)
            self.assertEqual(observed["reason"],code)
            if code=="no_offset":
                self.assertEqual((observed["naive_count"],observed["pacific_hits"]),(1,0))

    def test_exact_match_empty_and_truncated_distinguished(self):
        doc=sample()
        self.assertEqual(diag.metrics(doc,WORD,DAY)["reason"],"empty_ranks")
        self.assertEqual(diag.metrics(doc,TERM,DAY)["reason"],"missing_word")
        doc["data"]["total"]=41
        value=diag.metrics(doc,TERM,DAY)
        self.assertEqual((value["reason"],value["truncated"],value["total"],value["page_len"]),
                         ("truncated_missing",True,41,1))
        doc["data"].update(total=0,list=[])
        self.assertEqual(diag.metrics(doc,TERM,DAY)["reason"],"empty_page")

    def test_rejected_parser_inputs_have_no_effect_on_parser(self):
        doc=sample(point("broken"))
        for reason in ("invalid_time","duplicate_word","period_mismatch"):
            if reason=="duplicate_word":
                doc["data"]["list"]*=2
                doc["data"]["total"]=2
            if reason=="period_mismatch":
                doc["data"]["queryPeriod"]["endDate"]="2025-01-01"
            self.assertEqual(diag.metrics(doc,WORD,DAY)["reason"],reason)
            with self.assertRaises(CheckError):
                parse_daily_ranks([doc],[WORD],DAY,NOW.isoformat())


class Sidecar(TestCase):
    def test_post_commit_short_transaction_inserts_no_plaintext_or_raw_response(self):
        db=DB()
        doc=sample(point("2026-12-30T00:10:12Z"))
        doc["hidden_credential"]="DO_NOT_PERSIST"
        job.write(db,NOW,1,[WORD,TERM],asin=ASIN,day=DAY,payload=doc)
        self.assertEqual([len(db.costs),len(db.ranks),len(db.observations)],[1,2,2])
        self.assertEqual([r[1][5] for r in db.ranks],["unobserved","unobserved"])
        self.assertEqual(db.costs[0][0],db.ranks[0][0])
        self.assertGreater(db.observations[0][0],db.ranks[0][0])
        self.assertNotEqual(db.observations[0][1][4],db.observations[1][1][4])
        self.assertEqual(len(db.observations[0][1]),diag.INSERT.count("%s"))
        for secret in (ASIN,WORD,TERM,"DO_NOT_PERSIST","rankTime","2026-12-30T00:10:12Z"):
            self.assertNotIn(secret,repr(db.observations))
        code=db.observations[0][1][4]
        self.assertEqual(code,diag._code(ASIN,WORD,DAY,focus.CHILDREN))
        self.assertNotEqual(code,diag._code(ASIN,WORD,DAY-timedelta(days=1),focus.CHILDREN))

    def test_absent_schema_lock_contention_limit_and_rollback(self):
        for attr,value in (("auth",False),("lock",False),("size",diag.MAX_BYTES-diag.RESERVE),
                           ("size",diag.MAX_BYTES),("fail_diag",True),("autocommit",False)):
            db=DB()
            setattr(db,attr,value)
            job.write(db,NOW,1,[WORD],asin=ASIN,day=DAY,payload=sample())
            self.assertFalse(db.observations)
            self.assertEqual(len(db.costs),1)
        db=DB()
        db.fail_commit=True
        with self.assertRaises(RuntimeError):
            job.write(db,NOW,1,[WORD],asin=ASIN,day=DAY,payload=sample())
        self.assertEqual(db.number,1)
        self.assertFalse(db.observations)

    def _collect(self,db,source):
        daily={}
        job.window.enqueue(daily,DAY,ASIN,WORD,first=True)
        with (patch.object(job,"datetime",**{"now.return_value":NOW}),
              patch.object(job,"reserve_daily",return_value=True),
              patch.object(fill,"missing",return_value=([],daily))):
            return job.collect(db,source,SLOT,DAY,{ASIN:[WORD]},[],1)

    def test_diagnostic_fault_cannot_retry_a_charge_or_failed_call(self):
        db=DB()
        source=Mock()
        source.ranks.return_value=sample()
        with patch.object(diag,"append",side_effect=RuntimeError("no table")):
            self.assertEqual(self._collect(db,source),"budget_or_slot_end")
        source.ranks.assert_called_once_with(ASIN,[WORD],DAY)
        source.trends.assert_not_called()
        source.bids.assert_not_called()
        self.assertEqual((len(db.ranks),len(db.costs),db.costs[0][1][5]),(1,1,"ok"))

    def test_invalid_payload_diagnosed_only_after_failed_cache_and_cost(self):
        db=DB()
        source=Mock()
        source.ranks.return_value=sample(point("invalid"))
        self.assertEqual(self._collect(db,source),"source_error")
        source.ranks.assert_called_once()
        self.assertEqual((len(db.ranks),len(db.costs),len(db.observations)),(1,1,1))
        self.assertEqual(db.ranks[0][1][5],"failed")
        self.assertEqual(db.costs[0][1][5],"failed")
        self.assertEqual(db.observations[0][1][-1],"invalid_time")

    def test_transport_failure_without_response_produces_no_diagnostic(self):
        db=DB()
        source=Mock()
        source.ranks.side_effect=TimeoutError()
        self.assertEqual(self._collect(db,source),"source_error")
        source.ranks.assert_called_once()
        self.assertFalse(db.observations)
        self.assertEqual(len(db.costs),1)

    def test_force_rls_budget_and_append_only_contract(self):
        sql=Path(diag.__file__).with_suffix(".sql").read_text("utf8")
        self.assertIn("FORCE ROW LEVEL SECURITY",sql)
        self.assertIn("GRANT INSERT ON w4.xiyou_daily_diag TO ruiyi_pc_app",sql)
        self.assertIn("pg_try_advisory_xact_lock",sql)
        self.assertIn("pg_total_relation_size",sql)
        self.assertNotRegex(sql,r"(?i)\b(?:delete|truncate|drop)\b")
