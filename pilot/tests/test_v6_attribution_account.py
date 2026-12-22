"""Offline account-day receipts. No reader, login, live PG or service."""
from datetime import timedelta
from decimal import Decimal
import gzip
import hashlib
import unittest
from unittest.mock import patch

from test_v6_term_gap_audit import Capture, FIRST, Result, SCOPE, detail
import v6_attribution_account as account
from v6_metrics import InvalidEvidence, bounds
from v6_store import canonical, digest


sp, terms = account.sp, account.terms
CID, GID = "711", "812"
DAY = FIRST  # 25-hour Pacific day
CHILD = "B0QA000014"
SPLIT = dict(direct_orders=1, indirect_orders=0, direct_sales="7.25", indirect_sales="0.00")


def ad(i, **extra):
    return {**dict(profile_id=SCOPE[2], store_country="US", store_name=SCOPE[0], sponsored_type="sp",
                   campaign_id=CID, ad_group_id=GID, ad_id=str(i), key=str(i), asin=CHILD,
                   impressions=10, clicks=2, spends="1.23", orders=1, sales="7.25", ad_units=1),
            **SPLIT, **extra}


class Warehouse:
    def __init__(self, *, products=None, words=None, recovered=False):
        assert (products is None) != (words is None)
        self.is_product = products is not None
        if words is not None:
            receipt = Capture(DAY, words)
            self.cap = receipt.cap
            self.pages, self.items, self.meta = receipt.pages, receipt.items, receipt.head
            self.capture = receipt.key, self.meta[9], self.meta[6], self.meta[7]
            return
        count = len(products)
        first = bounds(DAY)[1] + timedelta(days=10 if recovered else 0)
        self.pages, self.items, parts, trace = [], [], [], []
        totals = {k: sum(Decimal(x[k]) for x in products) for k in sp.ADDITIVE}
        for offset in range(0, max(count, 1), sp.LENGTH):
            no, chunk = offset // sp.LENGTH + 1, products[offset:offset + sp.LENGTH]
            seen = first + timedelta(seconds=no)
            query = sp.parameters(SCOPE[2], DAY, no)
            raw = canonical(dict(success=True, code=1, data=dict(success=True, code=1,
                            recordsFiltered=count, data=[totals, *chunk]))).encode()
            _, head, rows = sp._parse(SCOPE, DAY, raw, no, _recovery=recovered)
            compressed = gzip.compress(raw, mtime=0)
            zipped = hashlib.sha256(compressed).digest()
            typed = digest("pg-records-" + str(no))
            wanted = any(row[:3] == ("SP", CID, GID) for row in rows)
            self.pages.append([no, len(rows), seen, query, digest(raw), zipped, typed, True,
                               compressed if wanted or not count else None])
            parts.append([no, len(rows), zipped.hex(), typed])
            trace.append([sp._instant(seen), query, digest(raw)])
            self.items.extend((no, i, *row) for i, row in enumerate(rows, 2))
        self.meta = self.pages[0][2], len(self.pages), recovered, head
        key = sp._identity(SCOPE, DAY, trace)
        self.items = [(SCOPE[0], key, *row) for row in self.items]
        self.capture = key, sp._manifest(SCOPE, DAY, key, parts, head), seen, count

    def execute(self, sql, args):
        assert sql.lstrip().startswith(("SELECT ", "WITH pages AS "))
        key = self.capture[0]
        if "_batch" in sql:
            expected = (*SCOPE, DAY, *self.capture)
            if self.is_product:
                expected += (sp.AD_PRODUCT,)
            return Result([self.meta] if args == expected else [])
        if sql == account._PRODUCT_PAGES:
            assert args == (CID, GID, SCOPE[0], key) and self.is_product
            return Result(self.pages)
        if sql == terms._CAPTURE:
            assert args == (*SCOPE, key, terms.TERM, DAY, DAY)
            return Result([self.cap])
        if sql == terms._PAGES:
            assert args == (SCOPE[0], key, terms.TERM)
            return Result(self.pages)
        assert args == (SCOPE[0], key, CID, GID)
        assert "AND ad_type='SP' AND campaign_id=%s AND group_id=%s" in sql
        assert "ORDER BY page_no,row_no" in sql
        assert (sp._ITEM if self.is_product else terms._ITEM) in sql
        return Result(r for r in self.items if r[4:6] == ("SP", CID) and r[6 if self.is_product else 7] == GID)

    def read(self, **kwargs):
        opts = dict(db=self, scope=SCOPE, day=DAY, cid=CID, gid=GID, capture=self.capture,
                    product=self.is_product)
        return account.account_rows(**{**opts, **kwargs})


class AccountRows(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(account, "bound", return_value=SCOPE))

    def test_product_exact_ordinals_with_other_campaigns_and_empty_pages_not_downloaded(self):
        target = ad(1001, direct_orders="1", extra_original="kept")
        sibling = ad(1003, asin="B0QA000015", direct_sales=None)
        db = Warehouse(products=[ad(i, campaign_id="28", asin="B987654321") for i in range(1, 1001)]
                       + [target, ad(1002, ad_group_id="17"), sibling], recovered=True)
        self.assertIsNone(db.pages[0][-1])
        self.assertEqual(db.read(), [target, sibling])

    def test_terms_replayed_exact_raw_fields_and_no_other_group_or_channel(self):
        first = detail(1, query="  exact Case  ", **SPLIT)
        last = detail(201, query="  exact Case  ", **{**SPLIT, "direct_sales": None})
        records = [first, detail(2, sponsored_type="sb"), detail(3, campaign_id="17")]
        records += [detail(i, ad_group_id="18") for i in range(4, 201)]
        got = Warehouse(words=[*records, last]).read()
        self.assertEqual(got, [first, last])
        self.assertIsNone(got[-1]["direct_sales"])
        self.assertEqual(got[-1]["indirect_orders"], 0)

    def test_valid_empty_and_no_matching_sp_group_are_empty_lists(self):
        for db in (Warehouse(products=[]), Warehouse(words=[]),
                   Warehouse(products=[ad(1, ad_group_id="301")]),
                   Warehouse(words=[detail(1, sponsored_type="sd")])):
            self.assertEqual(db.read(), [])

    def test_no_other_scope_or_reselection(self):
        for db in (Warehouse(products=[ad(1)]), Warehouse(words=[detail(1)])):
            key, manifest, at, count = db.capture
            for bad in (dict(scope=(SCOPE[0], SCOPE[1], "13")), dict(day=DAY - timedelta(days=1)),
                        dict(cid=711), dict(gid="01"), dict(product=1),
                        dict(capture=(key, manifest, at, True)),
                        dict(capture=("a"*64, manifest, at, count)),
                        dict(capture=(key, "b"*64, at, count)),
                        dict(capture=(key, manifest, at.replace(tzinfo=None), count)),
                        dict(capture=(key, manifest, at + timedelta(hours=1), count)),
                        dict(capture=(key, manifest, at, count + 1))):
                with self.subTest(bad=tuple(bad)), self.assertRaises(InvalidEvidence):
                    db.read(**bad)

    def test_reject_unknown_product_and_conflicting_scope_echoes(self):
        for bad in (ad(1, asin=None), ad(1, asin="B987654321"), ad(1, sid=9876)):
            with self.assertRaises(InvalidEvidence):
                Warehouse(products=[bad]).read()
        for bad in (detail(1, asin="B987654321"), detail(1, sid="9876")):
            with self.assertRaises(InvalidEvidence):
                Warehouse(words=[bad]).read()

    def test_capture_proofs_are_mandatory(self):
        for i, value in ((0, 2), (1, 2), (3, {}), (4, "a"*64), (5, bytes(32)),
                         (6, "0"*64), (7, False), (8, b"broken"), (8, None)):
            db = Warehouse(products=[ad(1)])
            db.pages[0][i] = value
            with self.subTest(product_field=i), self.assertRaises(InvalidEvidence):
                db.read()
        for i, value in ((2, "1"*64), (3, b"broken"), (4, "a"*64), (6, {}), (7, False), (8, [])):
            db = Warehouse(words=[detail(1)])
            db.pages[0][i] = value
            with self.subTest(term_field=i), self.assertRaises(InvalidEvidence):
                db.read()

    def test_persisted_ordinal_and_values_must_match_exactly(self):
        for product in (True, False):
            for i, value in ((2, 2), (3, 1), (5, "12"), (-7, Decimal("99.9999"))):
                db = Warehouse(products=[ad(1)]) if product else Warehouse(words=[detail(1)])
                row = list(db.items[0])
                row[i] = value
                db.items[0] = tuple(row)
                with self.subTest(product=product, field=i), self.assertRaises(InvalidEvidence):
                    db.read()
