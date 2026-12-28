"""One sealed M1 exception only. Missing authorization or evidence keeps readiness blocked."""
from __future__ import annotations

import copy
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re

# Digests of the redacted 2026-12-14 legacy7-verified handover. Bind ALL counts, destinations,
# the batch-scoped snapshot reference and each individual review reference. No row data or DSN.
M1_FROZEN = "da549f6ef9a8a2d0b4a882d0d87a850bd3609094690d7342e39adbdc2ab7d377"
M1_DATABASE = "7a140ef4fbd630a71b5db53c921c87f99da4d3ee6d8771096f7715196ce1a036"
SCHEMA = "w6.legacy-custody.1"


def canonical(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def evidence_digest(report, *, frozen):
    """The old M1 receipt predates two derived totals. Check those independently if present."""
    proof = copy.deepcopy(report)
    proof.pop("checked_at", None)
    proof.pop("stage", None)
    counts = proof["counts"]
    if counts.pop("itemized", 8) != 8 or counts.pop("outside_review", 0) != 0:
        raise ValueError("outside M1 inventory")
    if not frozen:
        # The formal audit service cannot open a legacy file. It replays the manifest,
        # destination and row digests against PG. The custodian attests the frozen side.
        proof["search_terms"].pop("frozen_copy")
        for row in proof["items"][:7]:
            row.pop("original_row")
            row.pop("distinct_store_key")
    return sha256(canonical(proof)).hexdigest()


def _binding(report):
    if evidence_digest(report, frozen=False) != M1_DATABASE:
        raise ValueError("unrecognized M1 exception")
    fields = ("review_ref", "kind", "ordinal", "count", "reason", "destination")
    return dict(schema=SCHEMA, snapshot_ref=report["snapshot_ref"], database_sha256=M1_DATABASE,
                replay_sha256=M1_FROZEN, items=[{k: row[k] for k in fields} for row in report["items"]])


def unsigned_receipt(report, frozen_sha256):
    """Create a form, never a signature. The session receipt authenticates a count only."""
    if evidence_digest(report, frozen=True) != M1_FROZEN or not re.fullmatch("[0-9a-f]{64}", frozen_sha256):
        raise ValueError("M1 replay mismatch")
    return dict(payload={**_binding(report), "frozen_sha256": frozen_sha256, "checked_at": report["checked_at"],
                         "custodian": None, "signed_at": None, "decision": "pending",
                         "ownership_and_retention_record": None, "revocation_and_rotation_record": None},
                signature=None)


def _timestamp(value):
    t = datetime.fromisoformat(value)
    if t.tzinfo is None:
        raise ValueError("missing time zone")
    return t


def verify(report, receipt, trusted_key):
    """The detached Ed25519 signature covers the canonical, complete payload, including item order."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        data = receipt["payload"]
        if set(receipt) != {"payload", "signature"} or not re.fullmatch("[0-9a-f]{64}", trusted_key):
            return False
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(trusted_key))
        key.verify(bytes.fromhex(receipt["signature"]), canonical(data))
        binding = _binding(report)
        if set(data) != set(binding) | {"frozen_sha256", "checked_at", "custodian", "signed_at", "decision",
                                       "ownership_and_retention_record", "revocation_and_rotation_record"}:
            return False
        if canonical({k: data[k] for k in binding}) != canonical(binding):
            return False
        if data["decision"] != "retain_quarantine_and_exclusion" or not re.fullmatch(
                "[0-9a-f]{64}", data["frozen_sha256"]):
            return False
        if not _timestamp(data["checked_at"]) <= _timestamp(data["signed_at"]) <= datetime.now(timezone.utc):
            return False
        for k in ("custodian", "ownership_and_retention_record", "revocation_and_rotation_record"):
            if not re.fullmatch(r"[\w./-]{2,128}", data[k]) or data[k].casefold() in {"pending", "none", "null"}:
                return False
        return True
    except (InvalidSignature, KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return False


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("ambiguous receipt")
    return dict(pairs)


def signed_exception(db, ctx, batch):
    """Read-only entry point. The public key is provisioned independently in protected service config."""
    path = os.environ.get("RUIYI_W6_LEGACY_RECEIPT")
    trusted = os.environ.get("RUIYI_W6_LEGACY_PUBLIC_KEY_HEX")
    if not path or not trusted:
        return False
    try:
        from v6_legacy_exceptions import _review

        file = Path(path)
        if not file.is_absolute() or file.resolve(strict=True) != file or not file.is_file():
            return False
        if file.stat().st_size > 32768:
            return False
        receipt = json.loads(file.read_bytes(), object_pairs_hook=_unique)
        return verify(_review(db, ctx, batch, None), receipt, trusted)
    except (ImportError, KeyError, TypeError, ValueError, OSError, RecursionError):
        return False
