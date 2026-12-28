"""Inspect the Xiyou MCP catalog. Direct LingXing diagnostics are disabled."""

import argparse
import http.client
import json
import math
import os
import re
import ssl
import sys
import time
from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class Service:
    host: str
    path: str
    key_env: str
    auth_header: str
    prefix: str = ""


SERVICES = {
    "lingxing": Service(
        "openmcp.lingxing.com", "/mcp-servers/lingxing-mcp", "LINGXING_MCP_KEY", "X-Mcp-Key"
    ),
    "xiyou": Service("mcp.xydc.com", "/mcp", "XYDC_MCP_TOKEN", "Authorization", "Bearer "),
}
_XIYOU = SERVICES["xiyou"]
_LINGXING_DISABLED = "lingxing_direct_mcp_disabled"
PROTOCOL = "2025-06-18"
SUPPORTED_VERSIONS = {PROTOCOL, "2025-03-26", "2024-11-05"}
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_PAGES = 64
BUSINESS_IDS = ("ad_auth_shops", "ad_campaign_product_report")
LINGXING_ACTION_IDS = ("ad_auth_shops",)
XIYOU_INPUTS = {
    "get_keyword_info": frozenset(("country", "keywords")),
    "get_asin_keyword_rank_trends": frozenset(("country", "asin", "keyword", "start_date", "end_date")),
    "get_account_credit_quota": frozenset(),
}
XIYOU_CONTEXT_FIELDS = frozenset(("intent_summary", "user_task"))
XIYOU_DAILY_RANK = "get_asin_keywords_daily"
XIYOU_RANK_PAGE_SIZE = 20


class CheckError(Exception):
    """All messages are safe, locally defined error codes."""


class ContractPending(CheckError):
    """The server's published contract is insufficient for this optional request."""


def visible_header(value):
    return isinstance(value, str) and 0 < len(value) <= 8192 and all(
        33 <= ord(char) <= 126 for char in value
    )


def decode_response(raw):
    try:
        return json.loads(raw)
    except (ValueError, UnicodeError, RecursionError):
        raise CheckError("invalid_json") from None


def rpc_result(message, request_id):
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        raise CheckError("invalid_jsonrpc_reply")
    if type(message.get("id")) is not int or message["id"] != request_id:
        raise CheckError("wrong_reply_id")
    if "error" in message:
        raise CheckError("server_jsonrpc_error")
    result = message.get("result")
    if not isinstance(result, dict):
        raise CheckError("invalid_result")
    return result


def read_result(response, request_id, deadline):
    content_type = response.getheader("Content-Type", "").split(";")[0].strip().lower()
    if content_type == "application/json":
        data = response.read(MAX_RESPONSE_BYTES + 1)
        if len(data) > MAX_RESPONSE_BYTES:
            raise CheckError("response_too_large")
        return rpc_result(decode_response(data), request_id)
    if content_type != "text/event-stream":
        raise CheckError("unexpected_content_type")

    # The HTTP stream can stay open after the applicable JSON-RPC event.
    chunks = []
    used = 0
    while time.monotonic() < deadline:
        raw = response.readline(MAX_RESPONSE_BYTES - used + 1)
        used += len(raw)
        if used > MAX_RESPONSE_BYTES:
            raise CheckError("response_too_large")
        line = raw.rstrip(b"\r\n")
        if line.startswith(b"data:"):
            data = line[5:]
            chunks.append(data[1:] if data.startswith(b" ") else data)
        elif not line and chunks:
            event = decode_response(b"\n".join(chunks))
            chunks.clear()
            if isinstance(event, dict) and event.get("id") == request_id:
                return rpc_result(event, request_id)
        if not raw:
            raise CheckError("missing_sse_reply")
    raise CheckError("request_timed_out")


def _require_transport(service):
    # No standalone LingXing transport, even for a handshake or schema check.
    if service == SERVICES["lingxing"]:
        raise CheckError(_LINGXING_DISABLED)
    if service is not _XIYOU:
        raise CheckError("mcp_service_not_allowlisted")


class HTTPSClient:
    """The service table is the sole destination source. HTTPSConnection never redirects."""

    def __init__(self, service, credential, timeout):
        _require_transport(service)
        if not visible_header(credential):
            raise CheckError("invalid_credential_format")
        self.service = service
        self.timeout = timeout
        self.headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            service.auth_header: service.prefix + credential,
        }

    def post(self, message):
        service = self.service
        _require_transport(service)
        require_readonly_request(service, message)
        connection = http.client.HTTPSConnection(
            service.host, timeout=self.timeout, context=ssl.create_default_context()
        )
        deadline = time.monotonic() + self.timeout
        try:
            connection.request("POST", service.path, json.dumps(message).encode(), self.headers)
            with connection.getresponse() as response:
                if not 200 <= response.status < 300:
                    raise CheckError(f"http_{response.status}")
                if message["method"] == "initialize":
                    session = response.getheader("Mcp-Session-Id")
                    if session is not None:
                        if not visible_header(session):
                            raise CheckError("invalid_session_header")
                        self.headers["Mcp-Session-Id"] = session
                if "id" in message:
                    return read_result(response, message["id"], deadline)
                return None
        finally:
            connection.close()


def catalog(client, credential):
    handshake = client.post({
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": PROTOCOL, "capabilities": {},
                   "clientInfo": {"name": "ruiyi-pilot-readonly-check", "version": "1.0"}},
    })
    version = handshake.get("protocolVersion")
    if not isinstance(version, str) or version not in SUPPORTED_VERSIONS:
        raise CheckError("unsupported_protocol_version")
    client.headers["MCP-Protocol-Version"] = version
    client.post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    tools_by_name = {}
    cursors = set()
    params = {}
    for page_number in range(MAX_PAGES):
        page = client.post({
            "jsonrpc": "2.0", "id": 2 + page_number,
            "method": "tools/list", "params": params,
        })
        entries = page.get("tools")
        if not isinstance(entries, list):
            raise CheckError("invalid_tool_list")
        for entry in entries:
            if not isinstance(entry, dict):
                raise CheckError("invalid_tool_entry")
            name = entry.get("name")
            schema = entry.get("inputSchema")
            if not isinstance(name, str) or not name or not isinstance(schema, dict):
                raise CheckError("invalid_tool_entry")
            fields = schema.get("properties", {})
            if not isinstance(fields, dict):
                raise CheckError("invalid_input_schema")
            # Never log descriptions, defaults, response bodies, sessions or cursors.
            # Reject catalogs that unexpectedly echo a credential in a displayed name.
            if any(credential in key for key in [name, *fields.keys()]):
                raise CheckError("unsafe_catalog_metadata")
            if name in tools_by_name and tools_by_name[name] != schema:
                raise CheckError("inconsistent_tool_entry")
            tools_by_name[name] = schema
        cursor = page.get("nextCursor")
        if cursor is None or cursor == "":
            return tools_by_name
        if not isinstance(cursor, str) or cursor in cursors:
            raise CheckError("invalid_pagination_cursor")
        cursors.add(cursor)
        params = {"cursor": cursor}
    raise CheckError("pagination_limit")


def normalized(value):
    return value.replace("_", "").replace("-", "").lower()


# Exact aliases only. Ambiguous contracts and required extra fields are never guessed.
IDENTIFIER_KEYS = {"id", "toolid", "toolname", "tool", "action", "actionid", "actionname",
                   "apiid", "apiname", "apicode", "method", "name"}
SEARCH_KEYS = IDENTIFIER_KEYS | {"keyword", "keywords", "query", "q", "toolids", "toolnames"}
PAYLOAD_KEYS = {"params", "parameters", "arguments", "input", "payload", "data"}


def lingxing_call_allowed(name, args):
    if name not in ("search", "action"):
        return False
    searching = name == "search"
    known_ids = BUSINESS_IDS if searching else LINGXING_ACTION_IDS
    aliases = SEARCH_KEYS if searching else IDENTIFIER_KEYS
    fields = {normalized(key): value for key, value in args.items()}
    if len(fields) != len(args):
        return False
    identifiers = fields.keys() & aliases
    if len(identifiers) != 1:
        return False
    identity = fields.pop(next(iter(identifiers)))
    if searching and isinstance(identity, list) and len(identity) == 1:
        identity = identity[0]
    if not isinstance(identity, str) or identity not in known_ids:
        return False
    if not fields:
        return True
    return not searching and len(fields) == 1 and all(key in PAYLOAD_KEYS and value == {} for key, value in fields.items())


def xiyou_daily_rank_allowed(args):
    if (args.keys() != {"country", "asin", "start_date", "end_date", "filters", "page", "page_size"}
            or args["country"] != "US" or not isinstance(args["asin"], str)
            or not re.fullmatch(r"[A-Z0-9]{10}", args["asin"])
            or type(args["page"]) is not int or args["page"] != 1
            or type(args["page_size"]) is not int or args["page_size"] != XIYOU_RANK_PAGE_SIZE):
        return False
    day = args["start_date"]
    try:
        if day != args["end_date"] or date.fromisoformat(day).isoformat() != day:
            return False
    except (TypeError, ValueError):
        return False
    filters = args["filters"]
    if not isinstance(filters, list) or len(filters) != 1 or not isinstance(filters[0], dict):
        return False
    term_filter = filters[0]
    if (term_filter.keys() != {"field", "type", "filter"} or term_filter["field"] != "searchTerm"
            or term_filter["type"] != "or"):
        return False
    words = term_filter["filter"]
    return isinstance(words, list) and 1 <= len(words) <= 5 and all(
        isinstance(word, str) and 1 <= len(word) <= 160 and word == word.strip()
        and not any(ord(char) < 32 or ord(char) == 127 for char in word) for word in words
    )


def xiyou_call_allowed(name, args):
    if name == XIYOU_DAILY_RANK:
        return xiyou_daily_rank_allowed(args)
    required = XIYOU_INPUTS.get(name)
    if required is None or not required <= args.keys() <= required | XIYOU_CONTEXT_FIELDS:
        return False
    for key, value in args.items():
        if key == "keywords":
            if not isinstance(value, list) or not value or not all(isinstance(word, str) and word.strip() for word in value):
                return False
        elif not isinstance(value, str) or (key in required and not value.strip()):
            return False
    return "country" not in required or args["country"] == "US"


def require_readonly_request(service, message):
    """Reject unknown RPC methods and nested write operations before opening a socket."""
    if service not in SERVICES.values():
        raise CheckError("mcp_service_not_allowlisted")
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        raise CheckError("mcp_method_not_allowlisted")
    method = message.get("method")
    if method == "notifications/initialized" and message.keys() == {"jsonrpc", "method"}:
        return
    params = message.get("params")
    if (message.keys() != {"jsonrpc", "id", "method", "params"} or type(message.get("id")) is not int
            or not isinstance(params, dict)):
        raise CheckError("mcp_method_not_allowlisted")
    if method == "initialize" and params.keys() == {"protocolVersion", "capabilities", "clientInfo"}:
        return
    if method == "tools/list" and (not params or (params.keys() == {"cursor"} and isinstance(params["cursor"], str))):
        return
    if method != "tools/call" or params.keys() != {"name", "arguments"}:
        raise CheckError("mcp_method_not_allowlisted")
    name, args = params["name"], params["arguments"]
    if not isinstance(name, str) or not isinstance(args, dict) or any(not isinstance(key, str) for key in args):
        raise CheckError("mcp_tool_not_allowlisted")
    allowed = (lingxing_call_allowed(name, args) if service == SERVICES["lingxing"] else xiyou_call_allowed(name, args))
    if not allowed:
        raise CheckError("mcp_tool_not_allowlisted")


def wrapper_args(schema, business_id, *, search):
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise ContractPending("unrecognized_wrapper_schema")
    props = schema.get("properties", {})
    required = schema.get("required", [])
    if (not isinstance(props, dict) or not isinstance(required, list)
            or not all(isinstance(item, str) for item in required)
            or any(k in schema for k in ("$ref", "oneOf", "anyOf", "allOf", "dependentRequired", "if"))):
        raise ContractPending("unrecognized_wrapper_schema")
    keys = SEARCH_KEYS if search else IDENTIFIER_KEYS
    candidates = [k for k in props if normalized(k) in keys]
    if len(candidates) != 1:
        raise ContractPending("ambiguous_wrapper_identifier")
    key = candidates[0]
    spec = props[key]
    if not isinstance(spec, dict):
        raise ContractPending("unrecognized_identifier_type")
    if spec.get("type") == "string":
        if "enum" in spec and business_id not in spec["enum"]:
            raise ContractPending("identifier_disallowed_by_schema")
        if "const" in spec and spec["const"] != business_id:
            raise ContractPending("identifier_disallowed_by_schema")
        value = business_id
    elif search and spec.get("type") == "array" and spec.get("items", {}).get("type") == "string":
        value = [business_id]
    else:
        raise ContractPending("unrecognized_identifier_type")
    args = {key: value}
    for extra in set(required) - {key}:
        detail = props.get(extra)
        if (not search and normalized(extra) in PAYLOAD_KEYS and isinstance(detail, dict)
                and detail.get("type") == "object" and not detail.get("required")
                and not detail.get("minProperties") and not any(
                    k in detail for k in ("$ref", "oneOf", "anyOf", "allOf", "if", "dependentRequired")
                )):
            args[extra] = {}
        else:
            raise ContractPending("other_required_wrapper_fields")
    return args


def call_wrapper(client, wrapper, args, request_id):
    result = client.post({
        "jsonrpc": "2.0", "id": request_id, "method": "tools/call",
        "params": {"name": wrapper, "arguments": args},
    })
    if result.get("isError"):
        raise CheckError("remote_tool_error")
    return result


def tool_data(result):
    # Some providers return structuredContent, others wrap JSON in a text ContentBlock.
    if isinstance(result.get("structuredContent"), (dict, list)):
        yield result["structuredContent"]
    for block in result.get("content", []):
        if isinstance(block, dict) and block.get("type") == "text":
            body = block.get("text")
            if isinstance(body, str):
                try:
                    encoded = body.strip()
                    if encoded.startswith("```json") and encoded.endswith("```"):
                        encoded = encoded[7:-3].strip()
                    yield json.loads(encoded)
                except (ValueError, RecursionError):
                    continue


def object_rows(payload):
    todo = [payload]
    while todo:
        value = todo.pop()
        if isinstance(value, dict):
            yield value
            todo.extend(v for v in value.values() if isinstance(v, (dict, list)))
        elif isinstance(value, list):
            todo.extend(reversed(value))


def business_contract(result, business_id):
    matches = []
    for payload in tool_data(result):
        for row in object_rows(payload):
            if not any(normalized(key) in IDENTIFIER_KEYS and val == business_id
                       for key, val in row.items()):
                continue
            for key in ("inputSchema", "input_schema", "parameters", "paramsSchema"):
                schema = row.get(key)
                if isinstance(schema, dict) and schema.get("type") == "object":
                    description = row.get("description", "")
                    matches.append((schema, description if isinstance(description, str) else ""))
                    break
    if not matches:
        raise ContractPending("business_schema_not_identified")
    schema, description = matches[0]
    if any(other != schema for other, _ in matches[1:]):
        raise ContractPending("conflicting_business_schemas")
    return schema, description


def schema_summary(schema):
    # Publish schema shape, descriptions and required fields, without examples or defaults.
    result = {key: schema[key] for key in ("type", "description", "required", "$ref")
              if key in schema}
    for key in ("properties", "$defs", "definitions"):
        if isinstance(schema.get(key), dict):
            result[key] = {name: schema_summary(spec) for name, spec in schema[key].items()
                           if isinstance(spec, dict)}
    if isinstance(schema.get("items"), dict):
        result["items"] = schema_summary(schema["items"])
    for key in ("oneOf", "allOf", "anyOf"):
        if isinstance(schema.get(key), list):
            result[key] = [schema_summary(spec) for spec in schema[key] if isinstance(spec, dict)]
    return result


def shops_summary(result):
    # Report SID candidates only when the response explicitly calls the field SID.
    sids = set()
    profile_ids = set()
    for payload in tool_data(result):
        for row in object_rows(payload):
            for key, value in row.items():
                if type(value) not in (int, str):
                    continue
                if normalized(key) == "sid":
                    sids.add(str(value))
                elif normalized(key) == "profileid":
                    profile_ids.add(str(value))
    return {"sid_candidates": sorted(sids), "profile_ids": sorted(profile_ids)}


def discover_business(client, schemas, business_id, read_shops):
    if business_id not in BUSINESS_IDS or (read_shops and business_id != "ad_auth_shops"):
        raise CheckError("business_operation_not_allowed")
    args = wrapper_args(schemas.get("search"), business_id, search=True)
    result = call_wrapper(client, "search", args, 1000)
    schema, description = business_contract(result, business_id)
    output = {"business_id": business_id, "description": description,
              "input_schema": schema_summary(schema)}
    if read_shops:
        if (schema.get("required") or schema.get("minProperties") or any(
                key in schema for key in ("$ref", "oneOf", "anyOf", "allOf", "if", "dependentRequired")
        )):
            raise ContractPending("shop_listing_requires_inputs")
        args = wrapper_args(schemas.get("action"), business_id, search=False)
        result = call_wrapper(client, "action", args, 1001)
        output["shop_query"] = shops_summary(result)
        if not output["shop_query"]["sid_candidates"]:
            output["status"] = "pending_contract"
            output["reason"] = "no_explicit_sid_in_reply"
    return output


def check(name, timeout=10, business_id=None, read_shops=False):
    # Reject before touching the environment. This also covers the default
    # all-services CLI and its legacy schema/shop switches.
    if name == "lingxing":
        return {"status": "disabled", "reason": _LINGXING_DISABLED}
    if name != "xiyou" or business_id is not None or read_shops:
        return {"status": "failed", "reason": "business_operation_not_allowed"}
    service = _XIYOU
    credential = os.environ.get(service.key_env)
    if not credential:
        return {"status": "pending_configuration", "required_env": service.key_env}
    if not visible_header(credential):
        return {"status": "failed", "reason": "invalid_credential_format"}
    try:
        client = HTTPSClient(service, credential, timeout)
        schemas = catalog(client, credential)
        output = {"tools": [{"name": key, "input_fields": sorted(value.get("properties", {}))}
                            for key, value in sorted(schemas.items())]}
        serialized = json.dumps(output, ensure_ascii=False)
        sensitive = [credential, client.headers.get("Mcp-Session-Id")]
        if any(item and (item in serialized or json.dumps(item, ensure_ascii=False)[1:-1] in serialized)
               for item in sensitive):
            raise CheckError("unsafe_catalog_metadata")
    except ContractPending as exc:
        return {"status": "pending_contract", "reason": str(exc)}
    except CheckError as exc:
        return {"status": "failed", "reason": str(exc)}
    except TimeoutError:
        return {"status": "failed", "reason": "request_timed_out"}
    except (OSError, http.client.HTTPException):
        return {"status": "failed", "reason": "transport_error"}
    except (UnicodeError, ValueError, RecursionError, TypeError, AttributeError):
        return {"status": "failed", "reason": "transport_or_response_error"}
    return {"status": "verified", **output}


def parse_timeout(value):
    try:
        seconds = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a number of seconds") from None
    if not math.isfinite(seconds) or not 0 < seconds <= 60:
        raise argparse.ArgumentTypeError("must be greater than 0 and at most 60 seconds")
    return seconds


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", choices=["all", *SERVICES], nargs="?", default="all")
    parser.add_argument("--timeout", type=parse_timeout, default=10.0,
                        help="socket timeout per request in seconds (default 10, maximum 60)")
    operation = parser.add_mutually_exclusive_group()
    operation.add_argument("--tool-schema", choices=BUSINESS_IDS,
                           help="legacy LingXing option, disabled")
    operation.add_argument("--read-shops", action="store_true",
                           help="legacy LingXing option, disabled")
    args = parser.parse_args(argv)
    business_id = "ad_auth_shops" if args.read_shops else args.tool_schema
    if business_id and args.service != "lingxing":
        parser.error("use service lingxing with --tool-schema or --read-shops")
    names = SERVICES if args.service == "all" else [args.service]
    result = {name: check(name, args.timeout, business_id, args.read_shops) for name in names}
    print(json.dumps(result, ensure_ascii=True, indent=2))
    statuses = {item["status"] for item in result.values()}
    if "failed" in statuses:
        return 1
    if statuses & {"pending_configuration", "pending_contract"} or statuses == {"disabled"}:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
