from datetime import date
from decimal import Decimal
from unittest import TestCase
from w4_ads_common import safe
from w12_term_scope import project,MASKED,KIND


class Sources(TestCase):
    def test_restricted_asins_keep_amounts_but_not_plaintext_or_target_id(self):
        day=date(2026,12,21)
        rows=[(day,"1",g,word,"exact","B099999998","target","987654",
                dict(impressions=3,clicks=1,cost=Decimal("1.26"),orders=0,sales=0))
              for g,word in (("2","B099999998"),("2","b099999997"),("3","B099999996"))]
        actual=project(rows,lambda value:safe(value,None,set()))
        self.assertEqual(len(actual),2)
        self.assertEqual(actual[0][3:8],(MASKED,"",None,KIND,""))
        self.assertEqual(actual[0][-1]["spend"],Decimal("2.52"))
        self.assertEqual(actual[1][-1]["clicks"],1)
        self.assertNotIn("B099",repr(actual))
        self.assertNotIn("987654",repr(actual))

    def test_never_group_ordinary_keywords_or_non_asin_redactions(self):
        base=(date(2026,12,22),"1","2")
        data=[(*base,word,"",None,kind,"11",dict(cost=1)) for word,kind in
              (("B099999998","keyword"),("x B099999998","target"),("normal","keyword"),
               ("B099999999","target"))]
        rows=project(data,lambda value:safe(value,None,{"B099999999"}))
        self.assertEqual([r[3] for r in rows],["normal","B099999999"])
