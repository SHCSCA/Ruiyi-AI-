"""Synthetic daily term envelopes and an in-memory, read-only PG stand-in."""
from contextlib import nullcontext
from datetime import date, timedelta
from decimal import Decimal
import json
from unittest import TestCase
from unittest.mock import patch

import v6_term_gap_audit as audit
import v6_term_seal as seal
import v6_mcp_terms as terms
from v6_metrics import InvalidEvidence, bounds
from v6_release import product_scope, days
from v6_store import canonical,digest


FIRST=date(2026,11,1)
LAST=FIRST+timedelta(days=6)
SCOPE=("GOTONOVO-US",72,"861234567899")
NOW=bounds(LAST)[1]+timedelta(days=20)
CTX=dict(store_id=SCOPE[0],sid=SCOPE[1],stage="preview",scope_id=product_scope(SCOPE[1]),
         release_id=51,published=bounds(LAST)[1]+timedelta(minutes=1),first=FIRST,last=LAST,
         closed_through=LAST,batches={d:digest(str(d)) for d in days(FIRST,LAST)})


def detail(i,query="private phrase",**changes):
    fields=dict(profile_id=SCOPE[2],store_country="US",store_name=SCOPE[0],sponsored_type="sp",
                campaign_id="711",ad_group_id="812",record_id=f"r{i}",key=f"k{i}",
                ads_object="keyword",keyword_id=str(i),query=query,keyword_text="private target",
                currency_code="USD",impressions=10,clicks=2,spends="1.000000000000000005",
                sales="7.25",orders=1,ad_units=2,cpc=None,acos="13.79",roas="7.25")
    return {**fields,**changes}


class Capture:
    def __init__(self,day,records,*,at=None):
        shop,_,profile=SCOPE
        filters=seal.request(seal.TERM,profile,day,day)
        del filters["page"]
        first=at or bounds(day)[1]+timedelta(minutes=10)
        totals={field:sum(Decimal(r[field]) for r in records)
                for field in ("impressions","clicks","spends","sales","orders","ad_units")}
        totals.update(acos=None,cpc=None,roas=None)
        self.pages=[]
        inventory=[]
        trace=[]
        for offset in range(0,max(1,len(records)),200):
            num=offset//200+1
            batch=records[offset:offset+200]
            at=first+timedelta(seconds=num-1)
            body=dict(success=True,code=1,recordsFiltered=len(records),data=[totals,*batch])
            raw=canonical(dict(success=True,code=1,data=body)).encode()
            index=[list(r[:4]) for r in seal.business(body,seal.TERM,shop,profile,day,day)]
            sha=digest(raw)
            attrs=dict(query=dict(filters,page=num),at=at.isoformat())
            oid=digest(canonical([shop,"lingxing-mcp",seal.TERM,sha,attrs]))
            self.pages.append([num,len(batch),oid,raw,sha,at,attrs,True,index])
            inventory.append([num,oid,len(batch),len(batch)])
            trace.append([at.isoformat(),sha])
        self.key=digest(canonical([*SCOPE,seal.TERM,filters,trace]))
        self.cap=(filters,"checked" if records else "empty",len(records),len(trace),first,at,True,len(records))
        self.items,self.head=seal._verify(SCOPE,day,self.key,self.cap,self.pages)
        self.selection=[day,self.key,first,at,at,len(records),len(trace),self.head[9],filters,True,inventory]


class Result(list):
    def fetchone(self):
        return self[0] if self else None

    def fetchall(self):
        return list(self)


class DB:
    def __init__(self,captures):
        self.captures={x.key:x for x in captures}
        self.read_only=False

    def transaction(self):
        return nullcontext()

    def execute(self,sql,args=()):
        if sql=="SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY":
            self.read_only=True
            return
        if not self.read_only:
            raise AssertionError("read outside snapshot")
        if sql=="SELECT clock_timestamp()":
            return Result([(NOW,)])
        if sql==terms._BATCHES:
            assert args[:3]==SCOPE and args[-1]==terms._TOOL
            return Result(x.selection for x in self.captures.values() if args[3]<=x.selection[0]<=args[4])
        if sql==seal._CAPTURE:
            assert args[:3]==SCOPE and args[4]==seal.TERM and args[5]==args[6]
            return Result([self.captures[args[3]].cap])
        assert args[0]==SCOPE[0]
        item=self.captures[args[1]]
        if sql==seal._PAGES:
            return Result(item.pages)
        if sql.startswith("SELECT "+seal._BATCH+" "):
            return Result([item.head])
        if sql.startswith("SELECT "+seal._ITEM+" ") and "ORDER BY page_no,row_no" in sql:
            return Result(item.items)
        raise AssertionError("unexpected statement")


class TermGapAudit(TestCase):
    def setUp(self):
        self.enterContext(patch.object(audit,"bound",return_value=SCOPE))
        self.enterContext(patch.object(audit,"current",return_value=CTX))

    def run_report(self,*captures,last=FIRST):
        return audit.audit(DB(captures),CTX,SCOPE,FIRST,last)

    def test_seven_days_later_independent_snapshot_and_distinct_unobserved_states(self):
        second=FIRST+timedelta(days=1)
        # 24.5 hours after midnight is still intraday on the 25-hour PT date.
        live=Capture(FIRST,[detail(1)],at=bounds(FIRST)[0]+timedelta(hours=24,minutes=30))
        ready=Capture(LAST,[detail(1)],at=NOW-timedelta(minutes=1))
        result=self.run_report(live,Capture(second,[]),ready,last=LAST)
        self.assertEqual((result["version"],result["status"],result["covered_days"],result["missing_days"]),
                         (51,"partial",3,4))
        self.assertEqual((result["rows"],result["pages"],result["combinations"]),(2,3,1))
        live,empty,missing,*_,closed=result["days"]
        self.assertEqual([v["status"] for v in (live,empty,missing,closed)],["intraday","empty","missing","ready"])
        self.assertEqual((empty["rows"],empty["pages"],empty["combinations"]),(0,1,0))
        self.assertTrue(all(missing[k] is None for k in ("rows","pages","combinations","metrics")))
        self.assertIsNone(empty["metrics"])
        self.assertEqual(self.run_report()["status"],"unavailable")
        self.assertEqual(self.run_report(Capture(FIRST,[]))["status"],"empty")
        output=json.dumps(result,allow_nan=False)
        for private in (SCOPE[0],SCOPE[2],"private phrase","private target",ready.key,ready.head[9]):
            self.assertNotIn(private,output)

    def test_one_row_uses_direct_ratios_and_preserves_unreported_values(self):
        report=self.run_report(Capture(FIRST,[detail(1)]))
        metrics=report["metrics"]
        self.assertEqual((metrics["sales"],metrics["orders"],metrics["units"]),("7.25",1,2))
        self.assertEqual((metrics["cost"],metrics["acos"]),("1.000000000000000005","13.79"))
        self.assertIsNone(metrics["cpc"])
        self.assertEqual(metrics["basis"],"source")
        self.assertIsNone(report["days"][0]["sheet_totals"]["acos"])

    def test_multiple_pages_with_repeated_totals_and_exact_combination_grain(self):
        records=[detail(i) for i in range(1,201)]
        records.extend([detail(201,"Private phrase"),detail(202,"private phrase "),
                        detail(203,ad_group_id="813"),detail(204,campaign_id="712"),
                        detail(205,sponsored_type="hsa"),detail(206,sponsored_type="sbv")])
        result=self.run_report(Capture(FIRST,records))
        self.assertEqual((result["pages"],result["rows"],result["combinations"]),(2,206,6))
        self.assertEqual(result["metrics"]["impressions"],2060)
        self.assertEqual(result["metrics"]["basis"],"ratio_of_sums")
        self.assertEqual(Decimal(result["metrics"]["cost"]),206*Decimal(records[0]["spends"]))
        self.assertEqual(result["metrics"]["cost"],result["days"][0]["sheet_totals"]["spends"])
        zeros=[detail(n,clicks=0,spends=0,sales=0) for n in (1,2)]
        ratios=self.run_report(Capture(FIRST,zeros))["metrics"]
        self.assertTrue(all(ratios[k] is None for k in ("acos","roas","cpc")))

    def test_no_fallback_or_summary_for_corrupt_seal_or_typed_projection(self):
        for damage in ("tie","clock","manifest","raw","ordinal","receipt","projection","cost","title","header"):
            cap=Capture(FIRST,[detail(1),detail(2)])
            if damage=="tie": cap.selection[9]=False
            if damage=="clock": cap.selection[4]=NOW+timedelta(seconds=1)
            if damage=="manifest": cap.selection[7]="a"*64
            if damage=="raw": cap.pages[0][3]+=b" "
            if damage=="ordinal": cap.items.reverse()
            if damage=="receipt": cap.pages[0][6]["query"]["page"]=2
            if damage=="projection": cap.pages[0][7]=False
            if damage in ("cost","title"):
                item=list(cap.items[0])
                if damage=="cost":
                    item[16]=Decimal("1.000000000000000006")
                else:
                    item[9]="private replacement"
                cap.items[0]=tuple(item)
            if damage=="header":
                cap.head=(*cap.head[:-1],dict(cap.head[-1],spends=0))
            with self.subTest(damage=damage),self.assertRaises(InvalidEvidence):
                self.run_report(cap)

    def test_requires_pinned_closed_day_and_bound_profile(self):
        for first,last in ((FIRST,LAST+timedelta(days=1)),(LAST,FIRST),(LAST+timedelta(days=1),)*2):
            with self.assertRaises(InvalidEvidence):
                audit.audit(DB([]),CTX,SCOPE,first,last)
        with self.assertRaises(InvalidEvidence):
            audit.audit(DB([]),CTX,(*SCOPE[:2],"999"),FIRST,LAST)
        with self.assertRaises(InvalidEvidence):
            audit.audit(DB([]),dict(CTX,batches={FIRST:digest("wrong")}),SCOPE,FIRST,FIRST)
