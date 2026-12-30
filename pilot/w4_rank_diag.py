"""Bounded, best-effort metadata from an already completed daily rank lookup."""
import hashlib
import hmac
import json

from mcp_check import XIYOU_RANK_PAGE_SIZE, CheckError
from w3_identity import STORE
from xiyou_rank_history import candidate_rank, rank_date_flags

VERSION = 1
MAX_BYTES = 4 * 1024 * 1024
# Leave room for a five-row insert, including btree splits and visibility maps.
RESERVE = 128 * 1024
COUNTERS = ("rank_count", "naive_count", "offset_hits", "pacific_hits", "offset_only",
            "pacific_only", "page_pairs", "offset_pairs", "pacific_pairs", "invalid_times")
INSERT = """INSERT INTO w4.xiyou_daily_diag
 (store_id,marketplace,slot,ordinal,report_day,combo,parser_version,period_match,
  total,page_len,truncated,exact_match,rank_count,naive_count,offset_hits,pacific_hits,
  offset_only,pacific_only,page_pairs,offset_pairs,pacific_pairs,invalid_times,reason)
 VALUES (%s,'US',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"""


def _code(asin, word, day, roster):
    # Link only same-report-day observations in the same private roster. No plaintext,
    # provider token, or externally supplied identifier is written as a diagnostic key.
    domain = json.dumps(["daily-rank", STORE, str(day), sorted(roster)], separators=(",", ":"))
    salt = hashlib.sha256(domain.encode()).digest()
    return hmac.digest(salt, (asin + "\0" + word.strip().lower()).encode(), "sha256")


def _counts(entries):
    result = dict.fromkeys(COUNTERS, 0)
    result["rank_count"] = len(entries)
    return result


def _count_times(entries, day):
    result = _counts(entries)
    for entry in entries:
        try:
            naive, local, pacific = rank_date_flags(entry["rankTime"], day)
        except (ValueError, TypeError, KeyError, OverflowError):
            result["invalid_times"] += 1
            continue
        result["naive_count"] += int(naive)
        result["offset_hits"] += int(local)
        result["pacific_hits"] += int(pacific)
        result["offset_only"] += int(local and not pacific)
        result["pacific_only"] += int(pacific and not local)
        try:
            candidate = candidate_rank(entry, "position")
        except (CheckError, ValueError, TypeError, AttributeError):
            continue
        if candidate and len(candidate[1]) == 4:
            result["page_pairs"] += 1
            result["offset_pairs"] += int(local)
            result["pacific_pairs"] += int(pacific)
    return result


def _reason(valid, period, total, rows, truncated, matches, counts):
    if not period:
        return "period_mismatch"
    if not valid:
        return "invalid_response"
    if not total:
        return "empty_page"
    if not matches:
        return "truncated_missing" if truncated else "missing_word"
    if len(matches) != 1:
        return "duplicate_word"
    if not isinstance(matches[0].get("ranks"), list):
        return "invalid_ranks"
    if not counts["rank_count"]:
        return "empty_ranks"
    if counts["invalid_times"]:
        return "invalid_time"
    if counts["naive_count"] == counts["rank_count"]:
        return "no_offset"
    if not counts["offset_hits"]:
        return "pacific_only" if counts["pacific_hits"] else "outside_day"
    if not counts["offset_pairs"]:
        return "no_page_pair"
    return "observed"


def metrics(payload, word, day):
    """Return a fixed data shape. Nothing from the provider is copied into a text field."""
    data = payload.get("data")
    if not isinstance(data, dict):
        data = {}
    period = data.get("queryPeriod")
    same = isinstance(period, dict) and (period.get("startDate"), period.get("endDate")) == (str(day),)*2
    rows, total = data.get("list"), data.get("total")
    length = len(rows) if isinstance(rows, list) else None
    total = total if type(total) is int and 0 <= total < 2**63 else None
    valid = (payload.get("status") == 200 and total is not None and length is not None
             and length <= min(total, XIYOU_RANK_PAGE_SIZE))
    truncated = total > length if total is not None and length is not None else None
    matches = []
    for row in (rows or [])[:XIYOU_RANK_PAGE_SIZE] if isinstance(rows, list) else ():
        if not isinstance(row, dict) or row.get("country") != "US" or not isinstance(row.get("searchTerm"), str):
            valid = False
        elif row["searchTerm"].strip().lower() == word:
            matches.append(row)
    entries = matches[0].get("ranks") if len(matches) == 1 else None
    counts = _count_times(entries, day) if isinstance(entries, list) else _counts([])
    reason = _reason(valid, same, total, rows, truncated, matches, counts)
    return dict(period_match=same, total=total, page_len=length, truncated=truncated,
                exact_match=bool(matches), **counts, reason=reason)


def append(db, slot, ordinal, asin, words, day, payload):
    """Only after the cache and charge transaction committed. Never retry a diagnostic."""
    import v6_focus as focus
    if (db.autocommit is not True or int(db.info.transaction_status) != 0
            or asin not in focus.CHILDREN or not 1 <= len(words) <= 5):
        return False
    with db.transaction():
        db.execute("SET LOCAL statement_timeout='350ms'")
        db.execute("SET LOCAL lock_timeout='50ms'")
        ok = db.execute("""SELECT current_user='ruiyi_pc_app' AND session_user=current_user
               AND current_setting('application_name')='ruiyi-ads-history'
               AND to_regclass('w4.xiyou_daily_diag') IS NOT NULL""").fetchone()
        if ok != (True,):
            return False
        locked = db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended('w4:rank_diag',0))").fetchone()
        if locked != (True,):
            return False
        size, = db.execute("SELECT pg_total_relation_size('w4.xiyou_daily_diag'::regclass)").fetchone()
        if size is None or size >= MAX_BYTES - RESERVE:
            return False
        db.execute("SELECT set_config('w4.store',%s,true),set_config('w4.selected_child',%s,true)", (STORE,asin))
        for word in words:
            values = metrics(payload, word, day)
            combo = _code(asin, word, day, focus.CHILDREN)
            db.execute(INSERT, (STORE,slot,ordinal,day,combo,VERSION,values["period_match"],
                               values["total"],values["page_len"],values["truncated"],values["exact_match"],
                               *(values[k] for k in COUNTERS),values["reason"]))
    return True
