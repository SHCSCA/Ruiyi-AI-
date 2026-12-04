"""Serialize one scoped operations day with source quantities and explicit missing values."""
import csv
import io
from decimal import Decimal

from asin_matrix import category_code, settlement_display_enabled

METRICS = ("total_sales", "total_orders", "total_units", "natural_orders", "spend", "ad_sales",
           "ad_orders", "ad_units", "ad_clicks", "gross_profit", "gross_profit_income")
MONEY = {"total_sales", "spend", "ad_sales", "gross_profit", "gross_profit_income"}
CATEGORIES = {"shower", "faucet", "tub"}
COLUMNS = ("store_id", "report_date", "timezone", "currency", "category", "parent_asin", "child_asin",
           *METRICS, "settlement_status", "missing_fields")


def daily_csv(report, day, scoped, context):
    facts = report.facts.get(day, {})
    profit_available = settlement_display_enabled() and (report.settlement_status is not None or any(
        fact.gross_profit is not None for _, child in scoped if (fact := facts.get(child.child_asin)) is not None))
    financial = {"gross_profit", "gross_profit_income", "settlement_status"}
    columns = COLUMNS if profit_available else tuple(column for column in COLUMNS if column not in financial)
    fields = METRICS if profit_available else tuple(field for field in METRICS if field not in financial)
    target = io.StringIO(newline="")
    writer = csv.DictWriter(target, columns, extrasaction="ignore")
    writer.writeheader()
    observed = False
    for parent, child in sorted(scoped, key=lambda pair: (pair[0].parent_asin, pair[1].child_asin)):
        fact = facts.get(child.child_asin)
        metrics = {name:getattr(fact, name) for name in fields} if fact is not None else dict.fromkeys(fields)
        natural, orders = metrics["natural_orders"], metrics["total_orders"]
        if natural is not None and (orders is None or natural > orders):
            metrics["natural_orders"] = None
        missing = [field for field, value in metrics.items() if value is None]
        observed |= len(missing) < len(fields)
        for name in MONEY & metrics.keys():
            if metrics[name] is not None:
                metrics[name] = format(Decimal(metrics[name]), ".4f")
        category = category_code(parent.category)
        writer.writerow({
            "store_id":context["store_id"], "report_date":day, "timezone":context["timezone"],
            "currency":context["currency"], "category":category if category in CATEGORIES else None,
            "parent_asin":parent.parent_asin, "child_asin":child.child_asin, **metrics,
            "settlement_status":report.settlement_status, "missing_fields":"|".join(missing),
        })
    return target.getvalue().encode("utf-8-sig") if observed else None
