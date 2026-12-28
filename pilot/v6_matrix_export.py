"""CSV from one selected matrix snapshot, with optional current ACOS target evidence."""
import csv
from datetime import timedelta
from io import StringIO

from fastapi import Response

from v6_metrics import InvalidEvidence, report_rate
from v6_overview_routes import _safe_cell

_DETAILS = ["订单","销量","Sessions","Page Views","订单转化率%","销量转化率%","商品会话转化率原值%",
            "广告曝光","广告点击","CTR%","CPC","广告订单","广告销量","广告转化率%","自然订单","自然订单占比%",
            "FBA 可售","可售天数","父体 Sessions","父体 Page Views","流量说明","父体流量说明","创建前天数","数据缺失天数"]


def matrix_export(data, store, release_id, first, last, *, rolling=None, explain_target=False):
    out = StringIO(newline="")
    writer = csv.writer(out)
    # Keep publication-relative dates even after the PC and server roll over.
    # A moving child may be absent from a particular parent on the intraday date.
    recent=[str(rolling-timedelta(days=i)) for i in (0,1,2)] if rolling else []
    notes=["本行盘中暂定日（美西）","本行可回补的已结束日（美西）"] if recent else []
    if explain_target:
        notes.extend(["子体当前目标 ACOS%","当前目标来源","子体 ACOS 是否超当前目标"])
    writer.writerow(["店铺","版本","开始美西日","截止美西日","币种","父 ASIN","子 ASIN","卖家 SKU",
                     "商品","销售额","广告花费","广告销售额","ACOS%","TACOS%","ROAS",
                     "ACOS 来源","TACOS 来源","ROAS 来源","父体 ACOS%","接收时刻",
                     "归属键","本行计入日期（美西）","计入天数","查询天数","归属说明",*notes,*_DETAILS])
    for parent in data["parents"]:
        for child in parent["children"]:
            ad = child["advertising"]
            spans = child["assignment_history"]
            flat = data.get("view")=="child"
            if not flat and any(span["parent_asin"]!=parent["parent_asin"] for span in spans):
                raise InvalidEvidence("matrix_export_assignment_mismatch")
            days = " | ".join(span["start_date"] if span["start_date"]==span["end_date"] else
                              span["start_date"]+" 至 "+span["end_date"] for span in spans)
            observed, expected = ad["observed_days"], ad["expected_days"]
            assignment = "父体待核" if parent["parent_asin"] is None else "按当日父体"
            if flat and len(child["parent_asins"])>1:
                assignment = "按子体合计，跨父体 " + " | ".join(
                    f"{span['start_date']} 至 {span['end_date']} {span['parent_asin'] or '父体待核'}"
                    for span in spans)
            if observed != expected:
                assignment += "，仅计所列日期"
            fields = [store,release_id,first,last,"USD",parent["parent_asin"],child["child_asin"],
                      " | ".join(child["seller_skus"]),child["title"],ad["total_sales"],ad["spend"],ad["ad_sales"],
                      report_rate(ad["acos_pct"]),report_rate(ad["tacos_pct"]),report_rate(ad["roas"]),
                      *(ad["ratio_sources"][k] for k in ("acos","tacos","roas")),
                      None if flat else report_rate(parent["advertising"]["acos_pct"]),child["captured_at"],
                      parent["group_key"],days,observed,expected,assignment]
            if recent:
                def included(day):
                    return str(first)<=day<=str(last) and any(
                        str(span["start_date"])<=day<=str(span["end_date"]) for span in spans)
                fields.extend([recent[0] if included(recent[0]) else "",
                               " | ".join(d for d in reversed(recent[1:]) if included(d))])
            if explain_target:
                # The same family can contain hits, siblings under target
                # and children with no comparable ratio. Keep all three.
                fields.extend([child["effective_target_acos"],
                               {"override":"单品设置","mature":"成熟期规则"}.get(child["target_acos_source"]),
                               {True:"是",False:"否",None:"未判定"}[child["over_target_acos"]]])
            traffic = ad.get("traffic") or {}
            family = {} if flat else parent["advertising"].get("traffic") or {}
            notes_for_row = [traffic.get("source_note"), *dict.fromkeys(traffic.get("warnings", {}).values())]
            fields.extend([ad["order_items"], ad["volume"], traffic.get("sessions_total"), traffic.get("page_views_total"),
                           traffic.get("cvr"), traffic.get("volume_cvr"), traffic.get("unit_session_percentage"),
                           ad["impressions"], ad["ad_clicks"], ad["ctr_pct"], ad["cpc"], ad["ad_orders"], ad["ad_units"],
                           ad["cvr_pct"], traffic.get("natural_orders"), traffic.get("natural_share"),
                           child["fba_available"], traffic.get("available_days"), family.get("sessions_total"),
                           family.get("page_views_total"), " · ".join(filter(None,notes_for_row)), family.get("source_note"),
                           traffic.get("before_creation_days"), traffic.get("missing_days")])
            writer.writerow([_safe_cell(value) for value in fields])
    return Response(out.getvalue().encode("utf-8-sig"),media_type="text/csv",
                    headers={"Content-Disposition":f'attachment; filename="asin-matrix-{release_id}.csv"',
                             "Cache-Control":"no-store"})
