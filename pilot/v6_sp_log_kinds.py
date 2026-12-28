"""Keep the wire type and recognize only the observed SP campaign subtype."""
import re

CAMPAIGN_NEGATIVE="campaignNegativeKeywords"


def _positive(v):
    return type(v) in (int,str) and bool(re.fullmatch("[1-9][0-9]{0,30}",str(v)))


def is_campaign_negative(row):
    return (row.get("operate_type")==CAMPAIGN_NEGATIVE and row.get("sponsored_type") in ("sp","SP")
            and "ad_group_id" in row and row["ad_group_id"] is None
            and row.get("ad_group_name") is None and row.get("currency_code") in (None,"USD")
            and all(_positive(row.get(k)) for k in ("profile_id","campaign_id","object_id"))
            and str(row["campaign_id"])!=str(row["object_id"])
            and str(row.get("profileId",row["profile_id"]))==str(row["profile_id"]))


def effective(row):
    actual=row.get("operate_type")
    if actual==CAMPAIGN_NEGATIVE:
        return "negativeKeywords" if is_campaign_negative(row) else None
    return actual


def matches(row,expected):
    return bool(expected and effective(row)==expected)
