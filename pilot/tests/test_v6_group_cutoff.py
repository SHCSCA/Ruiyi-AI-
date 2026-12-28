"""Group report pinning with immutable synthetic receipts and independent intake clocks."""
from datetime import timedelta
import os
from unittest import TestCase,skipUnless
from unittest.mock import patch

import test_v6_group_archive as fx
from test_v6_group_archive import DAY,CID,GID,KEY,CHILD,OTHER,NOW,SCOPE,PROFILE
from v6_campaigns import Options
import v6_group_archive as archive
import v6_group_sources as sources
import v6_group_review as review
import v6_lingxing_pg as pg
from v6_metrics import PT,InvalidEvidence
from v6_release import manifest_hash
from v6_store import canonical,digest


TICK=timedelta(microseconds=1)
CUT=NOW+10*TICK
LATER=CUT+TICK


class Ledger:
    """Replay the existing fixture. Only the new receipt-time predicate is simulated."""
    def __init__(self,db):
        self.db=db
        self.stamps={}
        self.calls=[]

    def transaction(self):
        return self.db.transaction()

    def execute(self,sql,args=None):
        if "later.received_at>%s" not in sql:
            return self.db.execute(sql,args)
        through,roster,words=args[-3:]
        assert (roster,words)==(archive.ROSTER,archive.WORDS)
        assert "later.xmin=src.xmin" in sql and "NOT EXISTS" in sql
        assert "later.attrs->>'manifest'=src.attrs->>'manifest'" in sql
        for field in ("day","campaign","group"):
            assert f"later.attrs->>'{field}'=src.attrs->>'{field}'" in sql
        self.calls.append((args[3],through))
        rows=self.db.execute(sql,args[:-3])
        def visible(row):
            rid,_,_,meta,_,_=row
            transaction=self.stamps[rid][1]
            for other,(at,tx) in self.stamps.items():
                other_meta=self.db.ledger[other][-1]
                if at<=through or any(meta[k]!=other_meta[k] for k in ("day","campaign","group")):
                    continue
                if transaction==tx or (meta["kind"],meta["manifest"])==(other_meta["kind"],other_meta["manifest"]):
                    return False
            return True
        return [r for r in rows if visible(r)]


class FrozenDates(TestCase):
    def setUp(self):
        case=self.case=fx.GroupArchive()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.ctx=case.ctx
        self.ctx["manifest_sha256"]=manifest_hash("preview",self.ctx["store_id"],self.ctx["scope_id"],self.ctx["batches"])
        self.enterContext(patch.object(pg,"bound",return_value=SCOPE))
        self.enterContext(patch.object(review.focus,"active",return_value=True))
        self.db=Ledger(case.db)
        self.opts=Options(child_asin=CHILD,ad_type="SP",campaign_id=CID,ad_group_id=GID,profile_id=PROFILE)
        q=archive.roster.parameters(PROFILE,DAY,1,CID,GID)
        seed=archive.seeds(case.primary[0],CID,GID)
        pages,_=archive.roster.replay(SCOPE,DAY,[(NOW,q,case.roster[0])],CID,GID,seed)
        self.roster,=archive.persist(case.db,self.ctx,archive.ROSTER,KEY,pages,(CHILD,case.primary))
        self.db.stamps[self.roster]=(CUT-TICK,20)
        self.words=self.store_words(GID,fx.sample(201),20)
        self.db.stamps[self.words[0]]=(CUT,20)
        self.db.stamps[self.words[1]]=(LATER,20)
        self.case.reader._tool.assert_not_called()

    def store_words(self,gid,parts,transaction):
        packets=[(NOW,archive.words.parameters(PROFILE,DAY,no,CID,gid),raw)
                 for no,(raw,_) in enumerate(parts,1)]
        pages,_=archive.words.replay(SCOPE,DAY,packets,CID,gid)
        ids=archive.persist(self.case.db,self.ctx,archive.WORDS,(DAY,CID,gid),pages)
        for rid in ids:
            self.db.stamps[rid]=(CUT,transaction)
        return ids

    def read(self,kind,through=None):
        return archive._read(self.db,self.ctx,kind,[DAY],CID,GID,through=through)

    def test_never_read_the_first_page_or_paired_roster_alone(self):
        # All response clocks precede CUT. The second insert does not.
        self.assertEqual(self.read(archive.WORDS,CUT),{})
        self.assertEqual(self.read(archive.ROSTER,CUT),{})
        self.assertEqual(self.read(archive.ROSTER,LATER)[KEY].ids,(self.roster,))
        complete=self.read(archive.WORDS,LATER.astimezone(PT))[KEY]
        self.assertEqual((complete.ids,len(complete.rows)),(self.words,201))
        self.assertEqual(complete.seen,NOW)
        self.assertEqual(self.db.calls[-1],(archive.WORDS,LATER))
        self.assertEqual(self.read(archive.WORDS)[KEY],complete)
        self.assertEqual(self.read(archive.WORDS,CUT),{})

    def test_manifest_keeps_pages_together_across_different_write_transactions(self):
        self.db.stamps[self.roster]=(CUT,1)
        self.db.stamps[self.words[0]]=(CUT,2)
        self.db.stamps[self.words[1]]=(LATER,3)
        self.assertEqual(self.read(archive.WORDS,CUT),{})
        self.assertEqual(self.read(archive.ROSTER,CUT)[KEY].ids,(self.roster,))
        self.assertEqual(len(self.read(archive.WORDS,LATER)[KEY].rows),201)

    def test_bound_group_and_daily_token_do_not_change_on_other_inserts(self):
        sibling=(DAY,CID,"99")
        self.store_words("99",[fx.packet(DAY,ad_group_id="99")],30)
        links={KEY:([CHILD],[CHILD]),sibling:([CHILD],[CHILD])}
        products=dict(links=links)
        before=sources.combine(self.db,self.ctx,products,{},through=CUT)
        self.assertEqual(before[DAY][3],1)
        self.assertEqual(set(products["group_words"]),{sibling})
        self.assertEqual(sources.calendar(products,before).counts[DAY],(2,1))
        after=sources.combine(self.db,self.ctx,products,{},through=LATER)
        self.assertEqual(after[DAY][3],202)
        self.assertNotEqual(before[DAY][0],after[DAY][0])
        self.assertEqual(sources.combine(self.db,self.ctx,products,{},through=CUT),before)
        self.assertEqual({row[7] for row in products["group_rows"]},{"99"})
        self.assertFalse(sources.choose(self.db,self.ctx,{KEY},{},through=CUT))
        # A sealed empty account day still has priority over every group.
        account={DAY:(digest("whole"),digest("control"),NOW,0,"empty")}
        self.assertIs(sources.combine(self.db,self.ctx,products,account,through=LATER),account)
        self.assertNotIn("group_rows",products)
        self.assertNotIn("group_words",products)

    def test_cutoff_is_not_an_authorization_override_for_new_child_conflicts(self):
        def extended():
            links={}
            return sources.extend(self.db,self.ctx,PROFILE,[DAY],self.opts,links,
                                  {DAY:self.case.ref},{},through=LATER)
        self.assertIn(KEY,extended())
        self.case.seed(9,OTHER)
        with self.assertRaisesRegex(InvalidEvidence,"missing_group_roster_seed"):
            extended()
        with self.assertRaisesRegex(InvalidEvidence,"missing_group_roster_seed"):
            self.read(archive.ROSTER,LATER)

    def test_review_uses_one_instant_for_both_lookups_and_keeps_real_time_veto(self):
        items=[dict(campaign_id=CID,ad_group_id=GID,configuration_only=False)]
        def hints(at):
            with patch.object(review.products,"focus_links",return_value=({},{DAY:self.case.ref},{})), \
                 patch.object(review.terms,"_period",return_value={}):
                review.attach(self.db,self.ctx,PROFILE,[DAY],self.opts,items,
                              {(CID,GID):[(DAY,dict(clicks=2))]},{DAY:dict(targeted_children=1)},through=at)
            return items[0]["review"]
        self.assertEqual(hints(CUT)["linked_dates"],[])
        hit=hints(LATER)
        self.assertEqual((hit["linked_dates"],hit["term_dates"],hit["shared_dates"]),([str(DAY)],)*3)
        self.assertEqual(self.db.calls[-2:],[(archive.ROSTER,LATER),(archive.WORDS,LATER)])
        self.db.stamps[self.roster]=(CUT-TICK,18)
        self.assertEqual(hints(CUT)["linked_dates"],[str(DAY)])
        self.assertEqual(hints(CUT)["term_dates"],[])
        self.case.seed(9,OTHER)
        self.assertEqual(hints(LATER)["status"],"unavailable")

    def test_invalid_timestamp_cannot_exclude_validation_or_damaged_content(self):
        for bad in (str(CUT),CUT.replace(tzinfo=None),DAY,True):
            with self.assertRaises(InvalidEvidence):
                self.read(archive.WORDS,bad)
        self.case.db.timely=False
        with self.assertRaises(InvalidEvidence):
            self.read(archive.WORDS,LATER)
        self.case.reader._tool.assert_not_called()


@skipUnless(os.getenv("RUIYI_V6_INTEGRATION_DSN"),"requires an isolated PostgreSQL fixture")
class GroupCutoffSQL(TestCase):
    def test_page_and_paired_transaction_visibility_in_read_only_postgres(self):
        from v6_store import connect
        setup=FrozenDates()
        self.addCleanup(setup.doCleanups)
        setup.setUp()
        stamps=setup.db.stamps
        class Inline:
            def execute(self,sql,args):
                # Reproduce only the synthetic rows and transaction identities.
                # No application data is read and no table is created.
                records=[]
                for rid,(origin,tool,at,body,sha,attrs) in setup.case.db.ledger.items():
                    if rid not in stamps:
                        continue
                    inserted,tx=stamps[rid]
                    records.append(dict(receipt_id=rid,store_id=SCOPE[0],origin=origin,object_name=tool,
                                        acquired_at=at.isoformat(),received_at=inserted.isoformat(),
                                        attrs=attrs,bytes=body.hex(),tx=tx,byte_sha256=sha))
                cte="""WITH synthetic AS (
                    SELECT s.*,decode(s.bytes,'hex') AS content,s.tx AS xmin
                    FROM jsonb_to_recordset(%s::jsonb) AS s(
                    receipt_id text,store_id text,origin text,object_name text,acquired_at timestamptz,
                    received_at timestamptz,attrs jsonb,bytes text,tx bigint,byte_sha256 text)) """
                sql=sql.replace("lx_source.receipt","synthetic").replace("statement_timestamp()","%s::timestamptz")
                return db.execute(cte+sql,(canonical(records),LATER,*args))
        def lookup(kind,through):
            return archive._entries(Inline(),setup.ctx,kind,[DAY],CID,GID,permitted={KEY},through=through)
        with connect(os.environ["RUIYI_V6_INTEGRATION_DSN"]) as db,db.transaction(force_rollback=True):
            self.assertRegex(db.info.dbname,r"^(?:test_[a-z0-9_]+|[a-z][a-z0-9_]*_test)$")
            db.execute("SET TRANSACTION READ ONLY")
            self.assertEqual(lookup(archive.ROSTER,CUT),{})
            self.assertEqual(lookup(archive.WORDS,CUT),{})
            self.assertEqual([p[0] for p in lookup(archive.WORDS,LATER)[KEY]],list(setup.words))
            stamps[setup.roster]=(CUT,1)
            stamps[setup.words[0]]=(CUT,2)
            self.assertEqual(lookup(archive.ROSTER,CUT)[KEY][0][0],setup.roster)
            self.assertEqual(lookup(archive.WORDS,CUT),{})
