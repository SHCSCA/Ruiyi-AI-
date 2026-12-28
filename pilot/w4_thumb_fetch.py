"""Offline thumbnail fetcher. No URL comes from an HTTP request to the workbench."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import http.client
import io
import ipaddress
from pathlib import Path
import os
import re
import socket
import ssl
import tempfile
from urllib.parse import urlsplit,unquote

HOSTS={"m.media-amazon.com":"/images/","images-na.ssl-images-amazon.com":"/images/",
       "image.distributetop.com":"/lingxing-erp/"}
MAX_BYTES=3*1024*1024
SIZES=(44,160)


def checked_url(url):
    if not isinstance(url,str) or len(url)>2048 or not url.isascii() or any(
            ord(c)<=32 or ord(c)>=127 for c in url):
        raise ValueError("url")
    u=urlsplit(url)
    if (u.scheme!="https" or u.hostname not in HOSTS or u.netloc!=u.hostname
            or u.fragment or not u.path.startswith(HOSTS[u.hostname])):
        raise ValueError("origin")
    path=unquote(u.path,errors="strict")
    if ("%" in path or "\\" in path or "//" in path or any(p in (".","..") for p in path.split("/"))
            or re.search(r"[\x00-\x1f\x7f]",path)):
        raise ValueError("path")
    return u.hostname,u.path+("?"+u.query if u.query else "")


class PublicHTTPS(http.client.HTTPSConnection):
    def connect(self):
        addrs=socket.getaddrinfo(self.host,443,type=socket.SOCK_STREAM)
        if not addrs:
            raise OSError("dns")
        for _,_,_,_,addr in addrs:
            ip=ipaddress.ip_address(addr[0])
            if not ip.is_global or ip.is_multicast or getattr(ip,"ipv4_mapped",None):
                raise OSError("address")
        family,typ,proto,_,addr=min(addrs,key=lambda item:item[0]!=socket.AF_INET)
        raw=socket.socket(family,typ,proto)
        try:
            raw.settimeout(7)
            raw.connect(addr)
            self.sock=self._context.wrap_socket(raw,server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def get(url):
    host,target=checked_url(url)
    c=PublicHTTPS(host,timeout=7,context=ssl.create_default_context())
    try:
        c.request("GET",target,headers={"Accept":"image/jpeg,image/png,image/webp","Accept-Encoding":"identity"})
        with c.getresponse() as res:
            if (res.status!=200 or res.getheader("Content-Type","").split(";")[0].lower()
                    not in ("image/jpeg","image/webp","image/png") or
                    int(res.getheader("Content-Length","0"))>MAX_BYTES):
                raise ValueError("unexpected response")
            raw=res.read(MAX_BYTES+1)
            if not 0<len(raw)<=MAX_BYTES:
                raise ValueError("size")
            return raw
    finally:
        c.close()


def render(raw):
    from PIL import Image,ImageOps
    with Image.open(io.BytesIO(raw),formats=("JPEG","PNG","WEBP")) as image:
        if image.width*image.height>12_000_000 or getattr(image,"n_frames",1)!=1:
            raise ValueError("invalid dimensions")
        img=ImageOps.exif_transpose(image).convert("RGBA")
        result={}
        for size in SIZES:
            rgb=Image.new("RGB",img.size,"white")
            rgb.paste(img,mask=img.getchannel("A"))
            small=ImageOps.pad(rgb,(size,size),method=Image.Resampling.LANCZOS,color="white")
            buffer=io.BytesIO()
            small.save(buffer,format="JPEG",quality=88,optimize=True)
            result[size]=buffer.getvalue()
        return result


def atomic(root,name,data):
    with tempfile.NamedTemporaryFile(dir=root,delete=False) as dest:
        dest.write(data)
    os.replace(dest.name,root/name)


def prefetch(root,urls,approved):
    if not set(urls)<=set(approved) or any(not re.fullmatch("[A-Z0-9]{10}",a) for a in urls):
        raise ValueError("unapproved identity")
    root.mkdir(parents=True,exist_ok=True,mode=0o700)
    if root.resolve()!=root or root.is_symlink():
        raise ValueError("untrusted cache")
    groups={}
    for asin,url in urls.items():
        if url:
            groups.setdefault(url,[]).append(asin)
    def capture(url):
        try:
            raw=get(url)
            key=hashlib.sha256(raw).hexdigest()
            for size,data in render(raw).items():
                name=f"{key}-{size}.jpg"
                if not (root/name).exists():
                    atomic(root,name,data)
            for asin in groups[url]:
                atomic(root,asin+".ref",key.encode("ascii"))
            return len(groups[url]),None
        except Exception as error:
            return 0,type(error).__name__
    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(capture,groups))


def verified_urls(db,ctx):
    import v6_focus as focus
    from v6_release import require
    day=ctx["last"]
    rows=db.execute("""SELECT child_asin,parent_asin,raw_payload->>'small_image_url'
      FROM v6.focus_product_daily WHERE store_id=%s AND scope_id=%s AND sid=%s
      AND report_date=%s AND batch_id=%s AND captured_at<=%s AND child_asin=ANY(%s::text[])
      AND source_scope='asin' AND currency_code='USD'""",
      (ctx["store_id"],ctx["scope_id"],ctx["sid"],day,ctx["batches"][day],ctx["published"],
       sorted(focus.CHILDREN))).fetchall()
    require(len(rows)==len(focus.CHILDREN) and {r[0] for r in rows}==focus.CHILDREN
            and all(c in focus.members(p) for c,p,_ in rows),"invalid_product_image_roster")
    return {c:url for c,_,url in rows}


if __name__=="__main__":
    import v6_focus as focus
    from v6_ad_host import host_connection
    from w4_access import bind
    focus.require_private_roster()
    focus.enable(independent=True)
    with host_connection("history") as db,db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        urls=verified_urls(db,bind(db))
    result=prefetch(Path("/data/ruiyi-thumbs"),urls,focus.CHILDREN)
    print(sum(row[0] for row in result),"thumbnails ready")
