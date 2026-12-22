"""No credentials, services or database. Exercise the real reader with synthetic RPCs."""
from contextlib import nullcontext, redirect_stdout
from dataclasses import replace
from datetime import date, datetime
from io import BytesIO, StringIO
import json
import os
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch
from urllib.error import HTTPError

import v6_mcp_catalog as catalog
from v6_metrics import InvalidEvidence, PT
from v6_store import canonical, digest


wire, gate = catalog.wire, catalog.gate
DAY = date(2026, 12, 22)
STAMP = datetime(2026, 12, 22, 3, tzinfo=PT)
SCOPE = ("GOTONOVO-US", 41, "543210123456789")
RELEASE = 1000000102
PLAN = catalog.Plan(DAY, RELEASE, "b"*64)
TOOL = "ad_timing_strategy_template_list"


def reply(tools, **fields):
    data = dict(tools=tools, **fields)
    return canonical(dict(code=1, success=True, data=data)).encode(), data


class Catalog(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, RUIYI_LX_MCP_CREDENTIAL="fake"))
        self.db = MagicMock(autocommit=True)
        self.connection = self.enterContext(patch.object(catalog.host, "host_connection",
                                                          return_value=nullcontext(self.db)))
        self.enterContext(patch.object(catalog.focus, "require_private_roster"))
        self.enterContext(patch.object(catalog.host, "_capacity"))
        self.credential = self.enterContext(patch.object(wire, "_credential", return_value="inert-fixture"))
        self.transport = self.enterContext(patch.object(wire.urllib.request, "build_opener")).return_value.open
        self.transport.side_effect = AssertionError("unexpected transport")
        self.enterContext(patch.object(wire, "store_pages", side_effect=AssertionError("no archive")))
        self.enterContext(patch.object(wire, "receipt", side_effect=AssertionError("no receipt")))
        self.enterContext(patch.object(catalog, "snapshot", return_value=nullcontext()))
        self.enterContext(patch.object(catalog, "clock", return_value=STAMP))
        self.enterContext(patch.object(catalog, "bound", return_value=SCOPE))
        self.version = dict(release_id=RELEASE, manifest_sha256="e"*64)
        self.pin = self.enterContext(patch.object(catalog.timing, "_pin", return_value=(self.version, DAY)))
        self.roster = self.enterContext(patch.object(catalog.evidence, "roster",
                                                    return_value={"94": digest("active"), "96": digest("other")}))
        self.settings = SimpleNamespace(batch="d"*64)
        self.enterContext(patch.object(catalog.evidence, "_settings", return_value={48: self.settings}))
        self.enterContext(patch.object(catalog, "settings_read", side_effect=lambda db, sql: sql))
        self.existing = False
        self.rows = [("94", False), ("96", False)]
        self.db.execute.side_effect = self.query

    def query(self, sql, args):
        # The app cannot read the owner-only ticket table. No permission changes.
        self.assertNotIn("mcp_supplement_ticket", sql)
        self.assertTrue(sql.strip().startswith("SELECT"))
        if sql == catalog._ALREADY:
            self.assertEqual(args, (DAY,))
            return Mock(fetchone=lambda: (self.existing,))
        self.assertEqual(sql, catalog.timing._FIELDS)
        self.assertEqual(args, (self.settings.batch, sorted(self.roster.return_value)))
        return Mock(fetchall=lambda: self.rows)

    def invoke(self, flag, status=0):
        with redirect_stdout(StringIO()) as stream:
            self.assertEqual(catalog.main([flag]), status)
        return json.loads(stream.getvalue())

    def test_plan_binds_scope_version_and_source_without_a_reader_or_quota_claim(self):
        with patch.object(wire, "Reader") as reader, patch.object(gate, "catalog_ticket") as ticket:
            summary = self.invoke("--plan")
            self.assertEqual(summary, catalog.plan(self.db).summary())
            self.assertEqual(set(summary), {"status", "proof", "release_id", "day"})
            self.assertEqual((summary["status"], summary["day"], summary["release_id"]), ("gap", str(DAY), RELEASE))
            self.assertRegex(summary["proof"], "^[a-f0-9]{64}$")
            self.rows.reverse()
            self.assertEqual(summary, self.invoke("--plan"))
            for key, value in (("release_id", RELEASE+1), ("manifest_sha256", "a"*64)):
                with patch.dict(self.version, {key: value}):
                    self.assertNotEqual(summary["proof"], self.invoke("--plan")["proof"])
            self.settings.batch = digest("different receipt")
            self.assertNotEqual(summary["proof"], self.invoke("--plan")["proof"])
            self.settings.batch = "d"*64
            self.roster.return_value["94"] = digest("new group")
            self.assertNotEqual(summary["proof"], self.invoke("--plan")["proof"])
            reader.assert_not_called()
            ticket.assert_not_called()
        self.credential.assert_not_called()
        self.transport.assert_not_called()

    def test_no_verified_gap_or_unreliable_roster_never_contacts_provider(self):
        self.existing = True
        for flag in ("--plan", "--inspect"):
            self.assertEqual(self.invoke(flag), {"status": "deferred",
                                                 "reason": "timing_observation_already_received"})
        self.roster.assert_not_called()
        self.existing = False
        self.rows[1] = ("96", True)
        self.assertEqual(self.invoke("--inspect"), {"status": "no_verified_gap"})
        for rows in ([("94", False)], [("94", False), ("94", False)], [("94", None), ("96", False)]):
            self.rows = rows
            self.assertEqual(self.invoke("--inspect", 3), dict(status="stopped", reason="unavailable"))
        self.roster.return_value = {}
        self.assertEqual(self.invoke("--inspect"), {"status": "no_verified_gap"})
        self.credential.assert_not_called()
        self.transport.assert_not_called()

    def test_only_fixed_cli_and_sanitized_failures(self):
        for args in ([], ["--collect"], ["--inspect", "arbitrary"], ["--plan", "--inspect"], ["--inspect=1"]):
            self.assertEqual(catalog.main(args), 2)
        self.connection.assert_not_called()
        for error in (ValueError("do not print"), InvalidEvidence("raw response or identifier")):
            self.pin.side_effect = error
            self.assertEqual(self.invoke("--inspect", 3), dict(status="stopped", reason="unavailable"))
        self.transport.assert_not_called()

    def test_allow_new_read_ids_but_never_descriptions_writes_identifiers_or_untrusted_text(self):
        allowed = [TOOL, "getAdDaypartingTemplates", "ad_timing_bid_keyword_rules", wire.CAMPAIGN]
        rows = [dict(toolId=k, toolType="read", description="private text") for k in allowed]
        complete = catalog._summary(*reply(rows, total=len(rows)))
        self.assertEqual(complete, dict(status="observed", read_tools=sorted(allowed), count=len(allowed), complete=True))
        blocked = ["ad_timing_access_key", "ad_timing_secret", "ad_timing_token", "ad_timing_password",
                   "ad_timing_mcpKey", "ad_timing_\nrule", "ad_schedule_你好", "ad_timing_"+SCOPE[2],
                   "ad_timing_"+("a"*65), "ad_timing_delete", "unrelated_listing", "ad_timing_../",
                   "ad_timing_\u202eunsafe", None, 42]
        rows.extend(dict(toolId=k, toolType="read") for k in blocked)
        rows.extend([dict(toolId="ad_strategy_template", toolType="write"), {}, None])
        filtered = catalog._summary(*reply(rows, total=len(rows)))
        self.assertEqual(filtered, dict(complete, complete=False))
        self.assertNotIn("private", str(filtered))

    def test_unknown_completeness_is_not_an_authorization_claim(self):
        entries = [dict(toolId=TOOL, toolType="read")]
        for fields, expected in (({}, None), (dict(count=1), None), (dict(total=1), True), (dict(totalCount=5), False),
                                 (dict(total=1, hasMore=True), False), (dict(total=1, nextCursor="hidden"), False),
                                 (dict(total=True), None), (dict(total=1, total_count=2), None)):
            with self.subTest(fields=fields):
                self.assertIs(catalog._summary(*reply(entries, **fields))["complete"], expected)
        self.assertEqual(catalog._summary(*reply([])), dict(status="observed", read_tools=[], count=0, complete=None))
        for data in (None, {}, entries*51):
            with self.assertRaises(InvalidEvidence):
                catalog._summary(*reply(data))
        with self.assertRaises(InvalidEvidence):
            catalog._summary(reply(entries)[0], {"tools":[]})

    def test_contradictory_read_and_write_classification_is_not_a_read_tool(self):
        entries = [dict(toolId=TOOL, toolType=mode) for mode in ("read", "write")]
        for order in (entries, entries[::-1]):
            self.assertEqual(catalog._summary(*reply(order, total=2)),
                             dict(status="observed", read_tools=[], count=0, complete=False))

    def configure_gate(self, *, slot=0.0, blocked=False):
        self.charged = []
        self.writes = []
        self.limited = blocked
        def query(sql, args=None):
            if sql == gate._READ:
                row = (self.limited,)
            elif sql == gate._SLOT:
                self.charged.append(args)
                row = (slot,)
            elif sql == gate._WRITE:
                self.writes.append(args)
                self.limited = True
                row = (1, STAMP, STAMP, STAMP)
            else:
                self.assertEqual(sql, gate._DIAGNOSTIC)
                row = ()
            return Mock(fetchone=lambda: row)
        quota = Mock(autocommit=True, closed=False)
        quota.execute.side_effect = query
        self.enterContext(gate.using(lambda: nullcontext(quota)))
        self.tick = 0.
        timer = self.enterContext(patch.object(wire, "time"))
        timer.monotonic.side_effect = lambda: self.tick
        timer.sleep.side_effect = lambda seconds: setattr(self, "tick", self.tick+seconds)
        self.sent = []
        self.transport.side_effect = self.respond

    def respond(self, request, timeout):
        envelope = json.loads(request.data)
        self.sent.append((self.tick, envelope["method"], envelope["params"]))
        result = dict(protocolVersion="2025-03-26", tools=[dict(name=x) for x in ("help", "search", "action")])
        if envelope["method"] == "tools/call":
            body = reply([dict(toolId=TOOL, toolType="read", description="hidden")], total=1)[0]
            result = dict(content=[dict(text=body.decode())])
        response = MagicMock(status=200, headers={})
        response.__enter__.return_value = response
        response.read.return_value = canonical(dict(id=envelope.get("id"), result=result)).encode()
        return response

    def test_one_catalog_call_only_with_exact_charged_sequence_and_no_result_capture(self):
        self.configure_gate()
        proof = catalog.plan(self.db).proof
        self.assertEqual(self.invoke("--inspect"), dict(status="observed", read_tools=[TOOL], count=1, complete=True))
        self.assertEqual([x[1] for x in self.sent], ["initialize", "notifications/initialized", "tools/list", "tools/call"])
        self.assertEqual(self.sent[-1][2], dict(name="help", arguments=dict(query="分时", limit=50)))
        self.assertTrue(all(b[0]-a[0] >= 15 for a, b in zip(self.sent, self.sent[1:])))
        self.assertEqual([x[2] for x in self.charged], [1,2,3,4])
        self.assertEqual({x[0] for x in self.charged}, {proof})
        self.assertEqual(len({x[1] for x in self.charged}), 1)
        self.assertIsNone(gate._TICKET.get())
        self.assertIsNone(wire._BEFORE_RPC.get())

    def test_cooldown_denial_and_plan_change_prevent_sending(self):
        self.configure_gate(slot=-1.0, blocked=True)
        self.assertEqual(self.invoke("--inspect", 3)["reason"], "mcp_rate_limited")
        self.assertEqual(self.charged, [])
        self.limited = False
        self.assertEqual(self.invoke("--inspect", 3)["reason"], "mcp_supplement_denied")
        self.assertEqual(len(self.charged), 1)
        with self.assertRaises(InvalidEvidence):
            catalog.inspect(self.db, replace(PLAN, release_id=RELEASE+1))
        self.assertEqual(self.sent, [])

    def test_catalog_permit_cannot_fetch_a_report_switch_the_query_or_call_twice(self):
        self.configure_gate()
        proof=catalog.plan(self.db).proof
        for wrong in ("read","search","filter","twice"):
            self.sent.clear()
            self.charged.clear()
            with self.subTest(wrong=wrong),gate.catalog_ticket(proof):
                reader=wire.Reader()
                if wrong=="twice":
                    reader.catalog_timing()
                with self.assertRaisesRegex(InvalidEvidence,"mcp_supplement_scope"):
                    if wrong=="read":
                        reader._tool("action",dict(toolId=wire.CAMPAIGN,params={}))
                    elif wrong=="search":
                        reader._tool("search",dict(toolId=wire.CAMPAIGN))
                    elif wrong=="filter":
                        reader._tool("help",dict(query="other",limit=50))
                    else:
                        reader.catalog_timing()
                self.assertEqual(len(self.charged),4 if wrong=="twice" else 3)
                self.assertEqual(len(self.sent),len(self.charged))

    def test_send_interval_is_respected_even_after_uneven_preflights(self):
        self.configure_gate()
        pauses=iter((21,0,4,1))
        def check():
            self.tick+=next(pauses)
        with gate.catalog_ticket(catalog.plan(self.db).proof),wire.checked_requests(check):
            reader=wire.Reader()
            reader.catalog_timing()
        self.assertEqual(len(self.sent),4)
        self.assertTrue(all(b[0]-a[0]>=15 for a,b in zip(self.sent,self.sent[1:])))

    def test_changed_authorization_between_handshake_and_help_stops_run(self):
        self.configure_gate()
        def change(request, timeout):
            result = self.respond(request, timeout)
            if self.sent[-1][1] == "tools/list":
                self.version["release_id"] += 1
            return result
        self.transport.side_effect = change
        self.assertEqual(self.invoke("--inspect", 3)["reason"], "catalog_plan_changed")
        self.assertEqual(len(self.sent), 3)
        self.assertEqual(len(self.charged), 4)
        self.assertIsNone(gate._TICKET.get())

    def test_upstream_429_is_not_retried_and_is_persisted_through_shared_gate(self):
        self.configure_gate()
        self.transport.side_effect = HTTPError(wire.URL, 429, "redacted", {"Retry-After":"21600"}, BytesIO(b"{}"))
        self.assertEqual(self.invoke("--inspect", 3)["reason"], "mcp_rate_limited")
        self.assertEqual(self.transport.call_count, 1)
        self.assertEqual(len(self.charged), 1)
        self.assertEqual(self.writes, [(21600,)])
        self.assertIsNone(gate._TICKET.get())
