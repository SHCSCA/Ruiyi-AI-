"""Single-store PG release management. Use --evidence outside the worktree; never pass passwords on argv."""
import argparse
from datetime import date
import json
from pathlib import Path
import re
import sys
import traceback

from control import Control, TASKS
from m1_version import is_maintenance, is_m2, number, validate
from promote import ROOT, Promotion, digest, git, need


COMMANDS = ("promote","push","ci","tag","package","public","close",*(TASKS-{"reference","hold"}))


def configuration(args):
    folder = args.evidence.resolve(strict=True)
    need(folder.is_dir() and not folder.is_relative_to(ROOT) and not args.evidence.is_symlink(),
         "external evidence directory required")
    path = folder/"release-config.json"
    if path.exists():
        need(not path.is_symlink() and path.resolve()==path, "release configuration path")
        cfg = json.loads(path.read_bytes())
        for key in ("version","base","prior","port","prior_port","lane","prior_lane","branch","message"):
            need(getattr(args,key) in (None,cfg[key]), "release arguments changed")
        need(not args.december or cfg["december"], "different reconciliation scope")
        need(not args.november or cfg.get("november"),"different reconciliation scope")
        need(args.review_day in (None,cfg.get("review_day")),"different regular review day")
        if args.interval:
            need(args.interval==cfg["intervals"],"receipt intervals changed")
    else:
        need(args.action=="promote","run promote with the accepted release parameters first")
        cfg = {k:getattr(args,k) for k in ("version","base","prior","port","prior_port","lane","prior_lane")}
        cfg["branch"] = args.branch or git("branch","--show-current")
        cfg["message"] = args.message or "release "+str(cfg["version"])
        need(not (args.november and args.december),"one correction interval per operation")
        cfg["review_day"]=args.review_day
        if args.review_day:
            need(not args.november and not args.december and date.fromisoformat(args.review_day).isoformat()==args.review_day,
                 "one bounded review per operation")
        cfg["november"]=args.november
        cfg["december"] = args.december
        cfg["intervals"] = args.interval or []
        if args.december:
            cfg["intervals"].extend([["Dec01-12","2026-12-01","2026-12-12"],["Dec01-28","2026-12-01","2026-12-28"]])
        if args.november:
            cfg["intervals"].extend([["Nov","2026-11-01","2026-11-30"],["Dec01-28","2026-12-01","2026-12-28"]])
    if is_maintenance(cfg["version"]) or is_m2(cfg["version"]):
        if is_m2(cfg["version"]):
            import m2_certificate as cert
        else:
            import m11_certificate as cert
        pin=args.certificate_sha256
        if path.exists():
            need(pin in (None,cfg["certificate_sha256"]),"different M1 acceptance index")
        else:
            need(pin and re.fullmatch("[a-f0-9]{64}",pin) and pin==digest(folder/cert.INDEX),
                 "M1 maintenance requires the verified acceptance index SHA-256")
            cfg["certificate_sha256"]=pin
            cfg["inventory_sha256"]=cert.collector(folder)
            if is_m2(cfg["version"]):
                cfg["delivery"]="OFF"
            if is_m2(cfg["version"]) or number(cfg["version"])>=2:
                cfg["prior_commit"]=cert.PRIOR_COMMIT
    else:
        need(args.certificate_sha256 is None,"unexpected hotfix acceptance pin")
    check(cfg)
    promotion = Promotion(folder,cfg)
    promotion.save("release-config.json",cfg)
    return promotion


def check(cfg):
    for key in ("version","prior"):
        need(re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-hotfix\.[0-9]+|-m[1-9][0-9]*)?",cfg[key] or ""), "invalid version")
    for key in ("lane","prior_lane"):
        need(re.fullmatch(r"ruiyi-w[1-9][0-9]*",cfg[key] or ""), "invalid service prefix")
    for key in ("port","prior_port"):
        need(isinstance(cfg[key],int) and 1024<cfg[key]<65536 and cfg[key]!=18768, "invalid port")
    need(cfg["port"]!=cfg["prior_port"] and cfg["lane"]!=cfg["prior_lane"] and cfg["version"]!=cfg["prior"],
         "candidate must use a separate lane")
    need(re.fullmatch("[a-f0-9]{40}",cfg["base"] or "") and
         re.fullmatch(r"(?:feature|hotfix|fix|release)/[a-zA-Z0-9._/-]+",cfg["branch"]), "invalid release refs")
    validate(cfg)
    if is_m2(cfg["version"]):
        from m2_certificate import configuration as verify_config
        verify_config(cfg)
    elif is_maintenance(cfg["version"]):
        from m11_certificate import configuration as verify_config
        verify_config(cfg)
    if cfg["version"]=="v2.0.0-m1":
        need(len(cfg["intervals"])==2 and not any(cfg.get(k) for k in ("november","december","review_day")),
             "M1 needs exactly four ranges without external calls")
    labels = {"7d","30d"}
    for label, first, last in cfg["intervals"]:
        need(re.fullmatch("[a-zA-Z0-9_-]+",label) and label not in labels and
             0<=(date.fromisoformat(last)-date.fromisoformat(first)).days<365, "invalid extra interval")
        labels.add(label)


def account_map(accounts):
    if accounts is None:
        need(not sys.stdin.isatty(),"account provider required on stdin")
        accounts = json.load(sys.stdin)
    need(all(isinstance(accounts.get(n),str) and accounts[n] for n in ("admin","shc","operator")),
         "incomplete credential provider")
    return accounts


def finish(control, accounts):
    """Pause only competing schedules; resume on transport or evidence failures, never after protection."""
    from public import PublicGate
    p = control.p
    need(not (control.out/"public-live/public-once.json").exists(), "public pass already started")
    if p.cfg["december"]:
        need(not (control.out/"alignment.json").exists(), "alignment already completed")
    if p.cfg.get("november"):
        need((control.out/"alignment.json").is_file(),"complete the authorized correction before final audit")
    gate = PublicGate(control)
    control.host("pause")
    try:
        if p.cfg["december"]:
            result = control.host("catchup")
            projection = control.host("project")
            need(result["release_id"]==projection["source"],"alignment not published")
        data = gate.run(accounts)
        need(data["passed"],"public acceptance incomplete")
    finally:
        if not gate.failed_safe:
            control.host("arm")
    state = control.host("state")
    current, previous = control.cfg["lane"], control.cfg["prior_lane"]
    tasks = [current+"-today",current+"-project","ruiyi-focus-product","ruiyi-focus-recheck",
             "ruiyi-w8-parent","ruiyi-w9-ads","ruiyi-openapi-ads","ruiyi-focus-group-hours"]
    need(state["tag"]==p.tag and state["https"] and state["gate"]=="writable" and state["socket"]
         and all(state["timers"][t]=="active" for t in tasks)
         and all(state["timers"][previous+s]=="inactive" for s in ("-today","-project"))
         and state["hourly"]==state["review"]=="/opt/ruiyi/releases/"+p.tag
         and all(state["collectors"][s]==state["hourly"] for s in tasks[2:]),
         "unexpected final route")
    if p.m1:
        need(data["audit"]["csv_count"]==12 and data["audit"]["ranges"]==4 and
             data["audit"]["unequal_cells"]==0,"M1 four outlets")
    if p.m11:
        alerts=state.get("alerts",{})
        need(alerts.get("mode")=="OFF" and all(alerts.get("units",{}).get(name)=="active" for name in
             ("ruiyi-alert-project.timer","ruiyi-alert-eval.timer")),"M1 alert timers or delivery mode")
        need(alerts.get("first_attempted") and alerts.get("first_finished") and
             state.get("m11",{}).get("rank_directory")==state["hourly"] and
             state["timers"]["ruiyi-w4-xiyou"]=="active","M1 first pass or rank binding")
    if p.m2:
        m=state.get("m2",{})
        need(m.get("mode")=="OFF" and m.get("service")=="inactive" and m.get("scheduler")=="disabled"
             and m.get("outstanding")==0 and m.get("epoch",0)>0 and m.get("diagnostic_rls")
             and m.get("forced_rls")==19 and m.get("functions")==3 and m.get("acl"),"M2 isolation")
    p.save("final-state.json",state)
    return data["audit"]


def main(argv=None, accounts=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=sorted(COMMANDS))
    parser.add_argument("--evidence",required=True,type=Path)
    for key in ("version","base","prior","lane","prior-lane","message","branch"):
        parser.add_argument("--"+key)
    parser.add_argument("--port",type=int)
    parser.add_argument("--prior-port",type=int)
    parser.add_argument("--certificate-sha256",type=str.lower,
                        help="SHA-256 emitted by the single M1 maintenance isolated run")
    parser.add_argument("--interval",action="append",nargs=3,metavar=("LABEL","START","END"))
    parser.add_argument("--review-day",help="authorize one regular review pinned to this last closed Pacific date")
    parser.add_argument("--november",action="store_true",help="authorized November 2026 correction")
    parser.add_argument("--december",action="store_true",help="enable the authorized 2026-12 catch-up and comparisons")
    args = parser.parse_args(argv)
    action = args.action
    control = None
    try:
        p = configuration(args)
        control = Control(p)
        if p.m1 and action in ("switch","close","public"):
            receipt=p.confirmed()
            need(all(p.read("release-info.json").get(k)==v for k,v in receipt.items()),"M1 release identity")
        if action=="tag":
            result = p.tag_release()
        elif action in ("promote","push","ci","package"):
            result = getattr(p,action)()
        elif action=="rolling":
            need(p.cfg.get("review_day"),"missing closed day approval")
            result=control.host("rolling")
        elif action=="public":
            from public import PublicGate
            data = PublicGate(control).run(account_map(accounts))
            need(data["passed"],"public acceptance incomplete")
            result = data["audit"]
        elif action=="close":
            result = finish(control,account_map(accounts))
        else:
            result = control.host(action)
        control.log(dict(event="complete",action=action,result=result))
        return 0
    except Exception as exc:
        failure = dict(event="blocked",action=action,kind=type(exc).__name__,
            frames=[(Path(t.filename).name,t.lineno) for t in traceback.extract_tb(exc.__traceback__)[-8:]])
        if type(exc) is RuntimeError and re.fullmatch(r"[a-zA-Z0-9 ._-]{1,95}",str(exc)):
            failure["reason"] = str(exc)
        if control:
            control.log(failure)
        else:
            print(json.dumps(failure))
        return 1


if __name__=="__main__":
    sys.exit(main())
