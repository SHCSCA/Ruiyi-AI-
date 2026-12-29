"""Use an authenticated, read-only public session against the pinned reference."""
import csv
from decimal import Decimal, localcontext
import io
import json
import re

from reconcile import BASE, FIELDS, CSV, key, need, number, sha, total, verify


def unique(pairs):
    result = dict(pairs)
    need(len(result) == len(pairs), "duplicate JSON key")
    return result


def put(rows, idx, fields):
    need(idx not in rows, "duplicate API or CSV row")
    rows[idx] = fields


class Public:
    def __init__(self, client, ref):
        self.client, self.ref, self.requests = client, ref, []
        self.head = ref["head"]
        need(str(client.base_url).rstrip("/") == BASE, "unexpected public origin")

    def read(self, path, params=None, export=False):
        url = BASE + "/api/v2/" + path
        response = self.client.get(url, params=params, follow_redirects=False, timeout=40)
        need(response.status_code == 200 and str(response.url).split("?")[0] == url and
             not response.history, path + " HTTP " + str(response.status_code))
        kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
        need(kind == ("text/csv" if export else "application/json"), path + " response type")
        if path != "auth/me":
            self.requests.append(dict(path=path, export=export, size=len(response.content),
                                      sha256=sha(response.content), status=response.status_code))
        if export:
            need(response.headers.get("content-disposition","").startswith("attachment"), "CSV disposition")
            reader = csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"), newline=""), strict=True)
            names = reader.fieldnames or []
            need(len(names) == len(set(names)) and set(CSV) <= set(names), "CSV header")
            rows = list(reader)
            need(all(None not in row and None not in row.values() for row in rows), "CSV width")
            return rows
        return json.loads(response.content, parse_float=Decimal, object_pairs_hook=unique)

    def context(self):
        ctx = self.read("operations/context")
        need(all(ctx[k] == self.head[k] for k in ("store_id","release_id","first_day","last_day",
             "closed_through","published_at")) and ctx["today"] == self.ref["as_of"], "public head changed")

    def interval(self, spec):
        summary = {"period":spec["summary"]}
        checks = {}
        version = self.head["release_id"]
        first, last = spec["start"], spec["end"]
        basic = dict(release_id=version,start_date=first,end_date=last,page_size=20)
        length = len(spec["days"])

        def compare(label, expected, actual):
            checks[label] = verify(label, expected, actual)

        def values(r, names=FIELDS):
            return tuple(number(r[k]) for k in names)

        def client_rows(label, path, count, **specific):
            query = dict(basic, **specific)
            received, signature = [], None
            pages = 1 if label == "overview" else (count+19)//20
            for page in range(1,pages+1):
                q = dict(query, page=page)
                if signature:
                    q["query_id"] = signature
                data = self.read(path,q)
                need(data["release_id"] == version and data["total"] == count and
                     (data["start_date"],data["end_date"],data["page"],data["page_size"])
                     == (first,last,page,20), label+" range")
                if signature is None:
                    signature = data["query_id"]
                need(re.fullmatch(r"[a-f0-9]{64}",signature) and data["query_id"] == signature, label+" cursor")
                compare(label+"_page"+str(page)+"_summary", summary, {"period":values(data["summary"])})
                received.extend(data["items"])
            need(len(received) == count, label+" row count")
            if label == "overview":
                return received, []
            download = self.read(path, dict(query, query_id=signature, export="csv"), export=True)
            return received, download

        overview, _ = client_rows("overview", "overview/trend", length, compare_mode="metric")
        daily, csv_daily = client_rows("daily", "daily/summary", length, granularity="day", compare_base="t2")
        trend_rows, ledger_rows, ledger_csv = {}, {}, {}
        for row in overview:
            put(trend_rows,row["day"],values(row["metrics"]))
        for row in daily:
            need(row["start_date"] == row["end_date"], "daily grain")
            put(ledger_rows,row["start_date"],values(row["metrics"]))
        for row in csv_daily:
            need(row["美西起始日"] == row["美西截止日"], "CSV day grain")
            put(ledger_csv,row["美西起始日"],values(row,CSV))
        for label, actual in (("overview", trend_rows),("daily",ledger_rows),("daily_csv",ledger_csv)):
            compare(label+"_days", spec["days"], actual)
            compare(label+"_recomputed",summary,{"period":total(actual.values())})

        def add(target, row, parent, child, csv_row):
            if not csv_row and not child:
                need(row["subtotal"] is False, "unexpected partial family")
            idx = key(self.ref["salt"],parent,child)
            put(target,idx,values(row,CSV) if csv_row else values(row["metrics"]))

        for view, count in (("parent",4),("child",28)):
            label = "matrix_"+view
            rows, data = client_rows(label, "matrix", count, view=view, sort_by="spend", order="desc")
            parents, children, csv_parents, csv_children = {}, {}, {}, {}
            for row in rows:
                p, c = row["parent_asin"], row["child_asin"]
                if view == "child":
                    need(bool(c), "flat child identity")
                    add(children,row,p,c,False)
                else:
                    need(c is None and bool(row["children"]), "parent identity")
                    add(parents,row,p,"",False)
                    for item in row["children"]:
                        need(item["parent_asin"] == p and item["child_asin"], "nested child identity")
                        add(children,item,p,item["child_asin"],False)
            for row in data:
                p, c = row["父 ASIN"], row["子 ASIN"]
                need(row["开始日"] == first and row["截止日"] == last and
                     row["层级"] == ("子体" if c else "父体") and (c or view == "parent"), "matrix CSV grain")
                add(csv_children if c else csv_parents,row,p,c,True)
            pairs = [("child",children),("child_csv",csv_children)]
            if view == "parent":
                pairs += [("parent",parents),("parent_csv",csv_parents)]
            for kind, actual in pairs:
                compare(label+"_"+kind,spec[kind.split("_")[0]],actual)
                compare(label+"_"+kind+"_recomputed",summary,{"period":total(actual.values())})
        return dict(label=spec["label"], start=first, end=last, days=length,
                    source=dict(zip(FIELDS,spec["summary"],strict=True)), checks=checks,
                    ok=all(r["ok"] for r in checks.values()),
                    unequal_cells=sum(r["unequal_cells"] for r in checks.values()))


def check_public(client, reference):
    """Use only externally supplied, authenticated GET requests, with no retries or redirects."""
    audit = Public(client,reference)
    actor = audit.read("auth/me")["user"]
    need((actor["username"],actor["role"]) == ("shc","admin"), "dedicated shc session required")
    audit.context()
    with localcontext() as precision:
        precision.prec = 96
        results = [audit.interval(spec) for spec in reference["ranges"]]
    audit.context()
    checks = reference["source_checks"]
    equal = all(c["ok"] for c in checks.values()) and all(r["ok"] for r in results)
    return dict(ok=equal and reference["unclosed_gap_days"] == 0, amounts_and_ratios_equal=equal,
                head=reference["head"], latest_closed_lag_days=reference["unclosed_gap_days"],
                source_counts=reference["source_counts"], source_checks=checks,
                selected_days=reference["selected_days"], ranges=results,
                requests=audit.requests, csv_count=sum(r["export"] for r in audit.requests),
                unequal_cells=sum(c["unequal_cells"] for c in checks.values()) +
                              sum(r["unequal_cells"] for r in results))
