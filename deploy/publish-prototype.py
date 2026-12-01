"""Publish only the static HTML from the current main commit after its push CI passes."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.request import Request, urlopen

REPOSITORY = "SHCSCA/Ruiyi-AI-"
ORIGIN = f"https://github.com/{REPOSITORY}.git"
WORKFLOW = "validate-prototype.yml"
SITE = Path("/www/wwwroot/ruiyi.shcai.top")
STATE = Path("/var/lib/ruiyi-prototype")
MAX_HTML_BYTES = 2 * 1024 * 1024


def main_head():
    output = subprocess.check_output(
        ["git", "ls-remote", ORIGIN, "refs/heads/main"], text=True, timeout=20
    ).strip()
    if not output:
        return None
    sha, ref = output.split()
    if ref != "refs/heads/main" or not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise RuntimeError("Unexpected main branch response")
    return sha


def read_https(url, limit):
    request = Request(url, headers={"User-Agent": "ruiyi-prototype-deploy"})
    with urlopen(request, timeout=15) as response:
        content = response.read(limit + 1)
    if len(content) > limit:
        raise RuntimeError(f"Response exceeded {limit} bytes")
    return content


def successful_run(sha):
    endpoint = f"https://api.github.com/repos/{REPOSITORY}/actions/workflows/{WORKFLOW}/runs"
    query = f"branch=main&event=push&head_sha={sha}&per_page=1"
    runs = json.loads(read_https(f"{endpoint}?{query}", 1024 * 1024))["workflow_runs"]
    if not runs:
        return None
    run = runs[0]
    if (
        run["head_sha"] == sha
        and run["head_branch"] == "main"
        and run["event"] == "push"
        and run["status"] == "completed"
        and run["conclusion"] == "success"
    ):
        return run["id"]
    return None


@contextmanager
def staged_file(target, content, mode):
    descriptor, name = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    try:
        with os.fdopen(descriptor, "wb") as staged:
            staged.write(content)
            os.fchmod(staged.fileno(), mode)
        yield Path(name)
    finally:
        Path(name).unlink(missing_ok=True)


def publish():
    sha = main_head()
    if sha is None:
        print("Waiting for the first main commit.", flush=True)
        return
    marker = STATE / "deployment.json"
    index = SITE / "index.html"
    if marker.is_file() and index.is_file():
        previous = json.loads(marker.read_text(encoding="utf-8"))
        if previous["commit"] == sha and previous["sha256"] == hashlib.sha256(index.read_bytes()).hexdigest():
            return

    run_id = successful_run(sha)
    if run_id is None:
        print(f"Waiting for successful push CI for {sha}.", flush=True)
        return

    url = f"https://raw.githubusercontent.com/{REPOSITORY}/{sha}/prototype/index.html"
    content = read_https(url, MAX_HTML_BYTES)
    if not content.decode("utf-8").lstrip().lower().startswith("<!doctype html>"):
        raise RuntimeError("Expected a UTF-8 HTML5 document")
    manifest = {
        "commit": sha,
        "workflow_run": run_id,
        "sha256": hashlib.sha256(content).hexdigest(),
    }
    with staged_file(index, content, 0o644) as html, staged_file(
        marker, (json.dumps(manifest) + "\n").encode(), 0o640
    ) as record:
        if main_head() != sha:
            print(f"Main changed before deployment of {sha}; will retry.", flush=True)
            return
        os.replace(html, index)
        os.replace(record, marker)
    print(f"Published {sha} from GitHub Actions run {run_id}.", flush=True)


if __name__ == "__main__":
    publish()
