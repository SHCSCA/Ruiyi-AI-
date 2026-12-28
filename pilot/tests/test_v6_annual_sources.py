"""An offline inventory never writes a seal or turns partial sources into a full day."""
from datetime import date, timedelta
import json
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import v6_annual_sources as source
from v6_lingxing_read import TERM, business, request
from v6_metrics import InvalidEvidence, bounds
from v6_store import canonical, digest


SCOPE=("GOTONOVO-US",52,"775512398")
LAST=date(2026,12,15)
DAY=timedelta(days=1)
FIRST=LAST-364*DAY
CTX=dict(store_id=SCOPE[0],sid=SCOPE[1],stage="preview",closed_through=LAST,
         published=bounds(LAST)[1]+timedelta(hours=3))


def term_pages(day,*,empty=False,live=False):
    stamp=bounds(day)[0 if live else 1]+timedelta(minutes=15)
    filters=request(TERM,SCOPE[2],day,day)
    del filters["page"]
    totals=dict(impressions=4,clicks=1,spends="0.01",orders=0,sales="0",ad_units=0)
    row=dict(totals,profile_id=SCOPE[2],store_name=SCOPE[0],store_country="US",campaign_id="82",
             ad_group_id="83",sponsored_type="sp",ads_object="keyword",keyword_id="999",
             record_id="private-id",key="key",query="private term")
    n=int(not empty)
    payload=dict(code=1,success=True,recordsFiltered=n,data=[] if empty else [totals,row])
    projections=[list(r[:4]) for r in business(payload,TERM,SCOPE[0],SCOPE[2],day,day)]
    body=canonical(dict(code=1,success=True,data=payload)).encode()
    attrs=dict(at=stamp.isoformat(),query=dict(filters,page=1))
    sha=digest(body)
    oid=digest(canonical([SCOPE[0],"lingxing-mcp",TERM,sha,attrs]))
    key=digest(canonical([*SCOPE,TERM,filters,[[stamp.isoformat(),sha]]]))
    header=(filters,"empty" if empty else "checked",n,1,stamp,stamp,True,n)
    return key,header,[(1,n,oid,body,sha,stamp,attrs,True,projections)]


class Annual(unittest.TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.candidates=[]
        self.raw={}
        self.ref={}
        self.readonly=True
        self.enterContext(patch.object(source,"bound",return_value=SCOPE))
        self.enterContext(patch.object(source.terms,"seal",side_effect=AssertionError("read only")))

        def execute(sql,args=None):
            self.assertRegex(sql.strip(),r"^(SELECT|WITH) ")
            if sql==source._UNSEALED:
                self.assertEqual(args,(*SCOPE,TERM,FIRST,LAST))
                return SimpleNamespace(fetchall=lambda:self.candidates)
            if sql==source.terms._CAPTURE:
                self.assertEqual(args[:3],SCOPE)
                return SimpleNamespace(fetchone=lambda:self.raw[args[3]][0])
            if sql==source.terms._PAGES:
                self.assertEqual((args[0],args[2]),(SCOPE[0],TERM))
                return self.raw[args[1]][1]
            self.assertIn("transaction_read_only",sql)
            return SimpleNamespace(fetchone=lambda:(self.readonly,))
        self.db.execute.side_effect=execute
        def listing(ids):
            for day in source.days(FIRST,LAST):
                for i in ids:
                    for variant in (("keyword","target") if i in (10,15) else ("",)):
                        options=self.ref.get((day,i,variant),{})
                        yield source.ads.Batch(day,source.PATHS[i],variant,**options)
        self.sp=self.enterContext(patch.object(source.ads,"select_batches",
                                               side_effect=lambda *a:dict(enumerate(listing((6,10))))))
        self.sb=self.enterContext(patch.object(source.archive,"daily",
                                               side_effect=lambda *a:list(listing((11,15)))))

    def test_original_empty_extracted_and_two_required_variants(self):
        good=dict(state="captured",source="response",rows=4,first_received_at=bounds(LAST)[1])
        empty=dict(good,state="empty",rows=0)
        self.ref[LAST,6,""]=dict(good,source="extracted")
        self.ref[LAST-DAY,6,""]=dict(good,first_received_at=bounds(LAST-DAY)[0])
        self.ref[LAST-2*DAY,6,""]=dict(good,state="unprojected")
        self.ref[LAST,11,""]=empty
        self.ref[LAST,10,"keyword"]=good
        self.ref[LAST,15,"keyword"]=good
        self.ref[LAST,15,"target"]=empty
        self.ref[FIRST,10,"keyword"]=dict(good,state="conflict")
        self.ref[FIRST,10,"target"]=good
        report=source.inventory(self.db,CTX,SCOPE,FIRST,LAST)
        self.sp.assert_called_once_with(self.db,CTX,FIRST,LAST,SCOPE[2],[source.PATHS[6],source.PATHS[10]])
        self.assertEqual(self.sb.call_args.args[2],source.ads.Scope(FIRST,LAST,SCOPE[2],ad_type="SB"))
        self.assertEqual(self.sb.call_args.args[3],[11,15])
        self.assertEqual(report["mcp_unsealed_terms"],{})
        legacy=report["openapi"]
        self.assertEqual(legacy["6"]["extracted_only"]["rows"],4)
        self.assertEqual(legacy["6"]["intraday_only"]["dates"],[str(LAST-DAY)])
        self.assertEqual(legacy["6"]["unprojected"]["days"],1)
        self.assertEqual(legacy["10"]["partial"]["dates"],[str(LAST)])
        self.assertEqual(legacy["10"]["conflict"]["dates"],[str(FIRST)])
        self.assertEqual(legacy["11"]["empty"]["days"],1)
        self.assertEqual(legacy["15"]["captured"],dict(days=1,dates=[str(LAST)],rows=4))
        for counts in legacy.values():
            self.assertEqual(sum(group["days"] for group in counts.values()),365)
            self.assertEqual(len({day for group in counts.values() for day in group["dates"]}),365)

    def test_full_term_replay_no_promotions_or_private_fields(self):
        for i in range(6):
            day=FIRST+i*DAY
            key,header,pages=term_pages(day,empty=i==1,live=i==2)
            if i==3:
                pages=[]
            self.raw[key]=(header,pages)
            self.candidates.append((day,key,i==4,i==5))
        data=source.inventory(self.db,CTX,SCOPE,FIRST,LAST)
        for i,state in enumerate(("recoverable","recoverable_empty","intraday_only","invalid","conflict",
                                  "already_sealed_day")):
            self.assertEqual(data["mcp_unsealed_terms"][state]["dates"],[str(FIRST+i*DAY)])
        self.assertEqual(data["mcp_unsealed_terms"]["recoverable"]["rows"],1)
        self.assertEqual(data["mcp_unsealed_terms"]["recoverable_empty"]["rows"],0)
        text=json.dumps(data)
        for key in (*self.raw,SCOPE[0],SCOPE[2],"private term","private-id"):
            self.assertNotIn(key,text)

    def test_wrong_scope_or_non_closed_window_rejected(self):
        for ctx,first,last in ((dict(CTX,sid=53),FIRST,LAST),(dict(CTX,stage="verified"),FIRST,LAST),
                               (CTX,FIRST+DAY,LAST),(CTX,FIRST+DAY,LAST+DAY)):
            with self.assertRaises(InvalidEvidence):
                source.inventory(self.db,ctx,SCOPE,first,last)
        self.readonly=False
        with self.assertRaises(InvalidEvidence):
            source.inventory(self.db,CTX,SCOPE,FIRST,LAST)
        self.sp.assert_not_called()
        self.sb.assert_not_called()
