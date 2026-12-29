"""Private subprocess for either one unittest discovery or one loopback-only ASGI listener."""
import asyncio
import json
import os
from pathlib import Path
import re
import socket
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parent
PILOT = ROOT / "pilot"


def local_only(event, args):
    if event == "socket.connect":
        peer, address = args
        if peer.family != socket.AF_UNIX or not Path(os.fsdecode(address)).resolve().is_relative_to(ROOT):
            raise PermissionError("external connection forbidden in isolation")
    elif event in {"socket.getaddrinfo", "socket.gethostbyname"}:
        if args[0] not in ("127.0.0.1", "localhost", "::1", None):
            raise PermissionError("external resolution forbidden in isolation")
    elif event == "socket.bind":
        peer, address = args
        if peer.family != socket.AF_UNIX and address[0] not in ("127.0.0.1", "::1"):
            raise PermissionError("non-loopback bind forbidden in isolation")


def leaf_ids(node):
    if isinstance(node, unittest.TestSuite):
        for child in node:
            yield from leaf_ids(child)
    else:
        yield node.id()


def details(records):
    # Trace locations only. Never echo exception payloads, source values or DSNs.
    return [dict(id=test.id(), frames=re.findall(r'File ".*/([^/"]+\.py)", line (\d+), in (\w+)', trace)[-8:],
                 kind=(re.findall(r"^([\w.]+)(?:: |$)", trace, re.MULTILINE) or ["unknown"])[-1])
            for test, trace in records]


def focused():
    started = time.monotonic()
    names = json.loads((ROOT / "cases.json").read_bytes())
    modules = {name.split(".")[0] for name in names}
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromNames(names)
    ids = list(leaf_ids(suite))
    seen = {name.split(".")[0] for name in ids}
    permitted = bool(modules) and seen == modules and not loader.errors and len(set(ids)) == len(ids)
    result = unittest.TestResult()
    if permitted:
        for sub in suite:
            group = next(leaf_ids(sub))
            previous = os.environ["RUIYI_V6_INTEGRATION_DSN"]
            if group.startswith("test_v6_focus_recheck_closure."):
                os.environ["RUIYI_V6_INTEGRATION_DSN"] = previous.replace("dbname=ruiyi", "dbname=test_review")
            try:
                sub.run(result)
            finally:
                os.environ["RUIYI_V6_INTEGRATION_DSN"] = previous
    passed = (permitted and result.wasSuccessful() and not result.skipped and not result.expectedFailures
              and not result.unexpectedSuccesses and result.testsRun == len(ids))
    payload = dict(passed=passed, count=result.testsRun, ids=ids, elapsed=round(time.monotonic() - started, 4),
                   modules=sorted(modules), allowlisted=permitted,
                   loader_errors=len(loader.errors), failures=details(result.failures), errors=details(result.errors),
                   skipped=[test.id() for test, _ in result.skipped],
                   expected_failures=details(result.expectedFailures),
                   unexpected_successes=[test.id() for test in result.unexpectedSuccesses])
    (ROOT / "cases-result.json").write_text(json.dumps(payload), "utf8")
    return 0 if passed else 1


async def serve():
    import uvicorn
    config = uvicorn.Config("w6_launch:app", host="127.0.0.1", port=0, access_log=False, proxy_headers=False,
                            log_level="warning", lifespan="on")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        marker = ROOT / "port.pending"
        marker.write_text(str(sock.getsockname()[1]), "ascii")
        marker.rename(ROOT / "port")
        await uvicorn.Server(config).serve(sockets=[sock])


if __name__ == "__main__":
    if (os.geteuid() == 0 or not re.fullmatch(r"/dev/shm/w6-dr-[\w-]+", str(ROOT)) or Path.cwd() != PILOT
            or os.getenv("W6_ISOLATED") != "1" or os.getenv("W10_ISOLATED") != "1"
            or os.getenv("RUIYI_W10_SOCKET") != str(ROOT / "refresh.sock") or any(k.startswith("PG") for k in os.environ)):
        raise RuntimeError("private PG fixture required")
    sys.addaudithook(local_only)
    if sys.argv[1:] == ["tests"]:
        sys.exit(focused())
    if sys.argv[1:] != ["serve"]:
        raise RuntimeError("unexpected worker mode")
    asyncio.run(serve())
