"""Aggregate pinned product-performance rows without reallocating campaign amounts."""
from decimal import Context, Decimal, DecimalException, ROUND_HALF_UP, localcontext

from v6_metrics import InvalidEvidence


_CHANNELS = {
    "SP": ("ads_sp_cost", "ads_sp_sales"),
    "SD": ("ads_sd_cost", "ads_sd_sales"),
    "SB": ("shared_ads_sb_cost", "shared_ads_sb_sales"),
    "SBV": ("shared_ads_sbv_cost", "shared_ads_sbv_sales"),
}
FIELDS = ("spend", "ad_sales_amount", *(key for pair in _CHANNELS.values() for key in pair))
_REQUIRED = frozenset(FIELDS)
_ZERO = Decimal(0)
_CENT = Decimal("0.01")


def _ratio(top, bottom, multiplier=1):
    if top is None or bottom is None or bottom == 0:
        return None
    return (top * multiplier / bottom).quantize(_CENT, rounding=ROUND_HALF_UP)


def _check(rows, index):
    different = missing = 0
    difference = _ZERO
    for row in rows:
        # Alternating cost and sales fields start with the original total.
        original, *parts = row[index::2]
        if original is None or None in parts:
            missing += 1
            continue
        delta = original - sum(parts, _ZERO)
        different += delta != 0
        difference += delta
    return dict(status="different" if different else "missing" if missing else "matched",
                difference=None if missing else difference,
                different_rows=different, missing_rows=missing)


def summarize(rows):
    """Sum each field independently. Keep nulls and compare before netting rows.

    Inputs are one product-day dict or an iterable of such dicts. Amounts must
    be finite Decimal values or explicit None. ACOS is in percentage points.
    """
    try:
        source = iter((rows,) if isinstance(rows, dict) else rows)
    except TypeError:
        raise InvalidEvidence("invalid_channel_rows") from None
    records = []
    whole = fractional = 0
    for row in source:
        if not isinstance(row, dict) or not _REQUIRED.issubset(row):
            raise InvalidEvidence("missing_channel_field")
        record = tuple(row[k] for k in FIELDS)
        for amount in record:
            if amount is None:
                continue
            if type(amount) is not Decimal or not amount.is_finite():
                raise InvalidEvidence("invalid_channel_amount")
            whole = max(whole, amount.adjusted()+1)
            fractional = max(fractional, -amount.as_tuple().exponent)
        records.append(record)
    if not records:
        raise InvalidEvidence("empty_channel_rows")

    # Include the full scale and possible carry from every row. Reserve a
    # second operand's width so division cannot round to a false half-cent.
    width = whole + fractional + len(str(len(records)))
    try:
        with localcontext(Context(prec=max(60, 2*width+10), rounding=ROUND_HALF_UP)):
            totals = {field: None if None in values else sum(values, _ZERO)
                      for field, values in zip(FIELDS, zip(*records), strict=True)}
            channels = {}
            for name, (cost_key, sales_key) in _CHANNELS.items():
                cost, sales = totals[cost_key], totals[sales_key]
                channels[name] = dict(cost=cost, sales=sales,
                                      acos=_ratio(cost, sales, 100), roas=_ratio(sales, cost))
            return dict(cost=totals["spend"], sales=totals["ad_sales_amount"], channels=channels,
                        cost_check=_check(records, 0), sales_check=_check(records, 1))
    except (DecimalException, ValueError, OverflowError):
        raise InvalidEvidence("invalid_channel_precision") from None
