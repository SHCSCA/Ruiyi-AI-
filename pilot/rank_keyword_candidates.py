"""Show privately reviewed SP search-term candidates for the published pilot scope."""
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from asin_matrix import ASIN, Quantity, StoreID
from asin_profiles import Keyword, normalize_rank_keywords

FILE_NAME = "rank-keyword-candidates.json"
MAX_BYTES = 256 * 1024


class Candidate(BaseModel):
    keyword: Keyword
    ad_orders: Quantity | None
    clicks: Quantity
    days: list[date] = Field(min_length=1, max_length=14)


class ChildCandidates(BaseModel):
    parent_asin: ASIN
    shortlist: list[Candidate] = Field(max_length=5)


class Evidence(BaseModel):
    purpose: Literal["pilot_core_keyword_review"]
    state: Literal["awaiting_operator_review"]
    store_id: StoreID
    lingxing_sid: Quantity
    first_date: date
    last_date: date
    children: dict[ASIN, ChildCandidates]


def candidates_for(profile, matrix, child_asin, last_report_date):
    if profile is None:
        return None
    try:
        with profile.with_name(FILE_NAME).open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            return None
        document = Evidence.model_validate_json(raw)
    except (OSError, ValueError):
        return None
    if (
        (document.store_id, document.lingxing_sid) != (matrix.store_id, getattr(matrix, "lingxing_sid", None))
        or not 0 <= (document.last_date - document.first_date).days < 14
        or document.last_date > last_report_date
        or {asin: data.parent_asin for asin, data in document.children.items()} != {
            child.child_asin: parent.parent_asin for parent in matrix.parents for child in parent.children
        }
    ):
        return None
    shortlist = document.children[child_asin].shortlist
    if not shortlist:
        return None
    words = [item.keyword for item in shortlist]
    try:
        if normalize_rank_keywords(words) != words:
            return None
    except ValueError:
        return None
    if any(len(item.days) != len(set(item.days)) or any(
        day < document.first_date or day > document.last_date for day in item.days
    ) for item in shortlist):
        return None
    return {
        "first_date": str(document.first_date), "last_date": str(document.last_date),
        "items": [{"keyword": item.keyword, "ad_orders": item.ad_orders, "clicks": item.clicks,
                   "observed_days": len(item.days)} for item in shortlist],
    }
