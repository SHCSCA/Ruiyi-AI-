"""Immutable gzip members. A committed PG pointer distinguishes published from interrupted writes."""
from datetime import datetime
import gzip
import json
import os
from pathlib import Path
import re
from uuid import uuid4

from v6_metrics import PT
from v6_release import require
from v6_store import canonical,digest

ROOT=Path("/data/ruiyi-cold-archive/intraday")
HASH=re.compile("[a-f0-9]{64}")
MAX=16*1024**2


def _private(path):
    info=path.lstat()
    require(path.is_dir() and path.resolve(strict=True)==path and
            (os.name!="posix" or info.st_uid==os.geteuid() and not info.st_mode & 0o077),
            "unsafe_intraday_directory")


def _sync(directory):
    if os.name=="posix":
        fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _write(path,data):
    _private(path.parent)
    if not path.exists():
        # The daily publication lock excludes a second producer. Never publish a partial file.
        tmp=path.with_name("."+uuid4().hex+".partial")
        with tmp.open("xb") as f:
            if os.name=="posix":
                os.fchmod(f.fileno(),0o600)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        require(not path.is_symlink() and not path.exists(),"archive_conflict")
        tmp.rename(path)
        _sync(path.parent)
    require(path.resolve(strict=True)==path and path.is_file() and path.stat().st_size==len(data)
            and path.read_bytes()==data,"archive_readback_difference")


def store(root,scope,day,at,version,base,prior,raw):
    """Flush the exact response before PG visibility. Address the independent member by its bytes."""
    _private(root)
    require(at.tzinfo and at.astimezone(PT).date()==day and 0<len(raw)<MAX and
            (prior is None or HASH.fullmatch(prior)) and base<version,"invalid_intraday_member")
    folder=root/str(day)
    if not folder.exists():
        folder.mkdir(mode=0o700)
        _sync(root)
    header=dict(format=1,scope=digest(canonical(scope)),day=str(day),at=at.isoformat(),
                version=version,base=base,previous=prior,sha256=digest(raw),bytes=len(raw))
    data=gzip.compress(canonical(header).encode()+b"\n"+raw,compresslevel=6,mtime=0)
    key=digest(data)
    _write(folder/(key+".json.gz"),data)
    return key


def restore(root,scope,day,key):
    """Restore byte for byte without an upstream call or a PG write."""
    _private(root)
    require(isinstance(key,str) and HASH.fullmatch(key),"invalid_archive_key")
    folder=root/str(day)
    _private(folder)
    path=folder/(key+".json.gz")
    require(path.resolve(strict=True)==path and path.is_file() and path.stat().st_size<=2*MAX,
            "invalid_archive_path")
    data=path.read_bytes()
    require(digest(data)==key,"invalid_archive_digest")
    header,raw=gzip.decompress(data).split(b"\n",1)
    meta=json.loads(header)
    at=datetime.fromisoformat(meta["at"])
    require(meta["format"]==1 and meta["day"]==str(day) and at.tzinfo and at.astimezone(PT).date()==day
            and meta["scope"]==digest(canonical(scope)) and meta["bytes"]==len(raw)<MAX
            and meta["sha256"]==digest(raw) and meta["base"]<meta["version"],"invalid_archive_member")
    return meta,raw


def index(root,scope,day,batch,key,count):
    """Seal only the committed chain, even after a failed transaction left an unreferenced member."""
    _private(root)
    require(HASH.fullmatch(batch) and 0<=count<=1000,"invalid_archive_close")
    entries=[]
    for _ in range(count):
        meta,_=restore(root,scope,day,key)
        require(not entries or (meta["version"]<entries[-1]["version"] and
                datetime.fromisoformat(meta["at"])<datetime.fromisoformat(entries[-1]["at"])),
                "archive_order_difference")
        entries.append(dict(**meta,member_sha256=key,file=f"{day}/{key}.json.gz"))
        key=meta["previous"]
    require(key is None,"incomplete_archive_chain")
    data=canonical(dict(format=1,store=scope[0],day=str(day),close_minute="23:59",
                        timezone="America/Los_Angeles",final_batch=batch,entries=entries[::-1])).encode()
    _write(root/f"{day}.index.json",data)
    return digest(data),len(data)


def pending(db,scope,root=ROOT):
    """Rerun at each hourly wake. A crash after the close cannot lose the durable archive queue."""
    rows=db.execute("""SELECT c.report_date,c.final_batch,c.last_member,c.member_count
            FROM v6.focus_day_close c LEFT JOIN v6.focus_cold_index i USING(store_id,report_date)
            WHERE c.store_id=%s AND i.report_date IS NULL ORDER BY c.report_date""",(scope[0],)).fetchall()
    for day,batch,key,n in rows:
        sha,size=index(root,scope,day,batch,key,n)
        with db.transaction():
            db.execute("""INSERT INTO v6.focus_cold_index(store_id,report_date,sha256,byte_count)
                          VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING""",(scope[0],day,sha,size))
            require(db.execute("""SELECT sha256,byte_count FROM v6.focus_cold_index
                    WHERE store_id=%s AND report_date=%s""",(scope[0],day)).fetchone()==(sha,size),
                    "archive_index_difference")
    return len(rows)
