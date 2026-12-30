"""Single source for alert release tag, lane, port and predecessor pairing on client and host."""
import re

M2_BASE = "dcc7d59cbba6061e53c2257d0b3ec009a5b32650"
M2_BRANCH = "feature/v2.0-m2-dingtalk"
M2_INITIAL = "v2.0.0-m2"
SENDER = "ruiyi-alert-sender.service"
M2_FILES = {"m2_notify.sql", "m2_grants.sql", "w4_rank_diag.sql", "w4_rank_diag.py",
            "m2_spend_evidence.py", "m2_dingtalk.py", "m2_sender.py", "m2_shutdown.py",
            "deploy/alerts/"+SENDER}


def is_m2(tag):
    return bool(re.fullmatch(r"v2\.0\.(?:0|[1-9][0-9]{0,4})-m2", tag or ""))


def m2_binding(tag):
    if not is_m2(tag):
        raise RuntimeError("invalid M2 tag")
    n = int(tag.split(".")[2].split("-")[0])
    if 18779+n > 65535:
        raise RuntimeError("invalid M2 lane")
    return dict(version=tag, prior=f"v2.0.{n-1}-m2" if n else "v2.0.2-m1",
                branch="hotfix/"+tag if n else M2_BRANCH, lane=f"ruiyi-w{19+n}", port=18779+n,
                prior_lane=f"ruiyi-w{18+n}", prior_port=18778+n)


def number(tag):
    match = re.fullmatch(r"v2\.0\.(0|[1-9][0-9]{0,4})-m1", tag or "")
    return int(match[1]) if match else None


def is_m1(tag):
    return number(tag) is not None


def is_maintenance(tag):
    return (number(tag) or 0) > 0


def binding(tag):
    if is_m2(tag):
        return m2_binding(tag)
    n = number(tag)
    if not n or n + 18776 > 65535:
        raise RuntimeError("invalid M1 maintenance number")
    return dict(version=tag, prior=f"v2.0.{n-1}-m1", branch="hotfix/"+tag,
                lane=f"ruiyi-w{16+n}", port=18776+n,
                prior_lane=f"ruiyi-w{15+n}", prior_port=18775+n)


def validate(cfg):
    tag = cfg["version"]
    # A malformed maintenance identifier must not select the ordinary (non-M1) workflow.
    if re.fullmatch(r"v0*2\.0+\.[0-9]+-m1", tag) and not is_m1(tag):
        raise RuntimeError("invalid M1 version format")
    if re.fullmatch(r"v0*2\.0+\.[0-9]+-m2", tag) and not is_m2(tag):
        raise RuntimeError("invalid M2 version format")
    if is_m2(tag):
        if tag == M2_INITIAL and cfg.get("base") != M2_BASE:
            raise RuntimeError("invalid W18 tag")
        if cfg.get("delivery") != "OFF" or cfg.get("prior_commit") != cfg.get("base"):
            raise RuntimeError("invalid M2 release identity or mode")
    if is_maintenance(tag) or is_m2(tag):
        expected = binding(tag)
        if any(cfg.get(k) != v for k, v in expected.items()):
            raise RuntimeError("M1 maintenance pairing mismatch")
        if (len(cfg["intervals"]) != 2 or any(cfg.get(k) for k in ("november","december","review_day"))
                or not all(re.fullmatch("[a-f0-9]{64}", cfg.get(k) or "") for k in
                           ("certificate_sha256","inventory_sha256"))):
            raise RuntimeError("invalid M1 maintenance scope")
        prior_commit(cfg)
    if number(tag) == 0 and cfg["prior"] != "v1.2.4-hotfix.3":
        raise RuntimeError("invalid initial M1 predecessor")


def prior_commit(cfg):
    """The prior deployment's Git ID may differ from the merge parent by reviewed tooling."""
    if is_m2(cfg["version"]) or (number(cfg["version"]) or 0) >= 2:
        commit = cfg.get("prior_commit") or ""
        if not re.fullmatch("[a-f0-9]{40}", commit):
            raise RuntimeError("missing deployed M1 commit")
        return commit
    return cfg["base"]
