"""Versioned Lingxing advertising field contract, independent of network and storage.

The row gate protects business projections, not raw intake. A passing row gate
never implies authorization, complete pagination, reconciliation or PG readback.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Iterator
from urllib.parse import unquote

VERSION = "lx-ads/1.0.0"
V2_VERSION = "lx-ads/2.0.0"
V3_VERSION = "lx-ads/3.0.0"
CONTRACT_PATH = Path(__file__).with_name("docs") / "lx_contract_v1.json"
V2_CONTRACT_PATH = CONTRACT_PATH.with_name("lx_contract_v2.json")
V3_CONTRACT_PATH = CONTRACT_PATH.with_name("lx_contract_v3.json")
V1_SHA256 = "89b5dbc6e6a4bf6df9fa34638c9c47ebd8e49c0b4ff87555f27f736203d010b1"
V2_SHA256 = "36b1eba05a84ee706f2029316deb12456d283ddcd8fffb4a6f9c3caaac1d9358"
V3_SHA256 = "8e1da2df3157514a81c4c82e20ce73c3933069b7ef503057626f234d71ea47e5"
V3_INDEX_SHA256 = "f8faebdcd96953c4520a3d6c0ef8bbf478076450298f2eae4f80d3292ce40f6e"
V3_CANONICAL_SHA256 = "b6eda7181b9ec7a40fe898b3c2e5539269a2afa150a0397f3414b243b7a1fd32"
# Keep the wire string independently of the additional paths it encodes.
ENCODED = frozenset({"bidding", "expression", "resolved_expression"})
_REDACTED = "[REDACTED]"
_SECRET = re.compile(
    r".*(?:password|passwd|accesstoken|refreshtoken|idtoken|authtoken|"
    r"apikey|appsecret|clientsecret|secretkey|signature|authorization|"
    r"privatekey|cookie|signedurl|webhooksecret|credential|sessiontoken|"
    r"securitytoken|authticket|signkey|accesskeyid|secretaccesskey)$"
)
_AUTH_TEXT = re.compile(
    r"(?i)(?:\b(?:bearer|basic)\s+[a-z0-9_.+/=-]{12,}|"
    r"(?:^|[?&;\s])(?:x-amz-[\w-]+|(?:access|refresh|id)[_-]?token|"
    r"token|sig(?:n(?:ature)?)?|key-pair-id|policy|credential|"
    r"app[_-]?secret|api[_-]?key|password|authorization|expires|"
    r"x-goog-[\w-]+)\s*=)"
)
_FIELD = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]{0,127}")
_MONEY = re.compile(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?")
_ID = re.compile(r"\d+")
# Match the raw string without parsing, normalizing, unquoting or requesting it.
# No userinfo, port, query, fragment, alternate path or encoded delimiter.
_UUID = r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}"
_AMAZON_PUBLIC_URL = re.compile(
    r"https://(?:m\.media-amazon\.com/images/S/"
    r"[a-zA-Z0-9]{2}-[a-zA-Z0-9]{2}-[a-zA-Z0-9]{8}-[a-zA-Z0-9]{4}/"
    + _UUID + r"\.(?:jpg|mp4)|www\.amazon\.com/(?:stores/page/" + _UUID + r"|dp/[A-Z0-9]{10}))"
)


def _secret_name(name: str) -> bool:
    lower = re.sub(r"[^a-z0-9]", "", name.casefold())
    return lower in {"sign", "token", "secret", "auth", "sessionid", "xapikey", "url",
                     "nexttoken", "appid", "appkey", "accesskey"} or bool(_SECRET.fullmatch(lower))


def _sensitive_field(name: str, value: Any) -> bool:
    if name == "url":
        if value is None or value == "":
            return False
        return not (isinstance(value, str) and _AMAZON_PUBLIC_URL.fullmatch(value))
    return _secret_name(name)


def _sensitive_text(value: str) -> bool:
    return bool(_AUTH_TEXT.search(unquote(value)))


def _no_constant(_: str) -> None:
    raise ValueError("non-finite JSON number")


def _unique_keys(pairs: list[tuple]) -> dict:
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("duplicate JSON key")
        result[k] = v
    return result


def strict_loads(raw: str | bytes) -> Any:
    """Do not silently round decimals, coalesce repeated keys or accept NaN."""
    return json.loads(raw, parse_float=Decimal, parse_constant=_no_constant,
                      object_pairs_hook=_unique_keys)


def redact_sensitive(value: Any) -> Any:
    """Return a safe copy for evidence. Preserve unmodified JSON strings verbatim.

    If an encoded object contains a secret, redact the whole string instead of
    re-serializing its siblings with changed number precision or byte order.
    """
    if isinstance(value, dict):
        return {key: _REDACTED if _sensitive_field(str(key), v) else redact_sensitive(v)
                for key, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_sensitive(v) for v in value]
    if isinstance(value, str):
        if _sensitive_text(value):
            return _REDACTED
        if value.lstrip().startswith(("{", "[")):
            try:
                obj = strict_loads(value)
            except (ValueError, RecursionError):
                # Malformed embedded credentials must not reappear in logs.
                if any(_secret_name(k) for k in re.findall(r'"([^"]+)"\s*:', value)):
                    return _REDACTED
            else:
                if obj != redact_sensitive(obj):
                    return _REDACTED
    return value


def _type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, Decimal):
        if not value.is_finite():
            return "invalid"
        return "integer" if value.as_tuple().exponent >= 0 else "number"
    if isinstance(value, float):
        return "number" if math.isfinite(value) else "invalid"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "invalid"


def _path(parent: str, field: str) -> str:
    if _FIELD.fullmatch(field):
        return parent + "." + field if parent else field
    # Arbitrary dynamic keys might themselves contain sensitive data. Never
    # interpolate them into a report, and never interpret dots as nested paths.
    return (parent + "." if parent else "") + "<nonstandard-key>"


def encoded_fields(endpoint_id: int, version: str) -> frozenset[str]:
    # Portfolio budget is JSON. Campaign budget is a scalar.
    return ENCODED | {"budget"} if version != VERSION and endpoint_id == 47 else ENCODED


def walk_row(row: dict, emit, flag, *, encoded_keys=ENCODED) -> None:
    """Emit one field occurrence at a time. Do not collapse repeated array items."""
    def walk(node, parent, encoded=False, depth=0):
        if depth > 64:
            flag("depth_limit", parent, True)
            return
        if isinstance(node, list):
            for elem in node:
                if isinstance(elem, (dict, list)):
                    walk(elem, parent + "[]", encoded, depth + 1)
                else:
                    emit(parent + "[]", elem, encoded)
                    if isinstance(elem, str) and redact_sensitive(elem) != elem:
                        flag("sensitive_field", parent + "[]", True)
            return
        for key, val in node.items():
            if not isinstance(key, str) or not _FIELD.fullmatch(key):
                flag("nonstandard_key", _path(parent, ""), True)
                continue
            path = _path(parent, key)
            if _sensitive_field(key, val) or (isinstance(val, str) and redact_sensitive(val) != val):
                flag("sensitive_field", path, True)
                continue
            emit(path, val, encoded)
            if isinstance(val, (dict, list)):
                walk(val, path, encoded, depth + 1)
            elif key in encoded_keys and isinstance(val, str) and val.strip():
                try:
                    decoded = strict_loads(val)
                except (ValueError, RecursionError):
                    flag("invalid_embedded_json", path, True)
                    continue
                if not isinstance(decoded, (dict, list)) or (key == "budget" and not isinstance(decoded, dict)):
                    flag("invalid_embedded_json", path, True)
                    continue
                walk(decoded, path, True, depth + 1)
    walk(row, "")


def v3_bytes(path: Path) -> bytes:
    """Return the original LF snapshot, accepting either its sealed parts or its historical bytes."""
    raw = path.read_bytes().replace(b"\r\n", b"\n")
    digest = hashlib.sha256(raw).hexdigest()
    if digest == V3_INDEX_SHA256:
        index = strict_loads(raw)
        if (index["schema"] != "lx-ads/3.parts.1" or index["historical_sha256"] != V3_SHA256
                or index["canonical_sha256"] != V3_CANONICAL_SHA256):
            raise ValueError("Lingxing contract manifest mismatch")
        blocks = []
        for part in index["parts"]:
            file = path.with_name(part["file"])
            if file.is_symlink() or not file.is_file():
                raise ValueError("missing Lingxing contract part")
            data = file.read_bytes().replace(b"\r\n", b"\n")
            if hashlib.sha256(data).hexdigest() != part["sha256"]:
                raise ValueError("Lingxing contract part digest mismatch")
            entries = strict_loads(data)
            if (not all(e["group"] == part["group"] for e in entries)
                    or [e["id"] for e in entries] != part["ids"]):
                raise ValueError("Lingxing contract part identity mismatch")
            blocks.append(data.removeprefix(b"[\n").removesuffix(b"\n]\n"))
        header = json.dumps(index["metadata"], ensure_ascii=False).encode()[:-1]
        raw = header + b',\n  "endpoints": [\n' + b",\n".join(blocks) + b"\n  ]\n}\n"
    if hashlib.sha256(raw).hexdigest() != V3_SHA256:
        raise ValueError("Lingxing contract digest mismatch")
    canonical = json.dumps(json.loads(raw), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    if hashlib.sha256(canonical.encode()).hexdigest() != V3_CANONICAL_SHA256:
        raise ValueError("Lingxing normalized contract mismatch")
    return raw


def snapshot_bytes(path: Path, version: str) -> bytes:
    """The deterministic builder and the runtime loader must observe identical bytes."""
    return v3_bytes(path) if version == V3_VERSION else path.read_bytes().replace(b"\r\n", b"\n")


@lru_cache(maxsize=3)
def _snapshot(version: str) -> dict:
    versions = {
        VERSION: (CONTRACT_PATH, V1_SHA256, None),
        V2_VERSION: (V2_CONTRACT_PATH, V2_SHA256, VERSION),
        V3_VERSION: (V3_CONTRACT_PATH, V3_SHA256, V2_VERSION),
    }
    if version not in versions:
        raise ValueError("unsupported Lingxing contract version")
    # Git can materialize CRLF on Windows. Pin the canonical LF bytes.
    path, expected, parent = versions[version]
    raw = snapshot_bytes(path, version)
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("Lingxing contract digest mismatch")
    result = strict_loads(raw)
    entries = result["endpoints"]
    if (result["version"] != version or [item["id"] for item in entries] != list(range(1, 67))
            or len({e["path"] for e in entries if e["path"]}) != sum(bool(e["path"]) for e in entries)):
        raise ValueError("invalid Lingxing contract identity")
    if parent:
        base = _snapshot(parent)
        if (result["base_version"] != parent or result["base_sha256"] != versions[parent][1]
                or any(new["path"] != old["path"] for new, old in zip(entries, base["endpoints"]))):
            raise ValueError("Lingxing contract baseline mismatch")
    return result


def load_contract(version: str = VERSION) -> dict:
    """Return an independent copy suitable for import into PostgreSQL."""
    return copy.deepcopy(_snapshot(version))


def _lookup(id_or_path: int | str, version: str) -> dict:
    entries = _snapshot(version)["endpoints"]
    if type(id_or_path) is int and 1 <= id_or_path <= 66:
        return entries[id_or_path - 1]
    if isinstance(id_or_path, str) and id_or_path:
        for item in entries:
            if item["path"] == id_or_path:
                return item
    raise KeyError("unknown Lingxing advertising endpoint; use catalogue id or exact API path")


def endpoint_contract(id_or_path: int | str, version: str = VERSION) -> dict:
    return copy.deepcopy(_lookup(id_or_path, version))


def iter_fields(version: str = VERSION) -> Iterator[dict]:
    for item in _snapshot(version)["endpoints"]:
        for field in item["fields"]:
            yield {"version": version, "endpoint_id": item["id"], "endpoint_path": item["path"],
                   "proposed_table": item["proposed_table"], **copy.deepcopy(field)}


def _valid_value(value: Any, field: dict) -> bool:
    unit = field["unit"]
    if isinstance(value, bool):
        return unit not in {"identifier", "currency", "count", "allocated_count"}
    if unit == "identifier":
        # Opaque string IDs (e.g. an audience segment) are not numeric IDs.
        if isinstance(value, str) and "string" in field["types"]:
            return bool(value.strip())
        return isinstance(value, (int, Decimal, str)) and bool(_ID.fullmatch(str(value)))
    if unit in {"currency", "count", "allocated_count"}:
        if not _MONEY.fullmatch(str(value)):
            return False
        try:
            number = Decimal(str(value))
            return number.is_finite() and (unit != "count" or number == number.to_integral_value())
        except InvalidOperation:
            return False
    if field["required"] and isinstance(value, str):
        return bool(value.strip()) or (value == "" and field.get("blank_observed", False))
    return True


def inspect_rows(id_or_path: int | str, rows: Iterable[dict], version: str = VERSION) -> dict:
    """Compare *one page* of business rows with the accepted contract.

    Missing, null, a literal zero and an empty page are separate outcomes. A
    null already present in a sample is evidence, not acceptance of missing
    critical metrics. Identifiers are never coerced through a floating point.
    The caller must keep the ODS page for any failure or warning.
    """
    endpoint = _lookup(id_or_path, version)
    encoded_keys = encoded_fields(endpoint["id"], version)
    by_path = {f["path"]: f for f in endpoint["fields"]}
    required = {name for name, f in by_path.items() if f["required"] and "." not in name}
    found = defaultdict(set)
    problems = {}
    count = 0

    def flag(code, path, blocking, actual=None):
        key = (code, path, actual)
        if key not in problems:
            issue = {"code": code, "path": path, "blocking": blocking,
                     "first_row": count or None, "count": 0}
            if actual:
                issue["actual_type"] = actual
            problems[key] = issue
        problems[key]["count"] += 1

    def emit(path, value, encoded):
        actual = _type(value)
        found[path].add(actual)
        spec = by_path.get(path)
        if actual == "invalid":
            flag("invalid_value", path, True)
        elif not spec:
            flag("new_path", path, False, actual)
        elif actual == "null":
            if spec["required"] and not spec["nullable"]:
                flag("required_null", path, True)
            elif spec["types"] and "null" not in spec["types"]:
                flag("unexpected_null", path, False)
        else:
            if not spec["types"] or spec["types"] == ["null"]:
                flag("first_value", path, spec["required"], actual)
            elif actual not in spec["types"]:
                flag("type_drift", path, spec["required"], actual)
            if not _valid_value(value, spec):
                flag("invalid_value", path, spec["required"], actual)

    if endpoint["status"] != "observed":
        flag("no_observed_contract", "", True)
    for count, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            flag("invalid_row", "", True)
            continue
        for key in sorted(required - row.keys()):
            flag("missing_required", key, True)
        if endpoint["id"] == 1:
            for key in ("operate_before", "operate_after"):
                if not isinstance(row.get(key), list):
                    continue
                for item in row[key]:
                    if not isinstance(item, dict):
                        flag("invalid_change", key + "[]", True)
                        continue
                    for sub in ("code", "value"):
                        if sub not in item:
                            flag("missing_required", key + "[]." + sub, True)
        if version == V3_VERSION and endpoint["id"] == 50 and "asin" in row and row["asin"] is None:
            flag("unattributed_asin", "asin", False)
        if version == V3_VERSION and endpoint["id"] == 57 and row.get("asin") == []:
            flag("empty_asin_array", "asin", True)
        if version != VERSION and endpoint["id"] in {14, 56}:
            if sum(row.get(k) is not None for k in ("keyword_id", "target_id")) != 1:
                flag("ambiguous_target", "keyword_id", True)
            elif endpoint["id"] == 56:
                active = (("keyword_text", "keyword_state", "match_type") if row.get("keyword_id") is not None
                          else ("expression", "resolved_expression", "target_state"))
                for key in active:
                    if key in row and row[key] is None:
                        flag("required_null", key, True)
        walk_row(row, emit, flag, encoded_keys=encoded_keys)
    if not count:
        flag("empty_sample", "", True)
    return {"version": version, "endpoint_id": endpoint["id"], "row_count": count,
            "publishable": not any(issue["blocking"] for issue in problems.values()),
            "issues": list(problems.values()),
            "observed_types": {path: sorted(types) for path, types in sorted(found.items())}}
