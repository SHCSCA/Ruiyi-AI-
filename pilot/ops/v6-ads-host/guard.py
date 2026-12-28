"""Local preflight and explicit recovery of an already installed, failed unit."""
import os
from pathlib import Path
import re
import stat
import subprocess
import sys


HERE = Path(__file__).resolve().parent
DATA = Path("/data")
APP = DATA / "ruiyi-ads-host-v1/pilot"
CONF = Path("/etc/ruiyi-pilot")
UNITS = Path("/etc/systemd/system")
SERVICES = {job: f"ruiyi-ads-{job}.service" for job in ("reports", "timing")}


def require(ok):
    if not ok:
        raise RuntimeError("precondition failed")


def owned(path, *, folder=False):
    info = path.lstat()
    require(info.st_uid == 0 and not info.st_mode & 0o022)
    require(stat.S_ISDIR(info.st_mode) if folder else stat.S_ISREG(info.st_mode))
    return info


def run(*args, read=False):
    result = subprocess.run(args, check=True, timeout=30, cwd="/", stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE if read else subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        text=True, env={"PATH":"/usr/bin:/bin", "LANG":"C", "SYSTEMD_PAGER":"cat"})
    return result.stdout


def preflight():
    import grp
    import pwd
    user = pwd.getpwnam("ruiyi-pilot")
    group = grp.getgrnam("ruiyi-pilot")
    require(user.pw_uid != 0 and group.gr_gid != 0 and
            user.pw_shell in ("/sbin/nologin", "/usr/sbin/nologin", "/bin/false", "/usr/bin/false"))
    # Root checks the mount identity. The service user needs no PGDATA access.
    pg = DATA / "PgSQL/data"
    require(DATA.is_mount() and pg.is_dir() and pg.stat().st_dev == DATA.stat().st_dev)
    owned(APP.parent, folder=True)
    app = owned(APP, folder=True)
    require(app.st_gid == group.gr_gid and stat.S_IMODE(app.st_mode) == 0o750)
    owned(APP / "v6_ad_host.py")
    owned(CONF, folder=True)
    env = CONF / "ads-host.env"
    require(owned(env).st_size <= 512 and
            re.fullmatch(rb"RUIYI_DB_HOST=[A-Za-z0-9./:_-]+\n?", env.read_bytes()))
    credentials = CONF / "ads-credentials"
    require(stat.S_IMODE(owned(credentials, folder=True).st_mode) == 0o700)
    for name in ("pg_password", "lingxing_mcp_key"):
        info = owned(credentials / name)
        require(stat.S_IMODE(info.st_mode) in (0o400, 0o600) and info.st_nlink == 1)
    run("/usr/bin/systemd-analyze", "verify", "--man=no", *(str(HERE / n) for n in SERVICES.values()))


def state(name):
    path = UNITS / name
    owned(path)
    require(path.read_bytes() == (HERE / name).read_bytes())
    output = run("/usr/bin/systemctl", "show", name, "--all", "--property=LoadState,UnitFileState,"
                 "ActiveState,DropInPaths,FragmentPath,NeedDaemonReload", read=True)
    props = dict(line.split("=", 1) for line in output.splitlines())
    require(props["LoadState"] == "loaded" and props["FragmentPath"] == str(path)
            and props["DropInPaths"] == "" and props["NeedDaemonReload"] == "no")
    return props["UnitFileState"], props["ActiveState"]


def main(args):
    require(os.geteuid() == 0 and (args in (["check"], ["status"]) or
            len(args) == 2 and args[0] == "recover" and args[1] in SERVICES))
    preflight()
    if args == ["check"]:
        print("preflight ok")
    elif args == ["status"]:
        for name in SERVICES.values():
            print(name, *state(name))
    else:
        name = SERVICES[args[1]]
        require(state(name) == ("enabled", "failed"))
        run("/usr/bin/systemctl", "reset-failed", name)
        run("/usr/bin/systemctl", "start", name)
        require(state(name) == ("enabled", "active"))
        print(name, "active")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Exception:
        print("Ads host check failed. Inspect local prerequisites and unit state.", file=sys.stderr)
        sys.exit(1)
