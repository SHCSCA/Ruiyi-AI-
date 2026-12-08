#!/usr/bin/env bash
# Run on the collection host through the approved relay. The destination is on the test host.
set -euo pipefail
umask 027
repo=$(cd "$(dirname "$0")/.." && pwd -P)
python=${RUIYI_PYTHON:-python3}
mode=${1:?observe or annual}
receipts=${2:?verified annual receipt directory}
destination=${3:?private publication directory}
mkdir -p "$destination"
exec 9>"$destination/.workbench-publish.lock"
flock -n 9 || { echo "另一个任务正在发布" >&2; exit 1; }
case "$mode" in
  observe)
    "$python" "$repo/pilot/collect_workbench_today.py" "$receipts/scope.json" "$destination/today-observation.json"
    ;;
  annual)
    "$python" "$repo/pilot/publish_annual_workbench.py" "$receipts" "$destination/operations.sqlite"
    ;;
  *) echo "使用 observe 或 annual" >&2; exit 2 ;;
esac
