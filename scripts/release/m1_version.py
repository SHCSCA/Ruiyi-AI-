"""Single source for maintenance tag, lane, port and predecessor pairing on client and host."""
import re


def number(tag):
    match = re.fullmatch(r"v2\.0\.(0|[1-9][0-9]{0,4})-m1", tag or "")
    return int(match[1]) if match else None


def is_m1(tag):
    return number(tag) is not None


def is_maintenance(tag):
    return (number(tag) or 0) > 0


def binding(tag):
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
    if is_maintenance(tag):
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
    if (number(cfg["version"]) or 0) >= 2:
        commit = cfg.get("prior_commit") or ""
        if not re.fullmatch("[a-f0-9]{40}", commit):
            raise RuntimeError("missing deployed M1 commit")
        return commit
    return cfg["base"]
