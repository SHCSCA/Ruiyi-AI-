"""Start the existing Windows collection task without creating a console."""
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys


def run(config):
    logs = config.parent / "logs"
    logs.mkdir(exist_ok=True)
    try:
        settings = json.loads(config.read_text(encoding="utf-8-sig"))
        command = [settings["Python"], settings["Entry"], "daily", "--restricted",
                   "--target", settings["Target"], "--port", str(settings["Port"]),
                   "--identity-file", settings["IdentityFile"], "--known-hosts", settings["KnownHosts"],
                   "--egress-ip", settings["EgressIp"], "--spool", settings["Spool"]]
        env = {**os.environ, "PYTHONIOENCODING":"utf-8", "PYTHONDONTWRITEBYTECODE":"1"}
        result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                encoding="utf-8", errors="replace", env=env,
                                creationflags=subprocess.CREATE_NO_WINDOW, check=False)
        code, output = result.returncode, result.stdout
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        code, output = 2, f"采集任务无法启动（{type(error).__name__}）"
    ended = datetime.now().astimezone()
    with (logs / f"{ended.date()}.log").open("a",encoding="utf-8") as stream:
        stream.write(f"{ended.isoformat()} exit={code}\n")
        if output:
            stream.write(output.rstrip("\r\n") + "\n")
    return code


if __name__ == "__main__":
    sys.exit(run(Path(sys.argv[1])))
