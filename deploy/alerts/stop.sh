#!/bin/sh
# Stop future wakes before draining any active worker. Does not alter the old lane.
set -eu
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
# Close the host gate before any other worker. The database command never needs
# the sender's systemd credentials and must not run with root's environment.
sender=ruiyi-alert-sender.service
root=$(dirname "$(dirname "$(dirname "$(readlink -f "$0")")")")
case "$root" in /opt/ruiyi/releases/v2.0.*-m2) ;; *) exit 1 ;; esac
test "$(systemctl show "$sender" -p LoadState --value)" = loaded
test "$(systemctl show "$sender" -p FragmentPath --value)" = "/etc/systemd/system/$sender"
test "$(systemctl show "$sender" -p WorkingDirectory --value)" = "$root"
systemctl disable --now "$sender"
if systemctl is-active --quiet "$sender"; then exit 1; fi
cd "$root"
/usr/sbin/runuser -u ruiyi-alert-sender -g ruiyi-alert-sender -G ruiyi-pilot -- \
  /usr/bin/env -i PATH="$PATH" LANG=C.UTF-8 RUIYI_ALERT_MAX_MODE=OFF \
  /opt/ruiyi-pilot/.venv/bin/python -B m2_sender.py --stop
for suffix in timer service
do
  for task in project eval
  do
    name="ruiyi-alert-$task.$suffix"
    if systemctl cat "$name" >/dev/null 2>&1; then
      systemctl stop "$name"
      if systemctl is-active --quiet "$name"; then exit 1; fi
    fi
  done
done
