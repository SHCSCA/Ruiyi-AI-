from collections import Counter,defaultdict
from datetime import timedelta
from types import SimpleNamespace
from unittest import TestCase

import v6_log_name_replay as r
from v6_metrics import InvalidEvidence,bounds


class NamesOnly(TestCase):
    def make(self):
        jobs=r.span.jobs(82,"345",r.FIRST,r.LAST)
        stamp=bounds(r.LAST)[1]+timedelta(days=1)
        saved={}
        counts=defaultdict(Counter)
        names={}
        for job in jobs:
            role=job.operate_type
            n={"campaigns":20,"negativeKeywords":3}.get(role,0)
            items=[]
            for i in range(n):
                x=dict(operate_type=role,profile_id=345,campaign_id=50+i,sponsored_type="sp",object_id=50+i if role=="campaigns" else 80+i,
                       object_name="A" if role=="campaigns" else "negative",campaign_name="A",change_type="update",
                       operate_time=str(r.FIRST)+" 10:12:13",operate_after=[dict(code="BID_AMOUNT",value="2")])
                key,h=r.source._key(job,x,stamp)
                counts[key][h]+=1
                names[h]=x
                items.append(dict(x,campaign_name="B",object_name="B" if role=="campaigns" else "negative"))
            saved[role]=(job,None,[SimpleNamespace(data=items,observed=stamp)])
        return r.source.Evidence("d"*64,dict(counts),{},names),saved

    def test_outer_name_change_only(self):
        proof,saved=self.make()
        self.assertEqual(len(r.compare(proof,saved)),64)
        with self.assertRaises(InvalidEvidence):
            r.source._match(proof,saved)

    def test_other_changes_block(self):
        for field,value in [("object_name","another negative"),("object_id",7),("campaign_id",1),
                ("operate_after",[dict(code="BID_AMOUNT",value="3")]),("campaign_name","")]:
            proof,saved=self.make()
            saved["negativeKeywords"][2][0].data[0][field]=value
            with self.subTest(key=field),self.assertRaises(InvalidEvidence):r.compare(proof,saved)

    def test_competing_candidate_is_never_guessed(self):
        proof,saved=self.make()
        rows=saved["campaigns"][2][0].data
        rows.append(dict(rows[0],object_name="C",campaign_name="C"))
        with self.assertRaises(InvalidEvidence):r.compare(proof,saved)
