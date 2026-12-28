"""PC archive projection contract. Synthetic workbooks, optional isolated PG rollback."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, localcontext
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from test_v6_merchant_file import LOG, PERF, STORE, operation, product, workbook
from v6_context import binding
import v6_merchant_archive as api
import v6_merchant_pg as pg
from v6_merchant_file import read_bytes
from v6_metrics import InvalidEvidence
from v6_store import connect, install


SID=628071
NOW=datetime(2026,12,13,5,tzinfo=timezone.utc)
CTX=dict(store_id=STORE,sid=SID,stage="preview",release_id=77,published=NOW)
PATH="/api/v2/audit/merchant-archive"
ARGS=dict(store_id=STORE,release_id=77,kind="performance")
DSN=os.getenv("RUIYI_V6_INTEGRATION_DSN")


def fixture(kind):
    if kind=="performance":
        return workbook(product(负责人="PRIVATE-OWNER",ACOS="0.12345678901234567890123456789%"),
                        product(日期="2026-11-29", 父ASIN=None, 点击=Decimal(0), TACOS=None),numbers=[3,9]),PERF
    log=operation(操作员="PRIVATE-OPERATOR",备注="PRIVATE-REMARK")
    different=operation(操作员="ANOTHER-OPERATOR",备注="PRIVATE-REMARK")
    add=operation(操作员="PRIVATE-OPERATOR",类型="新增",对象详情=Decimal("6.0"),
                  操作对象="SP 广告组否定关键词",广告组="group",功能来源="网页操作",
                  操作前的数据="", 操作后的数据="状态 : 启用,关键词 : 6,匹配方式 : 否定词组")
    return workbook(log,different,add,log,numbers=[2,8,14,36]),LOG


def data(kind):
    content,name=fixture(kind)
    f=read_bytes(content,name,STORE)
    first,last=map(date.fromisoformat,(f["first_day"],f["last_day"]))
    meta=[f["sha256"],kind,pg.VERSION,f["sheet"],f["columns"],f["time_label"],first,last,
          len(f["rows"]),NOW+timedelta(hours=2),1,True]
    rows=[]
    for r in f["rows"]:
        identity=[r["row_no"],date.fromisoformat(r["day"])]
        if kind=="performance":
            rows.append([*identity,r["child_asin"],r["parent_asin"],r["skus"],r["values"]])
        else:
            rows.append([*identity,datetime.fromisoformat(r["at"]),r["channel"],r["campaign"],
                         r["group"],r["object"],r["source"],r["type"],r["outcome"],r["counted"],
                         r["duplicateOf"],pg._events(r)])
    return meta,rows


def mockdb(meta,rows,*,route=False,present=(True,True,True)):
    db=MagicMock()
    ready=MagicMock()
    ready.fetchone.return_value=present
    query=MagicMock()
    query.fetchall.return_value=meta
    db.execute.side_effect=([None] if route else [])+[ready,query,rows]
    return db


class Archive(unittest.TestCase):
    def setUp(self):
        app=FastAPI()
        app.include_router(api.router)
        self.client=TestClient(app)

    def test_readonly_pinned_public_shape_and_decimal_scale(self):
        meta,rows=data("performance")
        db=mockdb([meta],rows,route=True)
        with patch.object(api,"connect") as conn, patch.object(api,"current",return_value=CTX) as bound, localcontext() as prec:
            conn.return_value.__enter__.return_value=db
            prec.prec=6
            result=self.client.get(PATH,params=ARGS)
        bound.assert_called_once_with(db,STORE,release_id=77)
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.headers["cache-control"],"no-store")
        self.assertIn("REPEATABLE READ READ ONLY",db.execute.call_args_list[0].args[0])
        sql,params=db.execute.call_args_list[2].args
        self.assertIn("store_id=%s AND sid=%s AND source_kind=%s",sql)
        self.assertEqual(params,(STORE,SID,"performance"))
        self.assertEqual(db.execute.call_args.args[1],(STORE,meta[0],3))
        for call in db.execute.call_args_list:
            text=call.args[0].lower()
            self.assertNotIn("merchant_source",text)
            self.assertNotIn("merchant_row",text)
            self.assertNotIn("workbook",text)
        payload=result.json()
        self.assertEqual(payload["status"],"ready")
        self.assertTrue(payload["imported_after_release"] and payload["independent_external"])
        self.assertEqual(payload["published_at"],"2026-12-12T21:00:00-08:00")
        self.assertEqual(payload["imported_at"],"2026-12-12T23:00:00-08:00")
        book=payload["book"]
        self.assertEqual(book["rowNumbers"],[1,3,9])
        self.assertEqual(book["sheets"],["sheet1"])
        self.assertEqual(len(book["rows"][0]),28)
        self.assertEqual(len(set(book["rows"][0])),28)
        self.assertTrue(all(type(v) is str for row in book["rows"] for v in row))
        a,b=[dict(zip(book["rows"][0],r)) for r in book["rows"][1:]]
        self.assertEqual(a["ACOS"],"0.12345678901234567890123456789%")
        self.assertEqual(a["TACOS"],"0.0000%")
        self.assertEqual(a["ROAS"],"5.5340")
        self.assertEqual(a["MSKU"],"S-A,S-B")
        self.assertEqual(a["广告花费"],format(product()["广告花费"],"f"))
        self.assertEqual((a["点击"],b["点击"],b["父ASIN"],b["TACOS"]),("","0","",""))
        for blocked in ("负责人","PRIVATE-OWNER","raw_payload","ACoAS","workbook","结算毛利润"):
            self.assertNotIn(blocked,result.text)

    def test_level_local_clock_and_private_columns(self):
        meta,rows=data("operations")
        meta[9]=NOW-timedelta(days=1)
        payload=api.archive(mockdb([meta],rows),CTX,"operations")
        self.assertFalse(payload["imported_after_release"])
        book=payload["book"]
        self.assertEqual(book["rowNumbers"],[1,2,8,14,36])
        self.assertEqual(book["rows"][0][0],"操作时间(US时间)")
        self.assertEqual(book["rows"][1][0],"2026-11-01 01:30:00")
        self.assertNotEqual(book["rows"][1],book["rows"][2])
        self.assertEqual(book["rows"][1],book["rows"][4])
        for blocked in ("操作员","备注","PRIVATE-OPERATOR","PRIVATE-REMARK","ANOTHER-OPERATOR"):
            self.assertNotIn(blocked,str(payload))

    @unittest.skipUnless(shutil.which("node"),"Node.js required for the production PC parser")
    def test_both_projections_flow_into_existing_pc_readers(self):
        folder=Path(__file__).resolve().parents[1]/"static"/"v6"
        prepared=[]
        for kind in ("performance","operations"):
            meta,rows=data(kind)
            prepared.append(api.archive(mockdb([meta],rows),CTX,kind)["book"])
        js="const window={};const books="+json.dumps(prepared)+";\n"
        js+="\n".join((folder/f).read_text("utf8") for f in ("source-ops.js","source-match.js"))
        js+=r"""
const assert=require('node:assert/strict');
const m=window.PilotSourceMatch;
const i=m.detect(books[0].rows),map=m.candidates(books[0].rows[i]);
assert.equal(i,0);
assert.deepEqual(m.inspect(books[0],i,map),[]);
for(const k of [...m.core,"clicks","order_items","volume","parent_asin","day"])assert(k in map);
const d=window.PilotSourceOps.parse(books[1]);
assert.equal(d.stats.rows,4);
assert.equal(d.stats.scheduledBudget,2);
assert.equal(d.stats.negativePhrase,1);
assert.equal(d.items[2].negative.text,"6");
assert.equal(d.items[3].duplicateOf,2);
"""
        p=subprocess.run(["node","-"],input=js,encoding="utf8",capture_output=True,timeout=10)
        self.assertEqual(p.returncode,0,p.stderr)

    def test_arguments_hidden_scope_and_store_are_fail_closed(self):
        with patch.object(api,"connect") as conn:
            for params in ({"unknown":1},{"stage":"preview"},{"asin":"B012345678"},{"release_id":"077"},
                           {"kind":"anything"},{"release_id":"0"},{"file_sha256":"a"*64}):
                self.assertEqual(self.client.get(PATH,params={**ARGS,**params}).status_code,422)
            for k in ARGS:
                self.assertEqual(self.client.get(PATH,params={n:v for n,v in ARGS.items() if k!=n}).status_code,422)
                self.assertEqual(self.client.get(PATH,params=[*ARGS.items(),(k,ARGS[k])]).status_code,422)
            self.assertEqual(self.client.get(PATH,params=dict(ARGS,store_id="foreign")).status_code,403)
            conn.assert_not_called()
        for bad in (dict(stage="verified"),dict(store_id="another")):
            with self.assertRaises(InvalidEvidence):
                api.archive(None,dict(CTX,**bad),"performance")

    def test_missing_migration_or_no_file_is_not_empty_evidence(self):
        for tables,status in (((False,False,False),"not_installed"),((True,False,True),"not_installed"),
                              ((True,True,True),"unavailable")):
            db=mockdb([],[],present=tables)
            x=api.archive(db,CTX,"performance")
            self.assertEqual(x["status"],status)
            self.assertIsNone(x["book"])
            self.assertIsNone(x["row_count"])
            self.assertEqual(db.execute.call_count,1 if status=="not_installed" else 2)

    def test_different_imports_not_summed_same_instant_rejected(self):
        meta,rows=data("performance")
        meta[10]=2
        second=list(meta)
        second[0]="e"*64
        with self.assertRaises(InvalidEvidence):
            api.archive(mockdb([meta,second],rows),CTX,"performance")
        second[9]-=timedelta(minutes=1)
        x=api.archive(mockdb([meta,second],rows),CTX,"performance")
        self.assertEqual((x["source_count"],x["file_sha256"],x["row_count"]),(2,meta[0],2))

    def test_incomplete_wrongly_typed_or_mismatched_evidence_is_rejected(self):
        for mutation in ("partial","duplicate","header","sid_kind","future","date","boolean","fraction",
                         "missing_key","unknown","wrong_time","changed_log","bad_duplicate","foreign_level"):
            kind="operations" if mutation in ("wrong_time","changed_log","bad_duplicate","foreign_level") else "performance"
            meta,rows=data(kind)
            if mutation=="partial":rows.pop()
            if mutation=="duplicate":rows[1][0]=rows[0][0]
            if mutation=="header":meta[4].pop()
            if mutation=="sid_kind":meta[1]="operations"
            if mutation=="future":meta[11]=False
            if mutation=="date":meta[6]-=timedelta(days=1)
            if mutation=="boolean":rows[0][5]["volume"]=False
            if mutation=="fraction":rows[0][5]["volume"]=Decimal("3.4")
            if mutation=="missing_key":rows[0][5].pop("roas")
            if mutation=="unknown":rows[0][5]["operator"]="should not leak"
            if mutation=="wrong_time":rows[0][2]+=timedelta(days=1)
            if mutation=="changed_log":rows[0][-1]["fields"][0]["numeric"]=1
            if mutation=="bad_duplicate":rows[-1][-2]=14
            if mutation=="foreign_level":rows[0][3]="SD"
            with self.subTest(mutation=mutation),self.assertRaises(InvalidEvidence):
                api.archive(mockdb([meta],rows),CTX,kind)


@unittest.skipUnless(DSN,"dedicated PG rollback database required")
class ArchivePG(unittest.TestCase):
    def test_real_import_readback_and_projection_mutation(self):
        with connect(DSN) as db,db.transaction(force_rollback=True),patch.dict(os.environ,
                RUIYI_STORAGE_BACKEND="v6_pg",RUIYI_V6_STORE=STORE,RUIYI_V6_STAGE="preview",RUIYI_V6_DEPLOYMENT=""):
            self.assertRegex(db.info.dbname,r"^(?:test_[a-z0-9_]+|[a-z][a-z0-9_]*_test)$")
            install(db,STORE,SID)
            ctx=dict(binding(db),release_id=77,published=NOW)
            pg.install(db)
            for kind in ("performance","operations"):
                payload,name=fixture(kind)
                receipt=pg.store(db,ctx,payload,name)
                x=api.archive(db,ctx,kind)
                self.assertEqual((x["file_sha256"],x["row_count"]),(receipt["sha256"],receipt["rows"]))
                self.assertTrue(x["independent_external"])
                self.assertEqual(len(x["book"]["rows"]),x["row_count"]+1)
                self.assertEqual(api.archive(db,dict(ctx,sid=SID+1),kind)["status"],"unavailable")
                stmt=("UPDATE v6.merchant_product_day SET metrics=jsonb_set(metrics,'{volume}','false')"
                      if kind=="performance" else "DELETE FROM v6.merchant_ad_event")
                with db.transaction(force_rollback=True):
                    db.execute(stmt+" WHERE store_id=%s AND file_sha256=%s",(STORE,receipt["sha256"]))
                    with self.assertRaises(InvalidEvidence):
                        api.archive(db,ctx,kind)
                self.assertEqual(api.archive(db,ctx,kind),x)
