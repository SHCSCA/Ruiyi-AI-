#!/bin/sh
set -eu

case "${SSH_ORIGINAL_COMMAND:-}" in
    ruiyi-pilot-config|ruiyi-pilot-intake) ;;
    *) exit 2 ;;
esac

app="$(systemctl show ruiyi-pilot.service -p WorkingDirectory --value)"
test -f "$app/lingxing_local_sync.py"
cd "$app"
exec env -i PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 /opt/ruiyi-pilot/.venv/bin/python -c '
import os
import sys
from lingxing_local_sync import RESTRICTED_CONFIG, REMOTE_CONFIG, REMOTE_RECEIVE

command = REMOTE_CONFIG if sys.argv[1] == RESTRICTED_CONFIG else REMOTE_RECEIVE
os.execv("/bin/bash", ["/bin/bash", "-c", command])
' "$SSH_ORIGINAL_COMMAND"
