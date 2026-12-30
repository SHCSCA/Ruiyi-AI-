#!/bin/sh
# Stop future wakes before draining any active worker. Does not alter the old lane.
set -eu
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
