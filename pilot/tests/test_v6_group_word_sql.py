"""Offline SQL binding tests plus an optional read-only isolated-PG fixture."""
from datetime import timedelta
from decimal import Decimal
import os
import unittest
from unittest.mock import MagicMock

from lx_contract import strict_loads
from test_v6_group_words import AT,CID,DAY,GID,SCOPE,packet,page
import v6_group_word_sql as bridge
import v6_group_words as words
import v6_mcp_terms as terms
import v6_product_terms as products
from v6_metrics import InvalidEvidence
from v6_store import canonical,digest
from v6_term_seal import _ITEM


ACCOUNT=digest("untargeted")
TARGET=digest("authorized group day")
STORE=SCOPE[0]
NEXT=DAY+timedelta(days=1)
PREFIX=digest("stable")
TERM="  Shower  Head "
CHILD="B0QA000014"
COLS=_ITEM.split(",")


def source(**changes):
    packet_bytes=packet(DAY,text=TERM)[0]
    pages,_=words.replay(SCOPE,DAY,[(AT,page(),packet_bytes)],CID,GID)
    row=dict(zip(COLS,pages[0][3][0],strict=True))
    row.update(capture_id=TARGET)
    row.update(changes)
    return tuple(row[k] for k in COLS)


def listing():
    # Obtain the product listing SQL directly, with the real options and alias.
    db=MagicMock()
    params=dict(ids=[ACCOUNT,TARGET],dates=[DAY,NEXT],store=STORE,prefix=PREFIX,
                ad="SP",campaign=CID,group=GID,exact=True,search=TERM,limit=1,offset=0,term=None)
    links={(day,CID,GID):([CHILD],[CHILD]) for day in (DAY,NEXT)}
    product=dict(search_mode="exact",match_type="ALL",shared="ALL",min_cost=None)
    products._listing(db,params,dict(product=product,links=links))
    sql,args=db.execute.call_args.args
    return sql,args,links


class Overlay(unittest.TestCase):
    def test_no_rows_no_query_changes_or_additional_parameters(self):
        for rows in (None,[],()):
            for sql in (listing()[0],terms._DAILY,terms._LIST):
                self.assertEqual(bridge.overlay(sql,rows),(sql,{}))
            self.assertEqual(bridge.overlay(terms._TARGETS,rows,target=True),(terms._TARGETS,()))

    def test_all_mapped_queries_keep_full_group_grain_and_original_window(self):
        sql,args,_=listing()
        for statement in (sql,terms._DAILY,terms._LIST):
            combined,bindings=bridge.overlay(statement,[source()])
            self.assertEqual(len(bindings),1)
            self.assertFalse(set(bindings)&set(args))
            name,=bindings
            self.assertIn("jsonb_to_recordset(%("+name+")s::jsonb)",combined)
            self.assertEqual(combined.count("UNION ALL"),1)
            self.assertEqual(combined.count("lx_source.term_item"),1)
            self.assertEqual(combined.count("capture_id=ANY(%(ids)s::text[])"),2)
            self.assertEqual(combined.count("store_id=%(store)s"),3)
            self.assertIn('query_raw COLLATE "C"',combined)
            left,right=statement.split("lx_source.term_item")
            self.assertTrue(combined.startswith(left))
            self.assertTrue(combined.endswith(right))
            self.assertIn("sales numeric, orders bigint",combined)
            self.assertIn("impressions bigint",combined)
            self.assertIn("page_no integer, row_no integer",combined)
            self.assertNotIn("SELECT * FROM lx_source.term_item",combined)
            self.assertNotIn(TARGET,combined)
            self.assertNotIn(TERM,combined)
            if statement!=terms._DAILY:
                self.assertIn(terms._ORDER,combined)
            else:
                self.assertIn(terms._TERM_ID,combined)
                self.assertIn("ROLLUP(report_day)",combined)

    def test_record_order_nulls_decimals_and_injection_are_preserved_as_data(self):
        cost=Decimal("9007199254740993.123456789012345678")
        raw=" 空格 ’％_ '; DROP TABLE fake; -- %(store)s "
        item=source(query_raw=raw,cost=cost,sales=Decimal("1.40"),orders=2,units=None,
                    campaign_name='name "here"',target_text="x\\y",acos=None)
        combined,bindings=bridge.overlay(terms._DAILY,[item])
        body,=bindings.values()
        self.assertNotIn("DROP TABLE",combined)
        self.assertNotIn('name "here"',combined)
        self.assertIn(str(cost),body)
        copied,=strict_loads(body)
        self.assertEqual(tuple(copied[k] for k in COLS),item)
        self.assertIs(type(copied["orders"]),int)
        self.assertIs(type(copied["sales"]),Decimal)
        self.assertIsNone(copied["units"])
        self.assertIsNone(copied["acos"])
        self.assertEqual(copied["query_raw"],raw)
        self.assertEqual(bridge.overlay(terms._DAILY,[source()])[0],combined)

    def test_target_rows_only_and_arguments_precede_old_positional_parameters(self):
        sql,bindings=bridge.overlay(terms._TARGETS,[source()],target=True)
        self.assertNotIn("lx_source.term_item",sql)
        self.assertNotIn("UNION",sql)
        self.assertIn("FROM jsonb_to_recordset(%s::jsonb)",sql)
        self.assertEqual(sql.count("%s"),terms._TARGETS.count("%s")+1)
        self.assertIn('AND query_raw COLLATE "C"=%s',sql)
        self.assertIn("ORDER BY cost DESC NULLS LAST,page_no,row_no LIMIT %s OFFSET %s",sql)
        self.assertIsInstance(bindings,tuple)
        body,=bindings
        self.assertEqual(strict_loads(body)[0]["capture_id"],TARGET)
        self.assertNotIn(TARGET,sql)

    def test_duplicate_in_one_group_is_invalid_but_other_group_and_day_are_not(self):
        rows=[source(),source(group_id="999"),source(capture_id=digest("another day")),source(row_no=3)]
        _,bindings=bridge.overlay(terms._DAILY,rows)
        self.assertEqual(len(strict_loads(next(iter(bindings.values())))),4)
        with self.assertRaisesRegex(InvalidEvidence,"duplicate_group_word_position"):
            bridge.overlay(terms._DAILY,[source(),source(query_raw="changed")])

    def test_malformed_source_or_sql_shape_fails_closed(self):
        for row in (source()[:-1],source(capture_id=""),source(cost=1.23),source(clicks=True),
                    source(sales=Decimal("NaN")),source(ad_type="SB"),source(campaign_id="0"),
                    source(query_raw="bad\x00text"),source(units=2**63),source(page_no=0),source(row_no=1)):
            with self.assertRaises(InvalidEvidence):
                bridge.overlay(terms._DAILY,[row])
        for sql,target in ((terms._DAILY,True),(terms._TARGETS,False),("SELECT 1",False),
                           (terms._DAILY+terms._DAILY,False),
                           (terms._LIST.replace("lx_source.term_item","lx_source.term_item_backup"),False),
                           (terms._LIST+" AND %(group_word_rows)s IS NOT NULL",False)):
            with self.assertRaises(InvalidEvidence):
                bridge.overlay(sql,[source()],target=target)


@unittest.skipUnless(os.getenv("RUIYI_V6_INTEGRATION_DSN"),"isolated PostgreSQL fixture required")
class GroupWordSQL(unittest.TestCase):
    def test_product_summary_day_totals_target_paging_and_independent_source_bounds(self):
        from v6_store import connect
        listing_sql,args,links=listing()
        selected=source(orders=2,sales=Decimal("11.239"),cost=Decimal("0.000009"))
        second=source(row_no=3,target_id="2",orders=1,sales=Decimal("33.01"),cost=Decimal("7.63"))
        rows=[selected,second,source(row_no=4,query_raw=TERM.strip()),source(row_no=5,query_raw=TERM.upper()),
              source(group_id="84"),source(store_id="OTHER"),source(capture_id=digest("not chosen"))]
        with connect(os.environ["RUIYI_V6_INTEGRATION_DSN"]) as db,db.transaction(force_rollback=True):
            self.assertRegex(db.info.dbname,r"^(?:test_[a-z0-9_]+|[a-z][a-z0-9_]*_test)$")
            db.execute("SET TRANSACTION READ ONLY")
            # All relations are inline CTEs. Never read an application's real term table.
            def run(statement,params):
                sql,bindings=bridge.overlay(statement,rows)
                sql=sql.replace("lx_source.term_item","sealed")
                base=canonical([dict(zip(COLS,source(capture_id=ACCOUNT),strict=True))])
                cte=f"WITH sealed AS (SELECT * FROM jsonb_to_recordset(%(base_rows)s::jsonb) AS v({bridge._SPEC})), scoped AS"
                sql=sql.replace("WITH scoped AS",cte,1)
                return db.execute(sql,{**params,**bindings,"base_rows":base}).fetchall()
            entry,=run(listing_sql,args)
            self.assertEqual(entry[0],1)
            item=products._decorate(entry[1:],PREFIX,SCOPE[2],links)
            self.assertEqual((item["source_rows"],item["observed_days"],item["linked_dates"]),(3,2,[str(DAY),str(NEXT)]))
            self.assertEqual((item["metrics"]["cost"],item["metrics"]["sales"],item["metrics"]["orders"]),
                             (Decimal("11.230109"),Decimal("103.739"),4))
            self.assertEqual(item["term_id"],digest(":".join([PREFIX,"SP",CID,GID,TERM])))
            daily=run(terms._DAILY,dict(args,term=item["term_id"]))
            self.assertEqual([d[0] for d in daily],[None,DAY,NEXT])
            self.assertEqual([d[5] for d in daily],[3,1,2])
            self.assertEqual(terms._term(daily[0][1:],PREFIX,SCOPE[2])["metrics"],item["metrics"])
            target,values=bridge.overlay(terms._TARGETS,rows,target=True)
            def lookup(offset,cap=TARGET):
                return db.execute(target,values+(STORE,cap,"SP",CID,GID,TERM,1,offset)).fetchall()
            self.assertEqual(lookup(0)[0][3:6],("2",1,3))
            self.assertEqual(lookup(1)[0][3:6],("999",1,2))
            self.assertEqual(lookup(2),[])
            self.assertEqual(lookup(0,ACCOUNT),[])
