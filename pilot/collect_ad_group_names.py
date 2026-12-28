"""Capture private SP/SB/SD settings by the full report identity."""
import argparse
from datetime import datetime
import os
from pathlib import Path

import httpx

from collect_workbench_today import save
from lingxing_openapi_probe import AD_GROUP_PATHS, OPENAPI_ENV_KEYS, OpenApi, PACIFIC, ProbeError, integer


def collect(api, sid):
    token = api.authenticate()
    names = {}
    for kind, endpoint in AD_GROUP_PATHS.items():
        for row in api.ad_settings_rows(token, endpoint, sid):
            name = row.get("name")
            if not isinstance(name, str) or not name.strip():
                continue
            name = name.strip()
            ids = [str(integer(row.get(field), field, minimum=1))
                   for field in ("profile_id", "campaign_id", "ad_group_id")]
            key = "/".join((kind, *ids))
            if names.setdefault(key, name) != name:
                raise ProbeError("领星返回同一广告组的不同名称")
    if not names:
        raise ProbeError("领星未返回任何广告组名称，保留上次快照")
    return {"sid": sid, "observed_at": datetime.now(PACIFIC).isoformat(), "names": names}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if os.name=="nt":
        parser.error("ad_collection_server_only")
    app, secret, sid = (os.environ[k] for k in OPENAPI_ENV_KEYS)
    with httpx.Client(timeout=25, follow_redirects=False) as transport:
        result = collect(OpenApi(transport, app, secret), int(sid))
    save(args.output, result)
    print("广告组名称", len(result["names"]), "·", result["observed_at"])


if __name__ == "__main__":
    main()
