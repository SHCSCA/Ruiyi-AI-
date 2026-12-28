"""Only synthetic provider documents. No account, warehouse or transport."""
from contextlib import nullcontext
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import test_v6_focus_capture as mcp
import test_v6_focus_openapi as api
import v6_focus as focus
import v6_product_rolling_trail as trail
from v6_metrics import InvalidEvidence, PT, bounds
from v6_release import days, manifest_hash
from v6_store import canonical, digest


STORE,SID,_ = SCOPE = mcp.SCOPE
SCOPE_ID = focus.data_scope(SID)
DAY = date(2025,11,2)
FIRST = DAY-timedelta(days=3)
START = bounds(DAY)[0]+timedelta(minutes=22)
HOUR = timedelta(hours=1)
SECOND = timedelta(seconds=1)
A,B = sorted(focus.CHILDREN)[:2]
cap = trail.capture
pub = trail.publication


def document(amounts, sku=False):
    doc=api.document()
    for r in doc["data"]["list"]:
        asin=r["asins"][0]["asin"]
        n=amounts.get(asin,1)
        r.update(spend=str(n),amount=str(100*n),ad_sales_amount=str(5*n),
                 ads_sp_cost=str(n),ads_sp_sales=str(5*n),acos="0.20",tacos="0.0100",roas="5.00")
        if sku and asin==A:
            r["price_list"]=[dict(seller_sku="different",sid=SID)]
    return canonical(doc).encode()


class Rolling(TestCase):
    def setUp(self):
        self.enterContext(patch.multiple(pub,FIRST=FIRST,EFFECTIVE=FIRST+timedelta(days=1)))
        self.enterContext(patch.object(focus,"independent",return_value=True))
        self.enterContext(patch.object(trail.calendar,"bound",return_value=SCOPE))
        self.db=SimpleNamespace(info=SimpleNamespace(dbname=trail.calendar.DATABASE),
                                execute=self.execute,transaction=nullcontext)
        self.requests=[]
        self.history=[]
        self.sources={}
        self.facts={}
        self.origins={}
        self.legacy=dict(release_id=pub.ANCHOR_ID+3,batches={DAY:digest("old product")})

    def execute(self,sql,args):
        self.requests.append(sql)
        if sql==trail._PATH:
            self.assertEqual(args["version"],self.ctx["release_id"])
            self.assertEqual(args["cutoff"],self.ctx["published"])
            self.assertEqual(args["day"],DAY)
            return self.history
        if sql==trail._ORIGINS:
            self.assertEqual(args[:4],(STORE,SID,SCOPE_ID,DAY))
            return [(bid,*self.origins[bid]) for bid in args[4] if bid in self.origins]
        if sql==trail._RECEIPTS:
            bids=set(args["bids"])
            bids.update(self.sources[x][5]["original"] for x in args["bids"] if x in self.sources)
            return [(x,*self.sources[x]) for x in bids if x in self.sources]
        self.assertEqual(sql,trail._ITEMS)
        return [(key,*(row[k] for k in pub._COLS)) for key in args[0] for row in self.facts[key]]

    def add(self,hour,amounts=None,*,pointer=None,mcp_source=False,sku=False):
        at=START+hour*HOUR
        origin=cap.MCP_ORIGIN if mcp_source else cap.OPENAPI_ORIGIN
        attrs=cap._attrs(SCOPE,DAY,self.legacy,at,pointer,origin=origin)
        raw=mcp.encoded(mcp.envelope()) if mcp_source else document(amounts or {},sku)
        body=canonical(dict(original=pointer)).encode() if pointer else raw
        name=cap._POINTER if pointer else cap._OBJECTS[origin]
        sha=digest(body)
        bid=digest(canonical([STORE,origin,name,sha,attrs]))
        self.sources[bid]=(origin,name,at,body,sha,attrs,self.legacy["batches"][DAY])
        rows=cap._decode(SCOPE,DAY,attrs["query"],raw,origin,projected=True)[1]
        key=digest(canonical([SCOPE_ID,str(DAY),rows]))
        self.facts[key]=rows
        self.origins[bid]=(at,at+SECOND,key)
        self.publish(bid,at)
        return bid

    def publish(self,bid,at):
        rid=focus.MIN_RELEASE+len(self.history)
        prev=rid-1 if self.history else None
        last=at.astimezone(PT).date()
        mapping={d:digest(str(d)) for d in days(FIRST,last)}
        mapping[DAY]=bid
        seen=self.origins[bid][0] if last==DAY else at+SECOND
        header=(rid,STORE,SID,SCOPE_ID,FIRST,pub.EFFECTIVE,last,seen,at+2*SECOND,
                {str(d):key for d,key in mapping.items()},manifest_hash("preview",STORE,SCOPE_ID,mapping),
                pub.ANCHOR_ID,prev)
        self.ctx=pub._checked(dict(store_id=STORE,sid=SID,stage="preview"),header)
        self.history.append((*header,prev))

    def read(self,child=A,expected="ready"):
        result=trail.read(self.db,self.ctx,DAY,child)
        self.assertEqual(result["status"],expected)
        if expected!="ready":
            self.assertEqual(result["items"],[])
        for key in (A,B,"receipt_id","raw_payload","source_sha256","seller_skus","SKU "):
            self.assertNotIn(key,str(result))
        return result["items"]

    def test_fall_back_sibling_references_and_newest_first(self):
        self.add(1)
        self.read(expected="empty")
        self.add(2,{A:2})
        bid=self.add(3,{A:2,B:4})
        self.add(4,{A:2,B:4},pointer=bid)
        self.add(26,{A:3,B:4})
        self.requests.clear()
        with patch.object(cap,"_decode",wraps=cap._decode) as decode, \
             patch.object(trail,"_project",wraps=trail._project) as projected:
            latest,earliest=self.read()
        self.assertEqual(decode.call_count,1)
        self.assertEqual(projected.call_count,3)
        self.assertEqual(len(self.requests),4)
        self.assertEqual((latest["from_id"],latest["to_id"]),(self.history[3][0],self.history[4][0]))
        self.assertEqual(latest["before_received_at"],START+4*HOUR)
        self.assertEqual(latest["after_received_at"],START+26*HOUR)
        self.assertEqual(latest["before_published_at"],START+4*HOUR+2*SECOND)
        self.assertEqual(latest["after_published_at"],START+26*HOUR+2*SECOND)
        self.assertEqual([earliest[k].astimezone(PT).fold for k in ("before_received_at","after_received_at")],[0,1])
        self.assertEqual(earliest["after"],latest["before"])
        self.assertEqual(latest["after"]["spend"],"3")
        self.assertEqual(latest["before"]["tacos"],"1.0000")
        self.assertEqual([Decimal(latest["after"][k]) for k in trail._VALUES],[300,3,15,20,1,5])
        self.assertEqual(len(self.read(B)),1)

    def test_carried_batch_and_d3_publication_are_not_new_observations(self):
        self.add(1)
        self.add(2,{A:2})
        bid=self.add(51,{A:3})
        self.publish(bid,START+51*HOUR+5*SECOND)
        self.add(52,{A:4})
        self.add(78,{A:8})
        latest,*older=self.read()
        self.assertEqual(len(older),2)
        self.assertEqual(latest["after"]["spend"],"4")
        self.assertEqual(latest["from_id"],self.history[3][0])
        self.assertEqual(latest["before_received_at"],START+51*HOUR)

    def test_sku_only_and_sibling_only_changes_are_not_amount_changes(self):
        self.add(1)
        self.add(2,{B:2},sku=True)
        self.read(expected="empty")
        other,=self.read(B)
        self.assertEqual(other["after"]["spend"],"2")

    def test_both_transports_validate_against_their_own_wire_format(self):
        self.add(1,mcp_source=True)
        self.add(2,mcp_source=True)
        self.add(3,{A:4})
        item,=self.read()
        self.assertEqual(item["before"]["spend"],"8.10")
        self.assertEqual(item["after"]["spend"],"4")
        self.assertEqual(item["before"]["tacos"],"8.100")

    def test_subsequent_original_checks_all_business_fields_and_selected_raw_hash(self):
        self.add(1)
        bid=self.add(2,{A:4})
        metadata=self.sources[bid]
        origin,name,at,body,sha,attrs,legacy=metadata
        expected=self.facts[self.origins[bid][2]]
        # Model a fully signed replacement with a bad payload, so a failed
        # byte digest alone cannot account for the rejection.
        def check(change):
            doc=trail.strict_loads(body)
            rows=doc["data"]["list"]
            target=next(r for r in rows if r["asins"][0]["asin"]==A)
            sibling=next(r for r in rows if r["asins"][0]["asin"]==B)
            change(doc,rows,target,sibling)
            raw=canonical(doc).encode()
            signature=digest(raw)
            altered=digest(canonical([STORE,origin,name,signature,attrs]))
            with patch.dict(self.sources,{altered:(origin,name,at,raw,signature,attrs,legacy)}), \
                 self.assertRaises(InvalidEvidence):
                trial={**self.origins,altered:self.origins[bid]}
                trail._decode(self.db,SCOPE,DAY,set(trial)-{bid},trial,self.facts,A)
        check(lambda d,r,a,b:d["data"].update(has_more=True))
        check(lambda d,r,a,b:d.update(code=1))
        check(lambda d,r,a,b:d["data"].update(total=27))
        check(lambda d,r,a,b:r.reverse())
        check(lambda d,r,a,b:a.update(unrelated="changed"))
        check(lambda d,r,a,b:b.update(promotion_amount="1.001"))
        check(lambda d,r,a,b:b.update(profile_id="9"))
        check(lambda d,r,a,b:b.update(acos="0.77"))
        check(lambda d,r,a,b:b.update(asins=a["asins"]))
        for change in (dict(row_no=0),dict(volume=20),dict(seller_skus=["different"])):
            with patch.dict(expected[-1],change):
                self.read(expected="unverified")

    def test_legacy_context_scope_and_reference_receipt_metadata_are_required(self):
        first=self.add(1)
        pointer=self.add(2,pointer=first)
        self.add(3,{A:3})
        for key in (first,pointer):
            source=self.sources[key]
            for change in (dict(scope_sha256=digest("another")),dict(day=str(FIRST)),
                           dict(release_id=True),dict(product_batch=None)):
                with patch.dict(source[5],change):
                    self.read(expected="unverified")
        with patch.dict(self.sources,{pointer:(*self.sources[pointer][:5],{},None)}):
            self.read(expected="unverified")

    def test_cross_provider_and_nested_references_never_prove_a_change(self):
        bid=self.add(1)
        one=self.add(2,pointer=bid)
        self.add(3,pointer=one)
        self.read(expected="unverified")
        self.history.pop()
        self.add(3,pointer=bid,mcp_source=True)
        self.read(expected="unverified")

    def test_bad_projection_or_corrupt_pointer_target_hides_entire_result(self):
        first=self.add(1)
        self.add(2,pointer=first)
        self.add(3,{A:4})
        altered=deepcopy(self.facts)
        altered[self.origins[first][2]][0]["spend"]=Decimal(123)
        for rows in (altered, {k:v[:-1] for k,v in self.facts.items()}):
            with patch.object(self,"facts",rows):
                self.read(expected="unverified")
        r=self.sources[first]
        for bad in ((*r[:3],b"damaged",*r[4:]),(*r[:6],digest("other"))):
            with patch.dict(self.sources,{first:bad}):
                self.read(expected="unverified")
        with patch.object(self,"origins",{}):
            self.read(expected="unverified")

    def test_bad_version_or_same_hour_replacement_fails_closed(self):
        self.add(1)
        self.add(2,{A:2})
        old=self.history[0]
        for bad in ((*old[:10],digest("other"),*old[11:]),(*old[:-1],123)):
            with patch.object(self,"history",[bad,self.history[1]]):
                self.read(expected="unverified")
        self.add(2.1,{A:3})
        self.read(expected="unverified")

    def test_invalid_scope_outside_day_and_legacy(self):
        self.add(1)
        for d,child in ((DAY,A+"0"),(DAY,next(iter(focus.PARENTS))),(DAY+timedelta(days=1),A)):
            with self.assertRaises(InvalidEvidence):
                trail.read(self.db,self.ctx,d,child)
        self.assertEqual(trail.read(self.db,self.ctx,FIRST,A),dict(status="empty",items=[]))
        self.assertFalse(self.requests)
