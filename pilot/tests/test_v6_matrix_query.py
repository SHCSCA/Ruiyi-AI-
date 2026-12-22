"""Scope and equivalence tests for the large-window matrix SQL."""
from datetime import date, timedelta
from decimal import Decimal
import os
import unittest
from unittest.mock import MagicMock, patch

import v6_read as read
from v6_metrics import InvalidEvidence

DSN = os.environ.get("RUIYI_V6_INTEGRATION_DSN")
START = date(2026,1,1)
RELEASE = read.Release("TEST","scope",71,START,START+timedelta(days=364),44,{},
                       {"currency":"USD","days":365})
ALL = read.Filters.parse(None,None,None,False,category="ALL")


def cursor(rows):
    c=MagicMock()
    c.fetchall.return_value=rows
    return c


class MatrixQuery(unittest.TestCase):
    def test_scope_and_order_survive_two_queries(self):
        keys=["unassigned:A","parent:A"]
        metrics=tuple(range(1,len(read._KEYS)+1))
        db=MagicMock()
        db.execute.side_effect=[cursor([(12,key) for key in keys]),
            cursor([(keys[1],"B",5,["A"],*metrics),(keys[0],"A",1,[None],*metrics)])]
        total,rows=read._page(db,RELEASE,ALL,"parent",3,2,"","spend",True,None)
        self.assertEqual(total,12)
        self.assertEqual([r["group_key"] for r in rows],keys)
        self.assertEqual([r["position"] for r in rows],[5,6])
        self.assertEqual([r["parents"] for r in rows],[[None],["A"]])
        self.assertEqual([rows[0][k] for k in read._KEYS],list(metrics))
        sql,args=db.execute.call_args_list[0].args
        self.assertIn("sum(d.spend)",sql)
        self.assertIn('group_key COLLATE "C" ASC',sql)
        self.assertNotIn("DISTINCT d.report_date",sql)
        self.assertEqual(args[-2:],(5,6))
        members,params=db.execute.call_args_list[1].args
        self.assertIn("d.parent_asin=ANY",members)
        self.assertIn("d.parent_asin IS NULL AND d.child_asin=ANY",members)
        self.assertNotIn("unnest",members)
        self.assertEqual(params[-2:],(["A"],["A"]))
        self.assertEqual(args[:-2],params[:-2])
        for query in [sql,members]:
            self.assertIn("d.batch_id=r.batch_id AND d.report_date=r.report_date",query)

    def test_skip_unsafe_sorts_filters_and_nested_queries(self):
        base=dict(db=None,release=RELEASE,filters=ALL,level="parent",page=1,page_size=25,search="",
                  sort="amount",descending=True,reference=None)
        with patch.object(read,"_parent_page",return_value="narrow"), \
             patch.object(read,"_general_page",return_value="all"):
            self.assertEqual(read._page(**base),"narrow")
            for changes in [dict(sort="acos"),dict(search="old title"),dict(search="A%_"),
                            dict(level="child"),dict(reference="provider"),dict(page_size=500),
                            dict(limits={"acos_min":Decimal("17.80")}),
                            dict(filters=read.Filters.parse(None,None,None,False,category="shower")),
                            dict(filters=read.Filters.parse("A",None,None,False)),
                            dict(filters=read.Filters.parse(None,None,None,True))]:
                self.assertEqual(read._page(**{**base,**changes}),"all")

    def test_empty_or_damaged_page(self):
        db=MagicMock()
        db.execute.side_effect=[cursor([(17,None)])]
        self.assertEqual(read._page(db,RELEASE,ALL,"parent",2,25,"","amount",True,None),(17,[]))
        db.execute.side_effect=[cursor([(17,"parent:A")]),cursor([])]
        with self.assertRaisesRegex(InvalidEvidence,"page_scope_mismatch"):
            read._page(db,RELEASE,ALL,"parent",1,1,"","amount",True,None)

    def test_label_lookup_uses_only_exact_winning_facts(self):
        db=MagicMock()
        db.execute.side_effect=[cursor([("child:C",None,None,None,None,["historical","recent"])])]
        result=read._labels(db,RELEASE,ALL,"child",["child:C"])
        self.assertEqual(result["child:C"]["seller_skus"],["historical","recent"])
        query,args=db.execute.call_args.args
        self.assertNotIn("raw_payload",query.split("latest AS MATERIALIZED")[0])
        self.assertIn("d.child_asin=ANY",query)
        self.assertNotIn("d.parent_asin IS NULL",query)
        self.assertEqual(args[-3:],(["C"],"TEST","scope"))
        for key in ("store_id","scope_id","report_date","batch_id","child_asin"):
            self.assertIn("t."+key+"=",query)
        with self.assertRaisesRegex(InvalidEvidence,"label_scope_mismatch"):
            read._label_result([("parent:X",None,None,None,None,None)],["parent:Y"])
        with self.assertRaisesRegex(InvalidEvidence,"group_key"):
            read._labels(db,RELEASE,ALL,"parent",["child:C"])


@unittest.skipUnless(DSN,"isolated PostgreSQL required")
class MatrixQueryPG(unittest.TestCase):
    def test_original_and_narrow_paths_agree_across_moves_ties_and_missing_values(self):
        from test_v6_store import STORE,SID,item,page
        import v6_store
        import v6_release
        from v6_reconcile import compare_repeated_day
        db=self.enterContext(v6_store.connect(DSN))
        self.assertRegex(db.info.dbname,r"^(?:test_[a-z0-9_]+|[a-z][a-z0-9_]*_test)$")
        self.enterContext(db.transaction(force_rollback=True))
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        v6_store.install(db,STORE,SID)
        v6_release.install(db)
        now=db.execute("SELECT clock_timestamp()").fetchone()[0]
        end=now.date()-timedelta(days=4)
        start=end-timedelta(days=29)
        batches={}
        def make(child,parent,i):
            return {**item(child),"parent_asins":[dict(sid=SID,parent_asin=parent)] if parent else [],
                    "amount":"15.100","clicks":1 if i!=6 else None,"item_name":"new" if i else "old",
                    "small_image_url":"https://example.com/"+child,
                    "price_list":[dict(seller_sku="old" if not i else "new"),dict(seller_sku="new")]}
        for i in range(30):
            d=start+timedelta(days=i)
            rows=[make("A","P",i),make("B","Q",i),make("P",("P","Q",None)[i%3],i),make("C",None,i)]
            ids=[v6_store.ingest(db,STORE,SID,[page(rows,day=str(d),
                at=(now-timedelta(seconds=age)).isoformat())])["batch"] for age in (25,10)]
            self.assertEqual(compare_repeated_day(db,STORE,*ids)["outcome"],"matched")
            batches[d]=ids[0]
        scope=v6_release.product_scope(SID)
        release=v6_release.append(db,STORE,scope,batches)
        ctx=read._release(db,STORE,scope,release["release_id"],start,end,"preview")
        for sort in ("amount","spend"):
            for descending in (True,False):
                for p in (1,2,3):
                    args=db,ctx,ALL,"parent",p,2,"",sort,descending,None
                    full=read._general_page(*args)
                    short=read._page(*args)
                    self.assertEqual(short,full)
                    self.assertEqual(v6_store.canonical(short),v6_store.canonical(full))
                    keys=[r["group_key"] for r in short[1]]
                    self.assertEqual(read._labels(db,ctx,ALL,"parent",keys),
                                     read._general_labels(db,ctx,ALL,"parent",keys))
        mixed=["parent:P","unassigned:P","unassigned:C"]
        labels=read._labels(db,ctx,ALL,"parent",mixed)
        self.assertEqual(labels,read._general_labels(db,ctx,ALL,"parent",mixed))
        self.assertEqual(labels["parent:P"]["seller_skus"],["new","old"])
        self.assertEqual(labels["unassigned:P"]["seller_skus"],["new"])
        self.assertEqual(labels["parent:P"]["small_image_url"],"https://example.com/A")
        self.assertEqual(read._labels(db,ctx,ALL,"child",["child:P"]),
                         read._general_labels(db,ctx,ALL,"child",["child:P"]))
        _,rows=read._page(db,ctx,ALL,"parent",1,10,"old","amount",True,None)
        p,=[r for r in rows if r["group_key"]=="parent:P"]
        self.assertEqual((p["amount"],p["days"],p["clicks"]),(Decimal("604"),30,None))
