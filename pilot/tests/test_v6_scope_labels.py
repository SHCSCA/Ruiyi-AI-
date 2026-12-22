import json
import unittest

from v6_audit_routes import _legacy_scope
from v6_metrics import InvalidEvidence


class FrozenCohorts(unittest.TestCase):
    def setUp(self):
        self.ctx = {"store_id":"store","sid":1}
        self.data = dict(self.ctx, currency="USD", timezone="America/Los_Angeles",
                         operating_parents={"B000000001":"B000000002"},
                         current_parents={"B000000003":"B000000002","B000000001":"B000000002"})

    def test_membership_only(self):
        snapshots = _legacy_scope(json.dumps(dict(self.data,spend="99")),self.ctx)
        self.assertEqual(snapshots,{"operating_parents":["B000000001"],
                                    "current_parents":["B000000001","B000000003"]})

    def test_missing_members_and_foreign_scope(self):
        for change in (dict(operating_parents={}),dict(store_id="other"),dict(sid=2),
                       dict(currency="EUR"),dict(timezone="UTC"),dict(current_parents={"broken":None})):
            with self.subTest(change=change), self.assertRaises(InvalidEvidence):
                _legacy_scope(json.dumps(dict(self.data,**change)),self.ctx)
