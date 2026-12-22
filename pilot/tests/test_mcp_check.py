"""Offline tests for the read-only MCP catalog diagnostic."""

import contextlib
import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mcp_check as mcp


class Response(io.BytesIO):
    def __init__(self, body=b"", content_type="application/json", status=200, **headers):
        super().__init__(body)
        self.status = status
        self.headers = {"content-type": content_type, **{k.lower(): v for k, v in headers.items()}}

    def getheader(self, name, default=None):
        return self.headers.get(name.lower(), default)


def reply(request_id, result, **headers):
    body = json.dumps({"jsonrpc": "2.0", "id": request_id, "result": result}).encode()
    return Response(body, **headers)


def initialize():
    return reply(1, {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}}},
                 **{"Mcp-Session-Id": "fake-local-session"})


def tool(name):
    return {"name": name, "description": "do not publish raw metadata",
            "inputSchema": {"type": "object", "properties": {"sid": {"default": "private-value"}}}}


class OfflineServer:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []

    def connect(self, host, timeout, context):
        server = self

        class Connection:
            def request(self, method, path, body, headers):
                server.calls.append((host, timeout, method, path, json.loads(body), headers.copy()))

            def getresponse(self):
                item = next(server.responses)
                if isinstance(item, Exception):
                    raise item
                return item

            def close(self):
                pass

        return Connection()


class Environment(dict):
    def __getitem__(self, key):
        if key == "LINGXING_MCP_KEY":
            raise AssertionError("unexpected LingXing credential access")
        return super().__getitem__(key)

    def get(self, key, default=None):
        return self[key] if key in self else default


class MCPCheckTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "LINGXING_MCP_KEY": "fake-test-key", "XYDC_MCP_TOKEN": "fake-test-token"
        }, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_daily_rank_read_is_limited_to_one_page_one_day_and_five_bound_terms(self):
        args = {"country": "US", "asin": "B0CHILD001", "start_date": "2026-11-29", "end_date": "2026-11-29",
                "filters": [{"field": "searchTerm", "type": "or", "filter": ["fixture faucet"]}],
                "page": 1, "page_size": 20}
        self.assertTrue(mcp.xiyou_call_allowed(mcp.XIYOU_DAILY_RANK, args))
        for override in ({"page": 2}, {"page_size": 21}, {"end_date": "2026-11-30"}, {"country": "GB"},
                         {"filters": [{"field": "searchTerm", "type": "or", "filter": ["fixture"] * 6}]},
                         {"filters": [{"field": "searchTerm", "type": "not", "filter": ["fixture"]}]}):
            self.assertFalse(mcp.xiyou_call_allowed(mcp.XIYOU_DAILY_RANK, {**args, **override}))

    def run_check(self, responses, name="xiyou", **options):
        server = OfflineServer(responses)
        with (patch.object(mcp.http.client, "HTTPSConnection", server.connect),
              patch.object(mcp.ssl, "create_default_context")):
            result = mcp.check(name, timeout=3, **options)
        return result, server.calls

    def test_lingxing_disabled_before_credential_lookup_or_connection(self):
        disabled = {"status": "disabled", "reason": "lingxing_direct_mcp_disabled"}
        with (patch.object(mcp.os, "environ", Environment(os.environ)),
              patch.object(mcp.http.client, "HTTPSConnection") as network,
              patch.object(mcp.ssl, "create_default_context") as tls):
            self.assertEqual(mcp.check("lingxing"), disabled)
            for options in ([], ["--read-shops"], ["--tool-schema", "ad_campaign_product_report"]):
                output = io.StringIO()
                with self.subTest(options=options), contextlib.redirect_stdout(output):
                    self.assertEqual(mcp.main(["lingxing", *options]), 2)
                self.assertEqual(json.loads(output.getvalue()), {"lingxing": disabled})
            with self.assertRaisesRegex(mcp.CheckError, disabled["reason"]):
                mcp.HTTPSClient(mcp.SERVICES["lingxing"], None, 3)
            # Revalidate the destination even if a client was constructed earlier.
            client = mcp.HTTPSClient(mcp.SERVICES["xiyou"], "fake-test-token", 3)
            client.service = mcp.SERVICES["lingxing"]
            with self.assertRaisesRegex(mcp.CheckError, disabled["reason"]):
                client.post({"jsonrpc": "2.0", "method": "notifications/initialized"})
            network.assert_not_called()
            tls.assert_not_called()

    def test_default_cli_only_checks_xiyou_even_when_both_keys_are_present(self):
        output = io.StringIO()
        server = OfflineServer([initialize(), Response(status=202), reply(2, {"tools": []})])
        with (patch.object(mcp.os, "environ", Environment(os.environ)),
              patch.object(mcp.http.client, "HTTPSConnection", server.connect),
              patch.object(mcp.ssl, "create_default_context"),
              contextlib.redirect_stdout(output)):
            self.assertEqual(mcp.main([]), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["lingxing"]["status"], "disabled")
        self.assertEqual(result["xiyou"]["status"], "verified")
        self.assertEqual([call[0] for call in server.calls], ["mcp.xydc.com"] * 3)

    def test_json_pages_negotiate_session_and_print_schema_field_names_only(self):
        data, calls = self.run_check([
            initialize(), Response(status=202),
            reply(2, {"tools": [tool("query_b")], "nextCursor": "page2"}),
            reply(3, {"tools": [tool("query_a")]}),
        ])
        self.assertEqual(data, {"status": "verified", "tools": [
            {"name": "query_a", "input_fields": ["sid"]},
            {"name": "query_b", "input_fields": ["sid"]},
        ]})
        self.assertEqual([call[4]["method"] for call in calls],
                         ["initialize", "notifications/initialized", "tools/list", "tools/list"])
        self.assertNotIn("id", calls[1][4])
        self.assertEqual(calls[3][4]["params"], {"cursor": "page2"})
        for host, timeout, method, path, _, headers in calls:
            self.assertEqual((host, timeout, method, path),
                             ("mcp.xydc.com", 3, "POST", "/mcp"))
            self.assertEqual(headers.get("Authorization"), "Bearer fake-test-token")
            self.assertNotIn("X-Mcp-Key", headers)
        self.assertNotIn("Mcp-Session-Id", calls[0][5])
        self.assertEqual(calls[2][5]["Mcp-Session-Id"], "fake-local-session")
        self.assertEqual(calls[2][5]["MCP-Protocol-Version"], "2025-03-26")

    def test_sse_skips_notifications_handles_multiline_and_does_not_wait_for_eof(self):
        stream = (b": keepalive\r\n\r\ndata: {\"jsonrpc\":\"2.0\","
                  b"\"method\":\"notifications/progress\"}\r\n\r\nevent: message\r\n"
                  b"data: {\"jsonrpc\":\"2.0\", \"id\":2,\r\n"
                  b"data: \"result\":{\"tools\":[]}}\r\n\r\ndata: never read\n")
        result, calls = self.run_check([initialize(), Response(status=202),
                                       Response(stream, "text/event-stream; charset=utf-8")], "xiyou")
        self.assertEqual(result, {"status": "verified", "tools": []})
        for host, _, _, path, _, headers in calls:
            self.assertEqual((host, path), ("mcp.xydc.com", "/mcp"))
            self.assertEqual(headers["Authorization"], "Bearer fake-test-token")
            self.assertNotIn("X-Mcp-Key", headers)

    def test_no_redirect_and_no_raw_server_errors(self):
        data, calls = self.run_check([Response(b"fake-test-key", status=307,
                                              Location="https://example.invalid/private")])
        self.assertEqual(len(calls), 1)
        self.assertEqual(data, {"status": "failed", "reason": "http_307"})
        error = b'{"jsonrpc":"2.0","id":1,"error":{"message":"fake-test-key"}}'
        data, _ = self.run_check([Response(error)])
        self.assertEqual(data["reason"], "server_jsonrpc_error")

    def test_repeated_cursor_detected(self):
        data, calls = self.run_check([initialize(), Response(status=202),
                                     reply(2, {"tools": [], "nextCursor": "loop"}),
                                     reply(3, {"tools": [], "nextCursor": "loop"})])
        self.assertEqual(data["reason"], "invalid_pagination_cursor")
        self.assertEqual(len(calls), 4)

    def test_no_credentials_skips_network_and_reports_configuration(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(mcp.http.client, "HTTPSConnection") as network:
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(mcp.main([]), 2)
        network.assert_not_called()
        data = json.loads(output.getvalue())
        self.assertEqual(data["lingxing"]["status"], "disabled")
        self.assertNotIn("required_env", data["lingxing"])
        self.assertEqual(data["xiyou"]["status"], "pending_configuration")

    def test_secret_echo_and_network_failures_are_redacted(self):
        data, _ = self.run_check([initialize(), Response(status=202),
                                 reply(2, {"tools": [tool("fake-test-token")]})])
        self.assertEqual(data, {"status": "failed", "reason": "unsafe_catalog_metadata"})
        for exc, reason in [(TimeoutError("fake-test-key"), "request_timed_out"),
                            (OSError("fake-test-key"), "transport_error")]:
            with self.subTest(reason=reason):
                result, _ = self.run_check([exc])
                self.assertEqual(result, {"status": "failed", "reason": reason})

    def business_fixtures(self, business_id="ad_auth_shops", required=()):
        wrapper_schemas = [
            {"name": "search", "inputSchema": {"type": "object", "properties": {
                "query": {"type": "string"}}, "required": ["query"]}},
            {"name": "action", "inputSchema": {"type": "object", "properties": {
                "tool_id": {"type": "string"}, "parameters": {"type": "object"}},
                "required": ["tool_id", "parameters"]}},
        ]
        contract = {"name": business_id, "description": "Business operation", "inputSchema": {
            "type": "object", "properties": {"sid": {"type": "integer", "default": "not disclosed"}},
            "required": list(required)}}
        search = {"content": [{"type": "text", "text": json.dumps({"tools": [contract]})}]}
        return [initialize(), Response(status=202), reply(2, {"tools": wrapper_schemas}),
                reply(1000, search)]

    def replay_business(self, responses, business_id, read_shops=False):
        """Preserve archived schema parser coverage without a transport or credential."""
        fixtures = iter(responses)
        calls = []

        class Replay:
            headers = {}

            def post(self, message):
                mcp.require_readonly_request(mcp.SERVICES["lingxing"], message)
                calls.append(message)
                with next(fixtures) as response:
                    if "id" in message:
                        return mcp.read_result(response, message["id"], float("inf"))

        client = Replay()
        schemas = mcp.catalog(client, "offline-marker")
        try:
            return mcp.discover_business(client, schemas, business_id, read_shops), calls
        except mcp.ContractPending as exc:
            return {"status": "pending_contract", "reason": str(exc)}, calls

    def test_optional_schema_and_whitelisted_shop_action(self):
        data, calls = self.replay_business(self.business_fixtures() + [
            reply(1001, {"structuredContent": {"data": [{"sid": 7, "profileId": 100,
                                                         "privateKey": "private-value"}]}})],
            business_id="ad_auth_shops", read_shops=True)
        self.assertEqual(data["shop_query"], {"sid_candidates": ["7"], "profile_ids": ["100"]})
        self.assertEqual(calls[-2]["params"], {"name": "search",
                                                 "arguments": {"query": "ad_auth_shops"}})
        self.assertEqual(calls[-1]["params"], {"name": "action", "arguments": {
            "tool_id": "ad_auth_shops", "parameters": {}}})
        self.assertNotIn("private-value", json.dumps(data))
        self.assertNotIn("default", data["input_schema"]["properties"]["sid"])

    def test_business_discovery_never_executes_the_report(self):
        business_id = "ad_campaign_product_report"
        data, calls = self.replay_business(self.business_fixtures(business_id, ["sid"]),
                                     business_id=business_id)
        self.assertEqual(data["input_schema"]["required"], ["sid"])
        self.assertEqual(len(calls), 4)
        self.assertEqual(calls[-1]["params"]["name"], "search")

    def test_unavailable_input_schema_blocks_search_or_action(self):
        data, calls = self.replay_business([initialize(), Response(status=202), reply(2, {"tools": [
            {"name": "search", "inputSchema": {"type": "object", "properties": {
                "wrong": {"type": "string"}}}}]})], business_id="ad_auth_shops", read_shops=True)
        self.assertEqual(data["status"], "pending_contract")
        self.assertEqual(len(calls), 3)
        data, calls = self.replay_business(self.business_fixtures(required=["sid"]),
                                     business_id="ad_auth_shops", read_shops=True)
        self.assertEqual(data["reason"], "shop_listing_requires_inputs")
        self.assertEqual(len(calls), 4)
        data, calls = self.replay_business(self.business_fixtures("unrelated_operation"),
                                     business_id="ad_auth_shops", read_shops=True)
        self.assertEqual(data["reason"], "business_schema_not_identified")
        self.assertEqual(len(calls), 4)

    def test_profile_id_never_populates_sid_or_verifies_unrecognized_result(self):
        data, _ = self.replay_business(self.business_fixtures() + [
            reply(1001, {"structuredContent": {"rows": [{"profile_id": 9}]}})],
            business_id="ad_auth_shops", read_shops=True)
        self.assertEqual(data["shop_query"], {"sid_candidates": [], "profile_ids": ["9"]})
        self.assertEqual(data["status"], "pending_contract")

    def test_schema_credentials_suppressed(self):
        data, calls = self.run_check(self.business_fixtures()[:3] + [reply(1000, {"structuredContent": {
            "name": "ad_auth_shops", "description": "as received: fake-test-key",
            "inputSchema": {"type": "object"}}})], name="lingxing", business_id="ad_auth_shops")
        self.assertEqual(data, {"status": "disabled", "reason": "lingxing_direct_mcp_disabled"})
        self.assertEqual(calls, [])

    def test_wrong_reply_id_fails_closed(self):
        result, _ = self.run_check([reply(5, {"protocolVersion": "2024-11-05"})])
        self.assertEqual(result["reason"], "wrong_reply_id")

    def test_transport_blocks_unknown_tools_and_nested_writes_before_connecting(self):
        lingxing = mcp.SERVICES["lingxing"]
        xiyou = mcp.HTTPSClient(mcp.SERVICES["xiyou"], "fake-test-token", 3)
        blocked = [
            (lingxing, "action", {"tool_id": "ad_campaign_update", "parameters": {}}),
            (lingxing, "action", {"tool_id": "ad_auth_shops", "params": {"tool_id": "ad_campaign_update"}}),
            (lingxing, "action", {"tool_id": "ad_auth_shops", "toolId": "ad_campaign_update"}),
            (lingxing, "action", {"tool_id": "ad_campaign_product_report", "parameters": {}}),
            (lingxing, "search", {"tool_ids": ["ad_auth_shops", "ad_campaign_update"]}),
            (lingxing, "get_keyword_info", {"country": "US", "keywords": ["shower head"]}),
            (xiyou, "get_unregistered_tool", {}),
            (xiyou, "update_keyword_bid", {}),
            (xiyou, "action", {"tool_id": "ad_auth_shops"}),
            (xiyou, "get_keyword_info", {"country": "US", "keywords": [{"tool_id": "update_keyword_bid"}]}),
            (xiyou, "get_account_credit_quota", {"params": {"tool": "update_keyword_bid"}}),
        ]
        with patch.object(mcp.http.client, "HTTPSConnection") as network:
            for client, name, args in blocked:
                with self.subTest(name=name, args=args), self.assertRaisesRegex(mcp.CheckError, "mcp_tool_not_allowlisted"):
                    if client is lingxing:
                        mcp.require_readonly_request(lingxing, {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                            "params": {"name": name, "arguments": args}})
                    else:
                        mcp.call_wrapper(client, name, args, 7)
            for message in (
                {"jsonrpc": "2.0", "id": 7, "method": "resources/write", "params": {}},
                {"jsonrpc": "2.0", "id": 7, "method": "tools/list", "params": {"name": "action"}},
                [{"jsonrpc": "2.0", "id": 7, "method": "tools/list", "params": {}}],
            ):
                with self.subTest(message=message), self.assertRaisesRegex(mcp.CheckError, "mcp_method_not_allowlisted"):
                    mcp.require_readonly_request(lingxing, message)
            unknown = mcp.Service("elsewhere.invalid", "/mcp", "NO_ENV", "Authorization")
            with self.assertRaisesRegex(mcp.CheckError, "mcp_service_not_allowlisted"):
                mcp.HTTPSClient(unknown, "fake-key", 3)
            network.assert_not_called()

    def test_vetted_xiyou_requests_pass_with_exact_provider_arguments(self):
        actions = [
            ("get_keyword_info", {"country": "US", "keywords": ["shower head", "bath tap"]}),
            ("get_asin_keyword_rank_trends", {"country": "US", "asin": "B0CHILD001", "keyword": "bath tap",
                                             "start_date": "2026-11-22", "end_date": "2026-11-29"}),
            ("get_account_credit_quota", {}),
        ]
        server = OfflineServer([reply(idx, {"structuredContent": {"status": 200}}) for idx in range(10, 13)])
        with (patch.object(mcp.http.client, "HTTPSConnection", server.connect),
              patch.object(mcp.ssl, "create_default_context")):
            client = mcp.HTTPSClient(mcp.SERVICES["xiyou"], "fake-test-token", 3)
            for idx, (name, args) in enumerate(actions, 10):
                self.assertEqual(mcp.call_wrapper(client, name, args, idx)["structuredContent"]["status"], 200)
        self.assertEqual([call[4]["params"] for call in server.calls],
                         [{"name": name, "arguments": args} for name, args in actions])
        self.assertTrue(all(call[0] == "mcp.xydc.com" for call in server.calls))


if __name__ == "__main__":
    unittest.main()
