"""Adjacent PT-day changes for one exact, release-pinned search query."""
from collections.abc import Mapping
from datetime import date
from decimal import Context, Decimal, ROUND_HALF_EVEN, localcontext
from fractions import Fraction

from v6_ad_compare import WINDOWS
from v6_metrics import InvalidEvidence, decimal


_BASE = ("impressions", "clicks", "cost")
_ATTRIBUTED = ("orders", "sales", "units")
_RATIOS = {"cpc": ("cost", "clicks"), "acos_pp": ("cost", "sales"), "roas": ("sales", "cost")}
_FIELDS = (*_BASE, *_ATTRIBUTED, *_RATIOS)
_STATUSES = ("ready", "partial", "unavailable", "no_record", "empty")
_SB = "provider_default_unverified_days"


def _values(metrics, ad_type, window):
    # Only the named window can supply attributed fields. Never fall back to
    # provider_metrics, a different window, or rounded top-level display values.
    windows = metrics.get("windows", {})
    if not isinstance(windows, Mapping):
        raise InvalidEvidence("invalid_term_windows")
    selected = windows.get(str(window), {}) if ad_type == "SP" else {}
    if not isinstance(selected, Mapping):
        raise InvalidEvidence("invalid_term_window")
    result = {}
    for key in (*_BASE, *_ATTRIBUTED):
        value = decimal((metrics if key in _BASE else selected).get(key), key, optional=True)
        if value is not None and key not in ("cost", "sales"):
            if value != value.to_integral_value():
                raise InvalidEvidence("invalid_term_count")
            value = int(value)
        result[key] = value
    return result


def _change(key, current, previous, ad_type):
    if ad_type == "SB" and key not in (*_BASE, "cpc"):
        return None, _SB
    dependencies = _RATIOS.get(key, (key,))
    for side, values in (("current", current), ("previous", previous)):
        for field in dependencies:
            if values[field] is None:
                return None, f"{side}_missing_{field}"
        if key in _RATIOS and values[dependencies[1]] <= 0:
            problem = "zero" if values[dependencies[1]] == 0 else "negative"
            return None, f"{side}_{problem}_{dependencies[1]}"
    if key in _RATIOS:
        numerator, denominator = dependencies
        # Subtract exact rational values before dividing, including when two
        # independently rounded recurring ratios would look identical.
        diff = (Fraction(current[numerator]) / Fraction(current[denominator])
                - Fraction(previous[numerator]) / Fraction(previous[denominator]))
        if key == "acos_pp":
            diff *= 100
        with localcontext(Context(prec=60, rounding=ROUND_HALF_EVEN)):
            return Decimal(diff.numerator) / diff.denominator, None
    a, b = current[key], previous[key]
    if key in ("cost", "sales"):
        # Preserve all source digits and a possible carry, even if the caller
        # has a smaller decimal context or the two source scales differ.
        digits = max(a.adjusted(), b.adjusted()) - min(a.as_tuple().exponent, b.as_tuple().exponent) + 2
        with localcontext(Context(prec=max(60, digits))):
            return a - b, None
    return a - b, None


def term_history(items, *, ad_type, window, filters):
    """Use only _term_days' full daily series for a single raw term and filter scope.

    The caller owns receipt selection, store, release, profile, campaign and
    group identity. Detail pages, other terms and prior requests are never inputs.
    """
    if (ad_type not in ("SP", "SB", "SD") or type(window) is not int or window not in WINDOWS
            or not isinstance(filters, Mapping) or filters.get("target_type") not in (None, "keyword", "target")):
        raise InvalidEvidence("invalid_term_history_scope")
    for key in ("target_id", "query"):
        value = filters.get(key)
        if value is not None and (not isinstance(value, str) or not value.strip() or "\0" in value or len(value)>2048):
            raise InvalidEvidence("invalid_term_history_filter")
    result = dict(status="unsupported", attribution="explicit_window" if ad_type == "SP" else
                  _SB if ad_type == "SB" else "unsupported", window_days=window if ad_type == "SP" else None,
                  first_observed=None, first_observed_status=None, observed_days=0, comparable_days=0, items=[])
    if ad_type == "SD":
        return result

    prior_day = prior_values = prior_status = None
    incomplete = False
    statuses = set()
    for row in items:
        if not isinstance(row, Mapping) or row.get("status") not in _STATUSES:
            raise InvalidEvidence("invalid_term_history_day")
        try:
            day = date.fromisoformat(row.get("day"))
        except (TypeError, ValueError):
            raise InvalidEvidence("invalid_term_history_day") from None
        if day.isoformat() != row["day"] or prior_day is not None and day <= prior_day:
            raise InvalidEvidence("invalid_term_history_order")
        if (row.get("ad_type", ad_type) != ad_type or row.get("window", window) != window
                or any(k in row and row[k] != filters.get(k) for k in ("target_type", "target_id", "query"))):
            raise InvalidEvidence("mixed_term_history_scope")
        status = row["status"]
        statuses.add(status)
        metrics, subset = row.get("metrics"), row.get("observed_metrics")
        if ((status == "ready") != (metrics is not None)
                or metrics is not None and not isinstance(metrics, Mapping)
                or subset is not None and (status != "partial" or not isinstance(subset, Mapping))):
            raise InvalidEvidence("inconsistent_term_history_metrics")
        observed = metrics is not None or subset is not None
        if "source_rows" in row and (type(row["source_rows"]) is not int or
                                     (row["source_rows"] > 0) != observed or row["source_rows"] < 0):
            raise InvalidEvidence("inconsistent_term_history_rows")
        first = observed and result["first_observed"] is None
        if first:
            result.update(first_observed=row["day"], first_observed_status=status)
        result["observed_days"] += int(observed)
        values = _values(metrics, ad_type, window) if status == "ready" else None
        gap = prior_day is not None and (day - prior_day).days != 1
        intraday = row.get("intraday") is True
        incomplete |= gap or intraday or status in ("partial", "unavailable")
        reason = None
        if intraday:
            reason = "current_intraday"
        elif status != "ready":
            reason = "current_" + status
        elif prior_day is None:
            reason = "first_day"
        elif gap:
            reason = "date_gap"
        elif prior_status != "ready":
            reason = "previous_" + prior_status
        deltas, unavailable = {}, {}
        for key in _FIELDS:
            value, problem = (None, reason) if reason else _change(key, values, prior_values, ad_type)
            deltas[key] = value
            if problem:
                unavailable[key] = problem
        if not reason and len(unavailable) == len(_FIELDS):
            reason = "no_comparable_metrics"
        result["comparable_days"] += int(reason is None)
        result["items"].append(dict(
            day=row["day"], status=status, observed=observed, first_observed=first,
            previous_day=str(prior_day) if prior_day and not gap else None,
            comparable=reason is None, reason=reason, deltas=deltas, unavailable=unavailable))
        prior_day, prior_values, prior_status = day, values, "intraday" if intraday else status

    if not statuses or statuses == {"unavailable"}:
        result["status"] = "unavailable"
    elif incomplete:
        result["status"] = "partial"
    else:
        result["status"] = "ready" if result["observed_days"] else "empty"
    return result
