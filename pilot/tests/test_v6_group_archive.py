"""Offline ledger: real exact-group requests, validation, COPY and replay over a fake PG session."""
from collections import Counter
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock,patch

from test_v6_focus_capture import DB
from test_v6_group_roster import CHILD,OTHER,OUTSIDE,contract,make,row
from test_v6_group_words import AT,CID,DAY,GID,SCOPE,packet,sample,schema
from v6_ad_routes import Batch,PRODUCT
import v6_focus as focus
import v6_focus_capture as host
import v6_focus_sp_receipt as products
import v6_group_archive as archive
import v6_group_capture as capture
import v6_mcp_product_routes as ads
from v6_metrics import InvalidEvidence,PT,bounds
from v6_store import canonical,digest


SHOP,SID,PROFILE=SCOPE
KEY=DAY,CID,GID
RID=focus.MIN_RELEASE
BATCH=digest("group product batch")
NOW=AT+timedelta(minutes=31)
PRICE=Decimal("1.23")


def ad(i=1,child=CHILD,gid=GID):
    return row(i,asin=child,profile_id=PROFILE,campaign_id=CID,ad_group_id=gid,report_date=str(DAY))


class Ledger(DB):
    """Extend the existing COPY/transaction fixture with the two receipt selectors."""
    def __init__(self):
        super().__init__()
        self.probes=Counter()
        self.timely=True
        self.damage_on=None
        self.clicks=True
        self.controls=[]
        self.now=NOW

    def execute(self,sql,args=None):
        if "pg_try_advisory_xact_lock" in sql:
            assert args[0].startswith("ruiyi:ad-recovery:")
            return SimpleNamespace(fetchone=lambda:(not getattr(self,"busy_feed",None) or
                                                    ":"+self.busy_feed+":" not in args[0],))
        if "SELECT EXISTS(SELECT FROM" in sql and "clicks>0" in sql:
            self.controls.append((sql,args))
            return SimpleNamespace(fetchone=lambda:(self.clicks,))
        if "JOIN lx_source.receipt r" in sql:
            days,children,store,origin,tool,kind=args
            assert (store,origin,tool,kind)==(SHOP,"lingxing-mcp",archive.AD_PRODUCT,products.KIND)
            wanted=set(zip(days,children,strict=True))
            return [(a["day"],a["child"],rid,at,sha,deepcopy(a),body,True)
                    for rid,(o,t,at,body,sha,a) in self.ledger.items()
                    if (o,t,a["kind"])==(origin,tool,kind) and (a["day"],a["child"]) in wanted]
        if "SELECT receipt_id,acquired_at,byte_sha256,attrs,content" in sql:
            store,origin,tool,kind,dates,*params=args
            assert store==SHOP and origin=="lingxing-mcp" and tool==archive._TOOL[kind]
            assert "acquired_at<=received_at" in sql and "received_at<=statement_timestamp()" in sql
            permitted=None
            if "unnest(%s::text[],%s::text[],%s::text[])" in sql:
                permitted=set(zip(*params[:3],strict=True))
                del params[:3]
            cid=params.pop(0) if "attrs->>'campaign'=%s" in sql else None
            gid=params.pop(0) if "attrs->>'group'=%s" in sql else None
            assert not params
            # Deliberately supply page 2 before page 1.
            rows=[(rid,at,sha,deepcopy(a),body,self.timely)
                  for rid,(o,t,at,body,sha,a) in reversed(list(self.ledger.items()))
                  if (o,t,a["kind"])==(origin,tool,kind) and a["day"] in dates
                  and (permitted is None or (a["day"],a["campaign"],a["group"]) in permitted)
                  and (cid is None or a["campaign"]==cid) and (gid is None or a["group"]==gid)]
            if rows:
                self.probes[kind]+=1
                if self.damage_on==(kind,self.probes[kind]):
                    rid,at,sha,a,body,timely=rows[0]
                    rows[0]=rid,at,sha,a,body+b"bad",timely
            return rows
        return super().execute(sql,args)


class GroupArchive(TestCase):
    def setUp(self):
        self.db=Ledger()
        self.ctx=dict(store_id=SHOP,sid=SID,stage="preview",scope_id=focus.data_scope(SID),
                      release_kind="focus",release_id=RID,first=DAY,last=NOW.astimezone(PT).date(),
                      closed_through=DAY,batches={DAY:BATCH})
        self.members={(DAY,c):next(p for p in focus.PARENTS if c in focus.members(p)) for c in (CHILD,OTHER)}
        self.prices={k:(BATCH,bounds(DAY)[1],PRICE) for k in self.members}
        self.independent=self.enterContext(patch.object(focus,"independent",return_value=True))
        self.enterContext(patch.object(host,"os",SimpleNamespace(name="posix")))
        self.enterContext(patch.object(archive,"bound",return_value=SCOPE))
        self.enterContext(patch.object(products,"bound",return_value=SCOPE))
        self.current=self.enterContext(patch.object(capture,"current",return_value=self.ctx))
        self.enterContext(patch.object(capture,"_moment",return_value=NOW))
        self.enterContext(patch.object(capture,"_available"))
        self.enterContext(patch.object(capture,"Reader",side_effect=AssertionError("no real reader")))
        self.enterContext(patch.object(archive.words,"sleep"))
        self.enterContext(patch.object(archive.roster,"sleep"))
        self.enterContext(patch.object(ads,"_members",side_effect=self.membership))
        self.enterContext(patch.object(capture,"_members",side_effect=self.membership))
        self.selected=self.enterContext(patch.object(capture,"_selected",return_value={}))
        self.period=self.enterContext(patch.object(capture,"_period",return_value={}))
        self.ref=Batch(DAY,PRODUCT,"")
        self.links=self.enterContext(patch.object(capture,"focus_links",return_value=({},{DAY:self.ref},{})))
        self.reader=Mock()
        self.reader.fetch.side_effect=AssertionError("unscoped fetch forbidden")
        self.reader.schema.side_effect=lambda tool:contract() if tool==archive.AD_PRODUCT else schema()
        self.reader._tool.side_effect=self.send
        self.roster=make([ad(),ad(2,OTHER)])
        self.words=[packet(DAY,text="private term")]
        self.primary=self.seed()
        self.db.writes.clear()

    def membership(self,db,ctx,opts,first,last):
        self.assertEqual((first,last),(DAY,DAY))
        members={k:v for k,v in self.members.items() if not opts.child_asin or k[1]==opts.child_asin}
        return members,{k:self.prices[k] for k in members}

    def seed(self,i=1,child=CHILD,gid=GID,*,clicks=None):
        query=products.source.parameters(PROFILE,DAY,1,child)
        raw=make([ad(i,child,gid)])[0]
        if clicks is not None:
            doc=json.loads(raw)
            for entry in doc["data"]["data"]:
                entry["clicks"]=clicks
            raw=canonical(doc).encode()
        at=NOW-timedelta(minutes=2)
        pages,head=products.source.replay(SCOPE,DAY,[(at,query,raw)],child,PRICE)
        attrs,=products._attributes(SCOPE,DAY,self.members[DAY,child],child,BATCH,pages)
        key,created=products.receipt(self.db,SHOP,"lingxing-mcp",archive.AD_PRODUCT,at,raw,attrs)
        self.assertTrue(created)
        return pages,head,[key]

    def send(self,name,request):
        self.assertTrue(self.db.active)
        self.assertEqual(name,"action")
        query=request["params"]
        self.assertEqual((query["campaign_id"],query["ad_group_id"]),(CID,GID))
        self.assertNotIn("search_text",query)
        if request["toolId"]==archive.AD_PRODUCT:
            return self.roster
        self.assertEqual(request["toolId"],archive.TERM)
        return self.words[query["page"]-1]

    def run_capture(self,child=CHILD):
        return capture.capture(self.db,RID,*KEY,child,reader=self.reader,pause=lambda _:None)

    def read(self,kind,**opts):
        return archive._read(self.db,self.ctx,kind,[DAY],CID,GID,**opts)

    def rewrite(self,rid,*,body=None,at=None,keep=False,**changes):
        # Recompute the generic receipt key to exercise manifest and replay
        # checks beyond verification of the outer SHA.
        origin,tool,stamp,raw,_,attrs=self.db.ledger[rid]
        if not keep:
            del self.db.ledger[rid]
        saved,_=archive.receipt(self.db,SHOP,origin,tool,at or stamp,raw if body is None else body,
                                dict(attrs,**changes))
        return saved

    def test_account_writer_wins_a_concurrent_race_before_group_commit(self):
        before=deepcopy(self.db.ledger)
        for feed in ("terms","sp"):
            self.db.busy_feed=feed
            with self.assertRaisesRegex(InvalidEvidence,"group_recovery_busy"):
                self.run_capture()
            self.assertEqual(self.db.ledger,before)

    def test_exact_group_round_trip_postcommit_replay_and_repeat_without_reader(self):
        self.words=sample(201)
        created=self.run_capture()
        self.assertTrue(created["created"])
        self.assertEqual((created["children"],created["roster_rows"],created["term_rows"]),(2,2,201))
        self.assertEqual(self.db.probes,{archive.ROSTER:2,archive.WORDS:2})
        self.assertEqual(self.db.writes,[archive.AD_PRODUCT,archive.TERM,archive.TERM])
        self.assertEqual(self.run_capture(),dict(created,created=False))
        self.assertEqual(self.reader._tool.call_count,3)
        self.assertFalse(self.db.active)
        group=self.read(archive.ROSTER)[KEY]
        terms=self.read(archive.WORDS)[KEY]
        self.assertEqual(terms.ids,created["proof"])
        self.assertEqual([len(p[3]) for p in terms.pages],[200,1])
        self.assertEqual([p[2] for p in terms.pages],[p[0] for p in self.words])
        self.assertEqual(group.pages[0][2],self.roster[0])
        self.assertEqual(terms.rows[0][9]," shower  head ")
        self.assertNotIn("shower",str(created))
        _,_,_,packed,_,meta=self.db.ledger[group.ids[0]]
        self.assertEqual((meta["encoding"],meta["seed"]["ids"]),("seed-deflate",self.primary[2]))
        self.assertEqual(meta["original_sha"],digest(self.roster[0]))
        self.assertNotEqual(packed,self.roster[0])
        self.assertEqual(archive._unpack(packed,archive._dictionary(self.primary[0])),self.roster[0])
        self.assertEqual(self.read(archive.WORDS,permitted=set()),{})
        self.assertEqual(self.read(archive.WORDS,permitted={KEY})[KEY],terms)

    def test_empty_words_keep_the_paired_roster_and_original_without_zero_metrics_or_refetch(self):
        self.words=[packet(DAY,empty=True)]
        created=self.run_capture()
        self.assertTrue(created["empty"] and created["created"])
        self.assertEqual((created["children"],created["roster_rows"],created["term_rows"]),(2,2,0))
        self.assertEqual((created["clicks"],created["spend"],created["sales"]),(None,None,None))
        self.assertEqual(self.db.writes,[archive.AD_PRODUCT,archive.TERM])
        record=self.read(archive.WORDS,permitted={KEY})[KEY]
        self.assertEqual(record.rows,[])
        self.assertEqual(record.totals,dict.fromkeys(archive.words.FIELDS))
        self.assertEqual(record.ids,created["proof"])
        self.assertEqual(record.pages,[(NOW,archive.words.parameters(PROFILE,DAY,1,CID,GID),self.words[0][0],[])])
        self.assertEqual(self.read(archive.ROSTER)[KEY].pages[0][2],self.roster[0])
        self.assertEqual(self.read(archive.WORDS,permitted=set()),{})
        self.assertEqual(self.run_capture(),dict(created,created=False))
        self.assertEqual(self.reader._tool.call_count,2)
        self.assertEqual(self.db.writes,[archive.AD_PRODUCT,archive.TERM])
        self.rewrite(record.ids[0],body=packet(DAY)[0])
        with self.assertRaises(InvalidEvidence):
            self.run_capture()
        self.assertEqual(self.reader._tool.call_count,2)

    def test_empty_word_header_with_verified_account_roster_does_not_fetch_product(self):
        ref=replace(self.ref,state="captured",source="response",batch_id=digest("ad"),scope_id="ad-scope")
        self.links.return_value=({KEY:([CHILD],[CHILD])},{DAY:ref},{})
        raw,body=packet(DAY,empty=True)
        body["data"]=[dict(clicks="0",spends="0.00",sales=None,orders=None)]
        self.words=[(canonical(dict(code=1,success=True,data=body)).encode(),body)]
        report=self.run_capture(None)
        self.assertTrue(report["empty"])
        self.assertEqual(report["roster"],"existing_account")
        self.assertIsNone(report["spend"])
        self.assertEqual(self.read(archive.WORDS)[KEY].pages[0][2],self.words[0][0])
        self.assertEqual(self.run_capture(None),dict(report,created=False))
        self.reader._tool.assert_called_once()
        self.assertEqual(self.db.writes,[archive.TERM])

    def test_empty_response_must_pass_transaction_readback_and_still_have_no_account_day(self):
        before=deepcopy(self.db.ledger)
        self.words=[packet(DAY,empty=True)]
        self.db.damage_on=(archive.WORDS,1)
        with self.assertRaises(InvalidEvidence):
            self.run_capture()
        self.assertEqual(self.db.ledger,before)
        self.period.side_effect=[{},{DAY:("late",)}]
        with self.assertRaisesRegex(InvalidEvidence,"group_words_already_covered"):
            self.run_capture()
        self.assertEqual(self.db.ledger,before)

    def test_wrong_dictionary_trailing_data_truncation_and_bounded_expansion(self):
        dictionary=archive._dictionary(self.primary[0])
        alternate=archive._dictionary(self.seed(9,OTHER,"95")[0])
        raw=self.roster[0]
        compressed=archive._pack(raw,dictionary)
        self.assertEqual(archive._unpack(compressed,dictionary),raw)
        self.assertEqual(archive._unpack(raw,None),raw)
        for body,book in ((compressed,alternate),(compressed[:-1],dictionary),
                          (compressed+b"tail",dictionary),(compressed+compressed,dictionary)):
            with self.assertRaises(InvalidEvidence):
                archive._unpack(body,book)
        with patch.object(archive,"_MAX",len(raw)-1),self.assertRaises(InvalidEvidence):
            archive._unpack(compressed,dictionary)

    def test_substituted_seed_receipt_or_group_dictionary_never_opens_terms(self):
        self.run_capture()
        rid,=self.read(archive.ROSTER)[KEY].ids
        other=self.seed(9,OTHER,"95")
        wrong=archive._pack(self.roster[0],archive._dictionary(other[0]))
        original=deepcopy(self.db.ledger)
        for changes in (dict(body=wrong),dict(seed=dict(child=OTHER,ids=other[2])),
                        dict(seed=dict(child=CHILD,ids=other[2])),dict(children=[CHILD]),
                        dict(encoding="raw"),dict(original_sha=digest("different"))):
            self.db.ledger=deepcopy(original)
            self.rewrite(rid,**changes)
            with self.assertRaises(InvalidEvidence):
                self.run_capture()
        self.db.ledger=original
        del self.db.ledger[self.primary[2][0]]
        with self.assertRaises(InvalidEvidence):
            self.run_capture()
        self.assertEqual(self.reader._tool.call_count,2)

    def test_same_dictionary_does_not_authorize_another_group_even_with_recomputed_hashes(self):
        self.run_capture()
        rid,=self.read(archive.ROSTER)[KEY].ids
        # Distinct groups can legitimately share the same underlying child
        # dictionary. Prove that the semantic replay still rejects a swap.
        alternate=make([ad(gid="99")])[0]
        q=archive.roster.parameters(PROFILE,DAY,1,CID,GID)
        seed=dict(child=CHILD,ids=self.primary[2])
        meta,=archive._meta(SCOPE,archive.ROSTER,KEY,BATCH,seed,[CHILD],[(NOW,q,alternate,[])])
        content=archive._pack(alternate,archive._dictionary(self.primary[0]))
        self.rewrite(rid,body=content,**meta)
        with self.assertRaisesRegex(InvalidEvidence,"invalid_group_roster_scope"):
            self.run_capture()
        self.assertEqual(self.reader._tool.call_count,2)

    def test_later_confirmed_sibling_reuses_the_first_dictionary_and_group_receipts(self):
        first=self.run_capture()
        before=self.read(archive.ROSTER)[KEY]
        self.seed(2,OTHER)
        self.assertEqual(self.run_capture(OTHER),dict(first,created=False))
        self.assertEqual(self.read(archive.ROSTER)[KEY],before)
        self.assertEqual(self.read(archive.WORDS)[KEY].ids,first["proof"])
        self.assertEqual(self.reader._tool.call_count,2)
        self.assertEqual(len(self.db.ledger),4)

    def test_new_child_never_inherits_an_existing_proof_for_a_missing_or_changed_ad(self):
        self.run_capture()
        before=deepcopy(self.db.ledger)
        for ad_id,clicks,reason in ((9,None,"missing_group_roster_seed"),(2,4,"group_roster_seed_mismatch"),
                                  (1,None,"duplicate_group_roster_seed")):
            with self.subTest(ad=ad_id,clicks=clicks):
                self.db.ledger=deepcopy(before)
                self.seed(ad_id,OTHER,clicks=clicks)
                with self.assertRaisesRegex(InvalidEvidence,reason):
                    self.read(archive.ROSTER)
                with self.assertRaisesRegex(InvalidEvidence,reason):
                    self.run_capture(OTHER)
                self.assertFalse(self.db.active)
        self.assertEqual(self.reader._tool.call_count,2)

    def test_existing_secondary_witness_mismatch_stops_before_first_word_request(self):
        self.seed(2,OTHER,clicks=4)
        before=deepcopy(self.db.ledger)
        with self.assertRaisesRegex(InvalidEvidence,"group_roster_seed_mismatch"):
            self.run_capture()
        self.reader._tool.assert_called_once()
        self.assertEqual(self.reader._tool.call_args.args[1]["toolId"],archive.AD_PRODUCT)
        self.assertEqual(self.db.ledger,before)
        self.assertFalse(self.db.active)

    def test_permitted_groups_are_exact_tuples_before_reading_damaged_word_pages(self):
        original=self.run_capture()
        self.db.timely=False
        allowed={(DAY,CID,"99"),(DAY,"88",GID)}
        self.assertEqual(archive._read(self.db,self.ctx,archive.WORDS,[DAY],permitted=allowed),{})
        with self.assertRaises(InvalidEvidence):
            archive._read(self.db,self.ctx,archive.WORDS,[DAY],permitted={KEY})
        self.db.timely=True
        self.assertEqual(self.read(archive.WORDS,permitted={KEY})[KEY].ids,original["proof"])

    def test_receipt_time_page_scope_manifest_and_duplicate_word_pages(self):
        self.words=sample(201)
        result=self.run_capture()
        a,b=result["proof"]
        original=deepcopy(self.db.ledger)
        for changes in (dict(at=NOW-timedelta(seconds=1)),dict(manifest=digest("other")),
                        dict(page=True),dict(pages=1),dict(batch=digest("different")),
                        dict(keep=True,extra="duplicate"),dict(request=dict(original[a][-1]["request"],ad_group_id="999"))):
            self.db.ledger=deepcopy(original)
            self.rewrite(a,**changes)
            with self.assertRaises(InvalidEvidence):
                self.read(archive.WORDS)
        for missing in (a,b):
            self.db.ledger=deepcopy(original)
            del self.db.ledger[missing]
            with self.assertRaises(InvalidEvidence):
                self.run_capture()
        self.db.ledger=original
        self.db.timely=False
        with self.assertRaises(InvalidEvidence):
            self.read(archive.WORDS)
        self.assertEqual(self.reader._tool.call_count,3)

    def test_sibling_verification_precedes_any_search_term_request(self):
        for child in (None,OUTSIDE):
            self.reader._tool.reset_mock()
            self.roster=make([ad(),ad(2,child)])
            with self.assertRaisesRegex(InvalidEvidence,"group_roster_not_exclusive"):
                self.run_capture()
            self.reader._tool.assert_called_once()
        del self.members[DAY,OTHER]
        self.roster=make([ad(),ad(2,OTHER)])
        with self.assertRaisesRegex(InvalidEvidence,"group_roster_not_exclusive"):
            self.run_capture()
        self.assertFalse(self.db.writes)
        self.assertTrue(all(c.args[1]["toolId"]==archive.AD_PRODUCT for c in self.reader._tool.call_args_list))

    def test_damaged_transaction_readback_rolls_back_both_pages(self):
        seed_only=deepcopy(self.db.ledger)
        for kind in (archive.ROSTER,archive.WORDS):
            self.db.probes.clear()
            self.db.damage_on=(kind,1)
            with self.assertRaises(InvalidEvidence):
                self.run_capture()
            self.assertEqual(self.db.ledger,seed_only)
            self.assertFalse(self.db.active)

    def test_postcommit_verification_failure_is_recoverable_without_another_action(self):
        self.db.damage_on=(archive.WORDS,2)
        with self.assertRaises(InvalidEvidence):
            self.run_capture()
        self.assertEqual(len(self.db.ledger),3)
        self.assertFalse(self.run_capture()["created"])
        self.assertEqual(self.reader._tool.call_count,2)
        self.assertEqual(self.db.writes,[archive.AD_PRODUCT,archive.TERM])

    def test_pinned_release_clock_and_full_store_evidence_prevent_duplicate_work(self):
        self.db.blocked=True
        with self.assertRaisesRegex(InvalidEvidence,"group_history_busy"):
            self.run_capture()
        self.db.blocked=False
        self.period.return_value={DAY:("sealed",)}
        with self.assertRaisesRegex(InvalidEvidence,"group_words_already_covered"):
            self.run_capture()
        self.period.return_value={}
        self.selected.return_value={DAY:dict(row_count=0)}
        with self.assertRaisesRegex(InvalidEvidence,"group_roster_not_eligible"):
            self.run_capture()
        self.selected.return_value={}
        self.links.return_value=({},{DAY:replace(self.ref,reason="empty_profile_unproven")},{})
        with self.assertRaisesRegex(InvalidEvidence,"group_roster_not_eligible"):
            self.run_capture()
        self.links.return_value=({},{DAY:self.ref},{})
        changed=dict(self.ctx,batches={DAY:digest("changed")})
        self.current.side_effect=[self.ctx,changed]
        with self.assertRaisesRegex(InvalidEvidence,"group_archive_changed"):
            self.run_capture()
        self.reader._tool.assert_not_called()
        self.assertFalse(self.db.active)

    def test_new_whole_group_report_during_collection_aborts_before_copy(self):
        self.period.side_effect=[{},{DAY:("late",)}]
        with self.assertRaisesRegex(InvalidEvidence,"group_words_already_covered"):
            self.run_capture()
        self.assertEqual(self.reader._tool.call_count,2)
        self.assertFalse(self.db.writes)
        self.assertFalse(self.db.active)

    def test_full_account_native_and_mcp_use_their_own_click_proof_and_only_fetch_words(self):
        ref=replace(self.ref,state="captured",source="response",batch_id=digest("ad"),scope_id="ad-scope")
        for extra,table in (({},"v6.dwd_ad_product_daily"),({DAY:dict(capture_id=digest("cap"))},
                                                        "lx_source.product_day_item")):
            self.links.return_value=({KEY:([CHILD],[CHILD])},{DAY:ref},extra)
            self.db.clicks=False
            with self.assertRaisesRegex(InvalidEvidence,"no_group_clicks"):
                self.run_capture(None)
            self.assertIn(table,self.db.controls[-1][0])
        self.reader._tool.assert_not_called()
        self.db.clicks=True
        report=self.run_capture(None)
        self.assertEqual(report["roster"],"existing_account")
        self.assertFalse(self.run_capture(None)["created"])
        self.assertEqual(self.db.writes,[archive.TERM])
        self.reader._tool.assert_called_once()
