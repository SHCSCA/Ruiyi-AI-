"""Revalidate approved collector spools. Preserve empty, partial, and restricted responses."""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

from lx_collect import CaptureError, Job, iter_pages
from lx_contract import VERSION, strict_loads
from v6_metrics import InvalidEvidence, PT, instant
from v6_store import Page, canonical, connect, ingest, manifest_groups, register_dictionary, safe_file


def restore_job(meta, sid):
    """Rebuild the constrained collector input, never accept arbitrary URL/parameters."""
    scope = meta["scope"]
    if scope["sid"] != sid:
        raise InvalidEvidence("wrong_store")
    q, i = scope["filters"], scope["endpoint_id"]
    if "campaign_id" in q and (i != 53 or type(q["campaign_id"]) is not int):
        raise InvalidEvidence("invalid_campaign_scope")
    day = scope.get("report_date") or instant(meta["observed"]).astimezone(PT).date().isoformat()
    job = Job(i, sid, day, profile_id=scope["profile_id"],
              sponsored_type=q.get("sponsored_type", ""), operate_type=q.get("operate_type", ""),
              target_type=q.get("target_type", ""), campaign_ids=tuple(q.get("campaign_ids", [])),
              items=tuple(q.get("sku", q.get("asin", []))), group_type=q.get("group_type", ""),
              country=q.get("country", ""), advertiser_id=q.get("dsp_advertiser_id"),
              campaign_id=q.get("campaign_id"))
    if job.scope != scope or job.key != meta["scope_key"]:
        raise InvalidEvidence("job_identity_mismatch")
    return job


def ad_pages(folder, sid):
    if (folder / "invalid.json").exists():
        raise InvalidEvidence("collector_rejected")
    if not (folder / "0000001.receipt.json").exists() and (folder / "manifest.json").exists():
        failure = strict_loads(safe_file(folder,"manifest.json").read_bytes()).get("failure")
        if isinstance(failure,str) and failure.startswith("provider_") and failure[9:].isdigit():
            raise InvalidEvidence(failure)
        raise InvalidEvidence("no_committed_pages")
    index = safe_file(folder,"0000001.receipt.json")
    job = restore_job(strict_loads(index.read_bytes()), sid)
    if folder.name != job.key:
        raise InvalidEvidence("job_directory_mismatch")
    pages = [Page.parse(meta,body) for meta,body in iter_pages(folder.parent,job)]
    if not pages:
        raise InvalidEvidence("missing_pages")
    manifest = strict_loads(safe_file(folder,"manifest.json").read_bytes())
    last = pages[-1].meta
    if (manifest["scope"] != job.scope or manifest["pages"] != len(pages)
            or manifest["records"] != last["records_through_page"]
            or manifest["total"] != last["total"] or manifest["status"] != last["capture_state"]):
        raise InvalidEvidence("manifest_mismatch")
    if last["capture_state"] in ("complete","empty"):
        final = strict_loads(safe_file(folder,"receipt.json").read_bytes())
        if final != [page.meta for page in pages]:
            raise InvalidEvidence("manifest_not_reproducible")
    return pages


def import_spool(db, root, domain, store, sid, *, version=VERSION):
    if not root.is_dir() or root.is_symlink():
        raise InvalidEvidence("missing_capture_root")
    if domain == "ads":
        register_dictionary(db,version)
    for folder in sorted(root.iterdir()):
        if not folder.is_dir() or folder.is_symlink():
            continue
        label = {"job": folder.name if len(folder.name)==64 and folder.name.isalnum() else "unknown"}
        try:
            if domain=="ads":
                pages = ad_pages(folder,sid)
            elif domain=="product":
                pages, = manifest_groups(safe_file(folder,"receipt.json"))
            else:
                raise InvalidEvidence("unknown_domain")
            info = ingest(db,store,sid,pages,version=version)
        except (CaptureError,InvalidEvidence) as exc:
            info = {"state":"rejected","reason":str(exc)}
        except (KeyError,TypeError,ValueError,OSError) as exc:
            info = {"state":"rejected","reason":type(exc).__name__}
        yield {**label,**info}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("domain",choices=("ads","product"))
    parser.add_argument("--root",required=True,type=Path)
    parser.add_argument("--store",required=True)
    parser.add_argument("--sid",required=True,type=int)
    parser.add_argument("--version",default=VERSION)
    args=parser.parse_args()
    states=Counter()
    with connect() as db:
        for result in import_spool(db,args.root,args.domain,args.store,args.sid,version=args.version):
            print(canonical(result),flush=True)
            states[result["state"]]+=1
    return 0 if states and set(states)<={"captured","checked","empty"} else 2


if __name__=="__main__":
    raise SystemExit(main())
