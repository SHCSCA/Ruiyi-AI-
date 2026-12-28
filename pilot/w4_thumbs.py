"""Read only the selected user's locally re-encoded thumbnails. No HTTP client."""
import os
from pathlib import Path
import re

from fastapi import APIRouter,Request,HTTPException
from fastapi.responses import Response
from w5_directory import members
from w4_access import scope,deny
from w4_filters import check,invalid

router=APIRouter()


def root():
    if os.name=="nt":
        return Path(os.environ["LOCALAPPDATA"])/"RuiyiPilot"/"w4-thumbs"
    return Path("/data/ruiyi-thumbs")


def cached(asin,size):
    folder=root()
    if folder.resolve()!=folder or not re.fullmatch("[A-Z0-9]{10}",asin):
        return None
    try:
        ref=folder/(asin+".ref")
        if ref.is_symlink() or ref.stat().st_size!=64:
            return None
        key=ref.read_text("ascii")
        if not re.fullmatch("[0-9a-f]{64}",key):
            return None
        file=folder/f"{key}-{size}.jpg"
        if file.is_symlink() or not file.is_file() or file.stat().st_size>200_000:
            return None
        data=file.read_bytes()
        if data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9"):
            return data,key
    except (OSError,UnicodeError):
        pass
    return None


@router.get("/api/v2/assets/asin-thumb/{asin}")
def thumbnail(request:Request,asin:str,size:int=44):
    check(request,{"size"})
    access=scope(request,"matrix:read")
    if size not in (44,160):
        invalid()
    if asin in access.parents:
        candidates=sorted(members(access,asin))
    elif access.permits_product(child=asin):
        candidates=[asin]
    else:
        deny("matrix:read")
    for child in candidates:
        entry=cached(child,size)
        if entry:
            data,key=entry
            return Response(data,media_type="image/jpeg",headers={
                "ETag":f'"{key}-{size}"',"Cache-Control":"private, max-age=2592000, immutable",
                "Vary":"Cookie","X-Content-Type-Options":"nosniff","Cross-Origin-Resource-Policy":"same-origin"})
    raise HTTPException(404,"暂无已核验商品首图。")
