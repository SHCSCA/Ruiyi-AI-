"""Exact M1 methods and query keys, independent of legacy permission registration."""
import re

B="/api/v2/alerts/"
A="/api/v2/admin/alerts/"
N=A+"notifications/"
PAGING={"q","page","page_size"}
PATHS={
    ("GET",N+"channel"):set(),("PUT",N+"channel"):set(),
    ("GET",N+"routes"):set(),("PUT",N+"routes"):set(),
    ("POST",N+"test"):set(),
    ("GET",N+"ledger"):{"from","to","kind","status","cursor","limit"},
    ("GET",B+"summary"):set(),("GET",B+"parents"):PAGING|{"category"},
    ("GET",B+"incidents"):PAGING|{"parent_asin","queue","category","severity","group_key","watched"},
    ("POST",B+"markers"):set(),("POST",B+"actions"):set(),("POST",B+"undo"):set(),
    ("PUT",B+"me/preferences"):set(),
    ("GET",A+"rules"):set(),("PUT",A+"rules"):set(),("POST",A+"backtest"):set(),
    ("GET",A+"templates"):PAGING|{"status"},
    ("GET",A+"role-capabilities"):set(),("PUT",A+"role-capabilities"):set(),
}


def route(method,path,query):
    if len(query)!=len(query.multi_items()):
        return False
    allowed=PATHS.get((method,path))
    if allowed is not None:
        return set(query)<=allowed
    if query:
        return False
    if method=="GET" and re.fullmatch(N+r"ledger/[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}",path):
        return True
    return bool((method=="GET" and re.fullmatch(B+r"incidents/[0-9a-f]{32}",path))
                or (method=="POST" and re.fullmatch(A+r"templates/[a-zA-Z0-9_-]{1,96}/preview",path))
                or (method in ("GET","PUT") and re.fullmatch(A+r"templates/[a-zA-Z0-9_-]{1,96}",path)))


def accepts(path,query):
    return any(route(m,path,query) for m in ("GET","PUT","POST"))
