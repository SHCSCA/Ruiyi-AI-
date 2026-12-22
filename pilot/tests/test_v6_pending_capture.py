"""Synthetic day-rollover reports. No network, store account, or database required."""
from datetime import timedelta
from functools import partial
import json
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

from test_v6_mcp_product import DAY,NOW,SCOPE,reader,row
from test_v6_mcp_brand import sample
from v6_group_rollup import ADDITIVE,FIELDS
import v6_mcp_product as sp
import v6_mcp_brand as brand
import v6_recent_terms as recent
from v6_metrics import InvalidEvidence

REPORTS=(sp,brand)
DERIVED=FIELDS[len(ADDITIVE):]
PENDING=dict.fromkeys(FIELDS)
HEAD={**PENDING,**dict.fromkeys(DERIVED,0)}
ZERO=dict.fromkeys(FIELDS,0)


def record(module,i=1,*,values=None,**extra):
    if values is None:
        values=HEAD if module is sp else PENDING
    return {**(row if module is sp else sample)(i),**values,**extra}


def envelope(items,*,total=None,summary=HEAD):
    page=([summary] if summary is not None else [])+items
    payload=dict(success=True,code=1,recordsFiltered=len(items) if total is None else total,data=page)
    return json.dumps(dict(code=1,success=True,data=payload)).encode(),payload


def packets(module,count,*,values=None):
    result=[]
    for base in range(0,count,module.LENGTH):
        entries=[record(module,i+1,values=values) for i in range(base,min(count,base+module.LENGTH))]
        result.append(envelope(entries,total=count,summary=HEAD if values is None else values))
    return result


def collect(module,*raw,allow_pending=True,**kwargs):
    return module.collect(SCOPE,DAY,reader(*raw),lambda:NOW,pause=lambda _:None,
                          allow_pending=allow_pending,**kwargs)


def parse(module,raw,**opts):
    args=(raw,1) if module is sp else (1,raw)
    return module._parse(SCOPE,DAY,*args,**opts)


class PendingPage(unittest.TestCase):
    def test_opt_in_required_and_original_ratio_bytes_are_preserved(self):
        for module in REPORTS:
            reply=envelope([record(module)])
            with self.subTest(report=module.__name__):
                with self.assertRaises(InvalidEvidence):
                    parse(module,reply[0])
                with self.assertRaises(InvalidEvidence):
                    collect(module,reply,allow_pending=False)
                n,summary,items=parse(module,reply[0],allow_pending=True)
                self.assertEqual((n,summary),(1,PENDING))
                self.assertEqual(items[0][-9:],(None,)*9)
                pages,totals=collect(module,reply)
                self.assertEqual(totals,PENDING)
                self.assertEqual(pages[0][2],reply[0])
                self.assertEqual(json.loads(pages[0][2])['data']['data'][0]['cpc'],0)
                self.assertEqual(pages[0][3],items)
                with self.assertRaisesRegex(InvalidEvidence,'pending_not_a_report'):
                    sp._write(None,SCOPE,DAY,pages,totals,brand=module is brand)

    def test_all_pages_of_both_report_shapes_are_required(self):
        for module,count,sizes in ((sp,3269,[1000,1000,1000,269]),(brand,154,[154]),(brand,201,[200,1])):
            with self.subTest(report=module.__name__,total=count):
                fixtures=packets(module,count)
                pages,totals=collect(module,*fixtures)
                self.assertEqual(totals,PENDING)
                self.assertEqual([len(p[-1]) for p in pages],sizes)
                self.assertEqual([p[1]["page"] for p in pages],list(range(1,len(pages)+1)))
                self.assertEqual([p[2] for p in pages],[r[0] for r in fixtures])
                self.assertTrue(all(r[-9:]==(None,)*9 for p in pages for r in p[3]))

    def test_ledger_readback_reparses_only_full_verified_pending_pages(self):
        from v6_pending_metrics import _validate
        for module in REPORTS:
            count=module.LENGTH+1
            pages,totals=collect(module,*packets(module,count))
            tool=brand.CAMPAIGN if module is brand else sp.AD_PRODUCT
            mode=module is brand
            self.assertEqual(_validate(SCOPE,DAY,pages,totals,mode),(tool,count))
            with self.assertRaises(InvalidEvidence):
                _validate(SCOPE,DAY,pages[:1],totals,mode)
            at,query,original,rows=pages[1]
            wrong=[pages[0],(at,query,original,[(*rows[0][:-1],0)])]
            with self.assertRaises(InvalidEvidence):
                _validate(SCOPE,DAY,wrong,totals,mode)
            full,header=collect(module,*packets(module,1,values=ZERO))
            with self.assertRaises(InvalidEvidence):
                _validate(SCOPE,DAY,full,header,mode)

    def test_no_missing_field_placeholder_false_or_nonzero_can_be_pending(self):
        for module in REPORTS:
            for summary in (True,False):
                def reject(values):
                    reply=(envelope([record(module)],summary=values) if summary else
                           envelope([record(module,values=values)]))
                    with self.assertRaises(InvalidEvidence):
                        collect(module,reply)
                for k in FIELDS:
                    with self.subTest(report=module.__name__,summary=summary,field=k):
                        # Use the whole row here, since the complete fixture contains
                        # default numbers that would otherwise fill the absent key.
                        values=dict(HEAD) if summary else record(module)
                        del values[k]
                        reply=(envelope([record(module)],summary=values) if summary else envelope([values]))
                        with self.assertRaises(InvalidEvidence):
                            collect(module,reply)
                        for invalid in ("", "-", "--", "—", False, True, 1, -1, "0.01"):
                            reject({**HEAD,k:invalid})
                        if k in ADDITIVE:
                            for zero in (0,"0.00"):
                                reject({**HEAD,k:zero})
                for zero in (None,0,"0.00",-0.0):
                    values={**PENDING,**dict.fromkeys(DERIVED,zero)}
                    self.assertEqual(collect(module,envelope([record(module,values=values)],summary=values))[1],
                                     PENDING)

    def test_real_zero_empty_table_and_brand_missing_units_keep_their_semantics(self):
        for module in REPORTS:
            query=Mock(return_value=True)
            pages,totals=collect(module,envelope([record(module,values=ZERO)],summary=ZERO),_already_seen=query)
            self.assertEqual(totals,ZERO)
            self.assertEqual(pages[0][3][0][-9:],(0,)*9)
            for head in (None,ZERO,HEAD):
                pages,totals=collect(module,envelope([],summary=head),_already_seen=query)
                self.assertEqual(pages[0][-1],[])
                self.assertFalse(sp._pending_page(totals,pages[0][-1]))
            query.assert_not_called()
        values={**ZERO,"ad_units":None,"sales":17,"orders":2}
        lines,totals=collect(brand,envelope([record(brand,values=values)],summary=values))
        self.assertIsNone(lines[0][3][0][-4])
        self.assertEqual(totals["sales"],17)

    def test_identity_paging_and_mixed_page_guards(self):
        for module in REPORTS:
            first,second=packets(module,module.LENGTH+1)
            for invalid in (dict(profile_id='0'),dict(store_country='GB'),dict(store_name='other'),
                            dict(key='bad'),dict(currency_code='EUR'),dict(campaign_id='0')):
                with self.assertRaises(InvalidEvidence):
                    collect(module,envelope([record(module,**invalid)]))
            for details,head in (([record(module),record(module,2,values=ZERO)],HEAD),
                                 ([record(module)],ZERO),([record(module,values=ZERO)],HEAD)):
                with self.assertRaises(InvalidEvidence):
                    collect(module,envelope(details,summary=head))
            for last in (envelope([record(module,1)],total=module.LENGTH+1),
                         envelope([record(module,module.LENGTH+1)],total=module.LENGTH+2),
                         envelope([record(module,module.LENGTH+1,values=ZERO)],summary=ZERO,total=module.LENGTH+1)):
                with self.assertRaises(InvalidEvidence):
                    collect(module,first,last)
            with self.assertRaises(InvalidEvidence):
                collect(module,packets(module,module.LENGTH+1,values=ZERO)[0],second)
            with self.assertRaisesRegex(InvalidEvidence,"business_day_changed"):
                times=iter((NOW,NOW,NOW,NOW+timedelta(days=1)))
                module.collect(SCOPE,DAY,reader(first,second),lambda:next(times),
                               allow_pending=True,pause=lambda _:None)


class PendingTick(unittest.TestCase):
    def setUp(self):
        self.pending=SimpleNamespace(already_seen=Mock(return_value=False),
                                     save=Mock(return_value={"status":"pending","created":True}))
        self.enterContext(patch.dict("sys.modules",{"v6_pending_metrics":self.pending}))
        self.writer=Mock(return_value={"rows":5})
        self.today=DAY
        self.scope=SCOPE
        self.sealed={}
        self.db=MagicMock(autocommit=True,closed=False)
        self.db.execute.side_effect=self.query
        for module in REPORTS:
            self.enterContext(patch.object(module,"collect",partial(module.collect,pause=lambda _:None)))
            self.enterContext(patch.object(module,"_scope",side_effect=lambda _:self.scope))
            self.enterContext(patch.object(module,"_day",side_effect=lambda _:self.today))
            self.enterContext(patch.object(module,"_write",self.writer))

    def query(self,sql,args=None):
        result=MagicMock()
        if "pg_try_advisory_xact_lock" in sql:
            result.fetchone.return_value=(True,)
        elif "pg_database_size" in sql:
            result.fetchone.return_value=(NOW,10)
        elif "max(last_seen)" in sql:
            return list(self.sealed.items())
        elif "clock_timestamp()" in sql:
            result.fetchone.return_value=(NOW,)
        else:
            raise AssertionError("unexpected query")
        return result

    def test_pending_replay_then_zero_report_inside_one_hour(self):
        for module in REPORTS:
            self.writer.reset_mock()
            self.pending.save.reset_mock()
            self.pending.already_seen.reset_mock()
            self.pending.already_seen.return_value=False
            self.sealed.clear()
            samples=packets(module,module.LENGTH+1)
            source=reader(*samples)
            first=module.tick(self.db,source,age=0)
            self.assertEqual(first,{"status":"pending","created":True})
            self.assertEqual(source.fetch.call_count,2)
            save=self.pending.save
            save.assert_called_once()
            self.assertEqual(save.call_args.args[:3],(self.db,SCOPE,DAY))
            self.assertEqual([p[2] for p in save.call_args.args[3]],[s[0] for s in samples])
            self.assertEqual(save.call_args.args[4],PENDING)
            self.assertEqual(save.call_args.kwargs,{"brand":module is brand})
            self.pending.already_seen.assert_called_once_with(self.db,SCOPE,DAY,brand=module is brand)
            self.writer.assert_not_called()
            self.pending.already_seen.return_value=True
            again=reader(*samples)
            self.assertEqual(module.tick(self.db,again,age=0),dict(status="pending",day=str(DAY),reused=True))
            self.assertEqual(again.fetch.call_count,1)
            save.assert_called_once()
            self.writer.assert_not_called()
            real=reader(*packets(module,module.LENGTH+1,values=ZERO))
            result=module.tick(self.db,real,age=0)
            self.assertEqual(result["status"],"committed")
            self.assertEqual(real.fetch.call_count,2)
            self.writer.assert_called_once()
            self.assertEqual(self.writer.call_args.args[4],ZERO)
            self.assertEqual(self.pending.already_seen.call_count,2)
            self.sealed[DAY]=NOW
            another=reader()
            self.assertEqual(module.tick(self.db,another,age=0),dict(status="idle"))
            another.fetch.assert_not_called()

    def test_reuse_requires_full_page_verification_before_lookup(self):
        self.pending.already_seen.return_value=True
        for module in REPORTS:
            for reply in (envelope([record(module,profile_id="9")]),
                          envelope([record(module),record(module)]),
                          envelope([record(module)],total=2),
                          envelope([record(module,acos="1.0")])):
                with self.assertRaises(InvalidEvidence):
                    module.tick(self.db,reader(reply),age=0)
        self.pending.already_seen.assert_not_called()
        self.pending.save.assert_not_called()
        self.writer.assert_not_called()

    def test_partial_capture_never_reaches_either_storage_path(self):
        for module in REPORTS:
            initial=packets(module,module.LENGTH+1)[0]
            with self.assertRaises(TimeoutError):
                module.tick(self.db,reader(initial,TimeoutError()),age=0)
        self.pending.save.assert_not_called()
        self.writer.assert_not_called()

    def test_pending_rollback_on_scope_rollover_or_storage_error(self):
        for module in REPORTS:
            for seen in (False,True):
                self.pending.already_seen.return_value=seen
                self.today=DAY+timedelta(days=1)
                with self.assertRaises(InvalidEvidence):
                    module.tick(self.db,reader(envelope([record(module)])),age=0)
                self.assertIs(self.db.transaction.return_value.__exit__.call_args.args[0],InvalidEvidence)
            self.today=DAY
            self.pending.already_seen.return_value=False
            self.pending.save.side_effect=RuntimeError("storage unavailable")
            with self.assertRaises(RuntimeError):
                module.tick(self.db,reader(envelope([record(module)])),age=0)
            self.assertIs(self.db.transaction.return_value.__exit__.call_args.args[0],RuntimeError)
            self.pending.save.side_effect=None
        self.writer.assert_not_called()

    def test_scope_change_after_saving_pending_evidence_rolls_back(self):
        def switch(*args,**kwargs):
            self.scope=(SCOPE[0],SCOPE[1],"other")
            return {"status":"pending"}
        self.pending.save.side_effect=switch
        for module in REPORTS:
            self.scope=SCOPE
            with self.assertRaises(InvalidEvidence):
                module.tick(self.db,reader(envelope([record(module)])),age=0)
            self.assertIs(self.db.transaction.return_value.__exit__.call_args.args[0],InvalidEvidence)
        self.writer.assert_not_called()

    def test_pending_backoff_does_not_block_other_reports_or_dates(self):
        with patch.object(recent,"tick",return_value={"status":"idle"}) as terms, \
             patch.object(sp,"tick",side_effect=[{"status":s} for s in ("pending","committed","idle")]) as products, \
             patch.object(brand,"tick",return_value={"status":"committed"}) as brands:
            pause=Mock()
            self.assertEqual(recent.cycle(self.db,pause=pause),300)
            for job in terms,products,brands:
                self.assertEqual([c.kwargs["age"] for c in job.call_args_list],[0,1,2])
            self.assertEqual([c.args[0] for c in pause.call_args_list],[3,3,3,3])
