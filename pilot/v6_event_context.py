"""Attach bounded source-only details after paging. Never change the projected events."""
from collections import Counter, defaultdict
from datetime import timezone
import json
import re

from lx_contract import redact_sensitive
from v6_ad_facts import LOG, LEVELS, _changes, _pacific
from v6_metrics import InvalidEvidence, PT, instant


MAX_FIELDS = 32
MAX_VALUE = 512
MAX_CODE = 128
MAX_SOURCE_BYTES = 65536
_POSITION = re.compile(r"([0-9a-f]{64}):([1-9][0-9]{0,9}):([1-9][0-9]{0,9}):([1-9][0-9]{0,9})")
_NOTES = {"changed", "after_only", "before_only", "create"}
PLACEMENTS = frozenset(("PLACEMENT_REST_OF_SEARCH", "PLACEMENT_PRODUCT_PAGE",
                        "PLACEMENT_PRODUCT_PAGES", "PLACEMENT_TOP", "PLACEMENT_TOP_OF_SEARCH"))


def _check(ok):
    if not ok:
        raise InvalidEvidence("invalid_event_context")


def _supplement(change, before, after, *, placement_only=False):
    """Match the writer's same-code FIFO, including comparisons it hid as unchanged."""
    _check(change in ("update", "create") and isinstance(before, list) and isinstance(after, list))
    for seq in (before, after):
        for x in seq:
            _check(isinstance(x, dict) and isinstance(x.get("code"), str) and x["code"].strip()
                   and "value" in x and (x["value"] is None or isinstance(x["value"], str)))
    initial = change == "create"
    used = Counter() if initial else Counter(x["code"] for x in after)
    ordinals = Counter()
    selected = []
    total = 0
    truncated = False
    for i, item in enumerate(after if initial else before, 1):
        code, value = item["code"], item["value"]
        ordinals[code] += 1
        if ordinals[code] <= used[code]:
            continue
        if placement_only and (initial or code not in PLACEMENTS):
            continue
        total += 1
        if len(selected) >= MAX_FIELDS:
            truncated = True
            continue
        # Do not turn a serialized object, token or unknown metadata into a UI field.
        # The original is preserved in the private receipt for restricted review.
        safe = redact_sensitive({code: value}) == {code: value} and redact_sensitive(code) == code
        value_cut = not safe or (value is not None and len(value) > MAX_VALUE)
        code_cut = len(code) > MAX_CODE
        truncated |= value_cut or code_cut
        selected.append(dict(source_index=i, code=code[:MAX_CODE] if safe else None,
                             code_truncated=code_cut or not safe, occurrence=ordinals[code],
                             value=value[:MAX_VALUE] if value is not None and safe else None,
                             value_truncated=value_cut))
    if not total:
        return None
    return dict(before_only=[] if initial else selected, initial_fields=selected if initial else [],
                before_only_total=0 if initial else total, initial_fields_total=total if initial else 0,
                truncated=truncated, oversized=False)


# Filter before returning anything to the application. The projection may be
# absent for SB/SD, so scope the ODS row itself rather than trusting a DWD join.
_QUERY = """
WITH requested AS (
  SELECT * FROM jsonb_to_recordset(%s::jsonb) r (
    batch text, scope text, page_no int, row_no int, day date, variant text, level text, obj text)
), bound AS (
  SELECT r.*,p.observed_at,o.raw_payload AS a
  FROM requested r
  JOIN v6.sys_batch b ON b.batch_id=r.batch AND b.scope_id=r.scope
  JOIN v6.ods_response p ON p.batch_id=r.batch AND p.page_no=r.page_no
  JOIN v6.ods_record o ON o.batch_id=r.batch AND o.page_no=r.page_no AND o.row_no=r.row_no
  WHERE b.store_id=%s AND b.sid=%s AND b.endpoint=%s AND b.currency='USD'
    AND b.first_day<=r.day AND r.day<=b.last_day AND b.source_kind IN ('response','extracted')
    AND b.state='captured' AND b.expected_rows=b.received_rows AND b.received_rows>0
    AND b.issues->'blocking'='[]'::jsonb AND b.verified_at<=%s
    AND p.observed_at<=b.received_at AND b.received_at<=b.verified_at
    AND p.page_no<=b.page_count AND o.row_no<=p.row_count
    AND b.scope#>>'{filters,operate_type}'=r.variant
    AND lower(b.scope#>>'{filters,sponsored_type}')=%s
), scoped AS (
  SELECT *,a->'operate_before' AS prior,a->'operate_after' AS later
  FROM bound WHERE a->>'profile_id'=%s AND a->>'campaign_id'=%s
    AND lower(a->>'sponsored_type')=%s AND a->>'object_id'=obj
    AND (a->>'operate_type'=variant OR
         (level='campaign' AND variant='negativeKeywords'
          AND lower(a->>'sponsored_type')='sp' AND a->>'operate_type'='campaignNegativeKeywords'
          AND a->'ad_group_id'='null'::jsonb AND a->>'ad_group_name' IS NULL
          AND a->>'object_id'<>a->>'campaign_id' AND a->>'object_id' ~ '^[1-9][0-9]{0,30}$'
          AND coalesce(a->>'currency_code','USD')='USD'
          AND (NOT a?'profileId' OR a->>'profileId'=a->>'profile_id')) OR
         (%s='SB' AND variant='campaigns' AND a->>'operate_type'='sbCampaigns'))
    AND ((level='group' AND variant<>'campaigns' AND
           (a->>'ad_group_id'=%s OR (variant='adGroups' AND coalesce(a->>'ad_group_id','')='' AND obj=%s)))
         OR (level='campaign' AND
           ((variant='campaigns' AND coalesce(a->>'ad_group_id','') IN ('',%s))
             OR (variant IN ('negativeKeywords','negativeTargets') AND a->'ad_group_id'='null'::jsonb))))
), measured AS (
  SELECT *,octet_length(prior::text)+octet_length(later::text)>%s AS oversized
  FROM scoped WHERE jsonb_typeof(prior)='array' AND jsonb_typeof(later)='array'
)
SELECT batch,page_no,row_no,a->>'change_type',a->>'function_name',a->>'operate_time',observed_at,
       oversized,CASE WHEN NOT oversized THEN prior END,CASE WHEN NOT oversized THEN later END
FROM measured
"""


def annotate(db, ctx, q, refs, items, *, placement_only=False):
    """Bounded single-query enrichment for the current page. No new rows or revised IDs."""
    if not items:
        return
    _check(len(items) <= 100 and q.ad_type in {"SP", "SB", "SD"}
           and q.profile_id and q.campaign_id and q.ad_group_id
           and q.store_id in (None, ctx["store_id"]) and q.release_id in (None, ctx["release_id"])
           and ctx["first"] <= q.start <= q.end <= ctx["last"])
    selection = {}
    for ref in refs:
        if ref.endpoint == LOG and ref.state == "captured":
            key = (ref.batch_id, ref.day)
            _check(key not in selection and ref.scope_id and ref.variant in LEVELS)
            selection[key] = ref
    requested = {}
    matches = defaultdict(list)
    for item in items:
        if item.get("context_note") not in _NOTES:
            continue
        parsed = _POSITION.fullmatch(item.get("event_id") or "")
        _check(parsed and parsed[1] == item.get("batch_id"))
        batch = parsed[1]
        no, n, field = map(int, parsed.groups()[1:])
        _check(max(no, n, field) <= 2147483647)
        ref = selection.get((batch, item["day"]))
        _check(ref and q.start <= ref.day <= q.end and LEVELS[ref.variant] == item["object_type"]
               and item["object_id"] and item["level"] in ("group", "campaign"))
        key = (batch, no, n)
        ident = dict(batch=batch, scope=ref.scope_id, page_no=no, row_no=n, day=str(ref.day),
                     variant=ref.variant, level=item["level"], obj=item["object_id"])
        _check(requested.setdefault(key, ident) == ident)
        matches[key].append((field, item))

    if not requested:
        return
    params = (json.dumps(list(requested.values()), separators=(",", ":")), ctx["store_id"], ctx["sid"],
              LOG, ctx["published"], q.ad_type.lower(), q.profile_id, q.campaign_id,
              q.ad_type.lower(), q.ad_type, q.ad_group_id, q.ad_group_id, q.ad_group_id, MAX_SOURCE_BYTES)
    resolved = {}
    for batch, no, n, change, source, stamp, observed, oversized, prior, later in db.execute(_QUERY, params):
        key = (batch, no, n)
        _check(key in requested and key not in resolved and change in ("update", "create") and isinstance(stamp, str))
        at = _pacific(stamp).astimezone(timezone.utc)
        _check(at <= instant(observed).astimezone(timezone.utc))
        if oversized:
            extra = dict(before_only=[], initial_fields=[], before_only_total=None, initial_fields_total=None,
                         truncated=True, oversized=True)
        else:
            extra = _supplement(change, prior, later, placement_only=placement_only)
            changes = list(_changes(dict(change_type=change, operate_before=prior, operate_after=later)))
        for field, item in matches[key]:
            _check(item.get("function_name") == source and item["day"] == at.astimezone(PT).date()
                   and instant(item["occurred_at"]).astimezone(timezone.utc) == at
                   and (item["context_note"] == "create") == (change == "create"))
            if not oversized:
                _check(field <= len(changes) and changes[field-1] == (
                    item["context_note"], item["field_changed"], item["before_value"], item["after_value"]))
        resolved[key] = extra
    _check(resolved.keys() == requested.keys())
    # Attach only after the whole page verifies. A filtered or later page can
    # still show its original context even if the first projected field is absent.
    for key, extra in resolved.items():
        if extra:
            for _, item in matches[key]:
                item["source_context"] = extra
