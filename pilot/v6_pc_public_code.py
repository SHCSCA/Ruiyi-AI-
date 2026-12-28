"""Byte-exact local candidates for the two PC bundles, with no application imports.

The caller must still verify the hosted server's authorization and ETag. A
matching path alone is never permission to serve the file.
"""
from __future__ import annotations

from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import re


# Public URL paths in the workbench's original evaluation and cascade order.
STYLES = (
    "v6-assets/workbench.css",
    "v6-assets/source-review.css",
    "v6-assets/source-hub.css",
    "v6-assets/products.css",
    "v6-assets/channels.css",
    "v6-assets/focus-settings.css",
    "v6-assets/sp-filters.css",
    "v6-assets/execution.css",
    "v6-assets/ad-pulse.css",
    "v6-assets/term-report.css",
    "v6-assets/group-compare.css",
    "v6-assets/matrix-pc.css",
    "v6-assets/manual-review.css",
    "v6-assets/receipt-status.css",
    "v6-assets/timing-roster.css",
)
SCRIPTS = (
    "v5-shell.js",
    "v6-assets/source-file.js",
    "v6-assets/source-match.js",
    "v6-assets/source-review.js",
    "v6-assets/source-period.js",
    "v6-assets/source-ops.js",
    "v6-assets/operation-display.js",
    "v6-assets/native-operations.js",
    "v6-assets/execution.js",
    "v6-assets/ad-pulse.js",
    "v6-assets/term-group-day.js",
    "v6-assets/term-report.js",
    "v6-assets/sp-placements.js",
    "v6-assets/matrix-targets.js",
    "v6-assets/group-compare.js",
    "v6-assets/source-hub.js",
    "v6-assets/data-center.js",
    "v6-assets/brand.js",
    "v6-assets/cost-check.js",
    "v6-assets/evidence-notes.js",
    "v6-assets/channels.js",
    "v6-assets/target-days.js",
    "v6-assets/focus-settings.js",
    "v6-assets/sp-filters.js",
    "v6-assets/products.js",
    "v6-assets/settings.js",
    "v6-assets/manual-review.js",
    "v6-assets/receipt-status.js",
    "v6-assets/timing-strategy.js",
    "v6-assets/timing-roster.js",
    "v5-workbench.js",
)

_ROOT = Path(__file__).resolve().parent / "static"
_PATH = re.compile(r"/pc-static/([0-9a-f]{64})\.(js|css)")


@lru_cache(maxsize=2)
def _bundle(kind: str) -> tuple[bytes, str]:
    # Cache only the two fixed, immutable byte sequences. Never use a request
    # path or digest as a file name or a cache key.
    names, separator = (SCRIPTS, b"\n;\n") if kind == "js" else (STYLES, b"\n")
    chunks = []
    for name in names:
        file = _ROOT / name.replace("v6-assets/", "v6/")
        if file.resolve(strict=True) != file or not file.is_file():
            raise OSError("invalid_pc_asset")
        chunks.append(file.read_bytes())
    body = separator.join(chunks)
    return body, sha256(body).hexdigest()


def lookup(path: str) -> tuple[bytes, str, str] | None:
    """Return identity bytes, the hosted weak ETag and Content-Type on an exact hit."""
    match = _PATH.fullmatch(path) if isinstance(path, str) else None
    if match is None:
        return None
    digest, kind = match.groups()
    try:
        body, actual = _bundle(kind)
    except (OSError, RuntimeError):
        # Missing, unreadable or redirected assets leave delivery to the host.
        return None
    if actual != digest:
        return None
    mime = "text/javascript" if kind == "js" else "text/css"
    return body, f'W/"{actual}.{kind}"', mime + "; charset=utf-8"
