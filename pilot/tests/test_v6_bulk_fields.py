"""No live provider. Rebuild collector receipts and verify sealed PG projections."""
from collections import defaultdict
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import MagicMock

from test_v6_bulk import SID, negative, spool
import lx_contract as contract
import v6_bulk as bulk
from v6_bulk_fields import iter_sealed_rows
from v6_metrics import InvalidEvidence
import v6_negative_index as ix
from v6_store import canonical, connect, digest, install, register_dictionary

STORE="SP53-US"
DSN=os.environ.get("RUIYI_V6_INTEGRATION_DSN")


class Evidence:
    """Script the actual spool values in the shapes returned by v6_store.connect."""
    def __init__(self, folder):
        src=self.src=bulk.source(folder,STORE,SID)
        self.pages={}
        self.projection={}
        self.read=[]
        self.duplicate=None
        through,cursor=0,None
        for no in range(1,src.manifest["pages"]+1):
            wire=bulk.read_wire(src,no,through,cursor)
            saved=list(bulk._values(wire))
            saved[1]=contract.strict_loads(saved[1])
            saved[-1]=contract.strict_loads(saved[-1])
            self.pages[no]=saved
            groups=defaultdict(list)
            for i,row in enumerate(contract.strict_loads(wire.raw)["data"],1):
                key=tuple(str(row[k]) if row[k] is not None else None
                          for k in ("profile_id","campaign_id","ad_group_id"))
                groups[key].append([i,row])
            self.projection[no]=[(*key,entries) for key,entries in groups.items()]
            through,cursor=wire.meta["records_through_page"],wire.next_cursor
        self.header=[src.job.key,src.job.scope,contract.VERSION,src.version,src.first_hash,src.size,
                     src.manifest["pages"],src.manifest_hash,digest((folder/"receipt.json").read_bytes()),
                     self.pages[1][0],self.pages[src.manifest["pages"]][0]]

    def execute(self, sql, args):
        cur=MagicMock()
        if "FROM v6.bulk_batch" in sql:
            assert "JOIN v6.negative_seal" in sql and "JOIN v6.bulk_complete" in sql
            assert args==(STORE,SID,self.src.batch,self.src.manifest["total"])
            cur.fetchone.return_value=self.header
        elif "FROM v6.dim_stores" in sql:
            cur.fetchone.return_value=(SID,"USD","America/Los_Angeles")
        elif "FROM v6.sys_contract" in sql:
            ep=contract.endpoint_contract(53,args[0])
            cur.fetchone.return_value=(self.src.job.path,ep,digest(canonical(ep)))
        elif "unnest(p.identities)" in sql:
            cur.fetchone.return_value=self.duplicate
        elif "FROM v6.bulk_page" in sql:
            self.read.append(args[1])
            cur.fetchone.return_value=self.pages.get(args[1])
        elif "FROM v6.negative_index" in sql:
            cur.__iter__.return_value=self.projection[args[1]]
        else:
            raise AssertionError("unexpected statement")
        return cur

    def scan(self):
        return iter_sealed_rows(self,STORE,SID,self.src.batch,self.src.manifest["total"])


class SealedFields(unittest.TestCase):
    def setUp(self):
        tmp=self.enterContext(tempfile.TemporaryDirectory())
        self.rows=[[negative(10,extra={"nested":[True,1,None,"x"]}),
                    negative(20,ad_group_id=9),negative(30)],
                   [negative(9007199254740993,negative_text=" 原词 ")]]
        self.original=Evidence(spool(Path(tmp),self.rows))

    def test_bounded_order_original_rows_and_nullable_group(self):
        src=self.original
        src.projection[1].reverse()
        iterator=src.scan()
        self.assertEqual(src.read,[])
        first=next(iterator)
        self.assertEqual(src.read,[1])
        self.assertIsNot(first,src.projection[1][-1][3][0][1])
        self.assertEqual([first,*iterator],self.rows[0]+self.rows[1])
        self.assertEqual(src.read,[1,2])

    def test_missing_changed_reordered_and_ambiguous_entries_are_rejected(self):
        for action in ("missing","extra","reordered","ordinal","profile","partial","boolean","decimal","group"):
            src=deepcopy(self.original)
            page=src.projection[1]
            entries=page[0][3]
            if action=="missing":page.pop()
            if action=="extra":page.append(page[0])
            if action=="reordered":entries.reverse()
            if action=="ordinal":entries[0][0]=True
            if action=="profile":page[0]=("other",*page[0][1:])
            if action=="partial":del entries[0][1]["extra"]
            if action=="boolean":entries[0][1]["extra"]["nested"][0]=1
            if action=="decimal":entries[0][1]["target_id"]=Decimal("10.0")
            if action=="group":page[0]=(*page[0][:2],"",entries)
            with self.subTest(action=action),self.assertRaisesRegex(InvalidEvidence,"negative_entries"):
                list(src.scan())

    def test_page_seal_and_identity_fail_closed(self):
        for action in ("seal","manifest","receipts","first","time","duplicate","absent","cursor",
                       "body","row_count","through","gzip","gzip_body","observed","row_keys","field_issues"):
            src=deepcopy(self.original)
            p=src.pages[2]
            if action=="seal":src.header=None
            if action=="manifest":src.header[7]="f"*64
            if action=="receipts":src.header[8]="f"*64
            if action=="first":src.header[4]="f"*64
            if action=="time":src.header[10]=src.header[9]
            if action=="duplicate":src.duplicate=(1,)
            if action=="absent":del src.pages[2]
            if action=="cursor":src.pages[1][8]=None
            if action=="body":p[5]="f"*64
            if action=="row_count":p[3]=99
            if action=="through":p[4]=99
            if action=="gzip":p[6]=b"bad"
            if action=="gzip_body":p[7]=b"bad"
            if action=="observed":p[0]=src.pages[1][0]
            if action=="row_keys":p[9]=[]
            if action=="field_issues":p[-1]=[dict(blocking=True)]
            with self.subTest(action=action),self.assertRaises(InvalidEvidence) as err:
                list(src.scan())
            self.assertNotIn("opaque",str(err.exception))
            self.assertNotIn("Original Term",str(err.exception))

    def test_invalid_input_is_never_an_empty_success(self):
        db=MagicMock()
        for store,sid,batch,total in ((STORE,True,"0"*64,1),(STORE,SID,"x",1),
                                     ("",SID,"a"*64,1),(STORE,SID,"a"*64,0),
                                     (STORE,SID,"a"*64,True)):
            with self.assertRaises(InvalidEvidence):
                list(iter_sealed_rows(db,store,sid,batch,total))
        db.execute.assert_not_called()


@unittest.skipUnless(DSN,"requires isolated PG")
class SealedPG(unittest.TestCase):
    def test_real_receipts_require_committed_projection_inside_caller_transaction(self):
        with tempfile.TemporaryDirectory() as tmp,connect(DSN) as db,db.transaction(force_rollback=True):
            self.assertTrue(db.info.dbname.startswith("test_") or db.info.dbname.endswith("_test"))
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            install(db,STORE,SID)
            register_dictionary(db,contract.V3_VERSION)
            db.execute(Path(bulk.__file__).with_suffix(".sql").read_text("utf8"))
            ix.install(db)
            blocks=[[negative(31),negative(32,ad_group_id=5)],[negative(33)]]
            src=bulk.source(spool(Path(tmp),blocks),STORE,SID)
            bulk._open_batch(db,src)
            through,token=0,None
            for no in (1,2):
                wire=bulk.read_wire(src,no,through,token)
                bulk._stage(db,src,wire,replay=False)
                through,token=wire.meta["records_through_page"],wire.next_cursor
            self.assertEqual(bulk._seal(db,src),("checked",None))
            with self.assertRaisesRegex(InvalidEvidence,"unverified_bulk_seal"):
                list(iter_sealed_rows(db,STORE,SID,src.batch,3))
            ix.project(db,STORE,src.batch,free_mib=0)
            self.assertEqual(list(iter_sealed_rows(db,STORE,SID,src.batch,3)),blocks[0]+blocks[1])
            for args in ((STORE,SID+1,3),(STORE,SID,2),("other",SID,3)):
                with self.assertRaisesRegex(InvalidEvidence,"unverified_bulk_seal"):
                    list(iter_sealed_rows(db,args[0],args[1],src.batch,args[2]))
            db.execute("UPDATE v6.bulk_page SET receipt_sha256=%s WHERE batch_id=%s AND page_no=2",
                       ("0"*64,src.batch))
            with self.assertRaisesRegex(InvalidEvidence,"stored_chain_mismatch"):
                list(iter_sealed_rows(db,STORE,SID,src.batch,3))
