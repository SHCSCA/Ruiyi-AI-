"""Fill a single missing report day with a verified MCP term receipt.

The caller owns the history lock and atomic transaction. Historical receipts
keep their true timestamps. A matching unsealed original takes precedence over
a network request, even if that original ultimately has to be held for review.
"""
from datetime import date,datetime,timezone
from psycopg.pq import TransactionStatus

from v6_deployment import STORE
from v6_lingxing_read import TERM,capture,request,receive_pages,store_pages
from v6_metrics import PT,bounds
from v6_release import require
from v6_store import canonical
import v6_term_seal as seal
import v6_mcp_terms as terms


def _exists(db,scope,day):
    return db.execute("""SELECT EXISTS (SELECT FROM lx_source.term_batch
        WHERE store_id=%s AND sid=%s AND profile_id=%s AND report_day=%s)""",(*scope,day)).fetchone()[0]


def _original(db,scope,day):
    rows=db.execute("""SELECT capture_id,last_seen,first_seen,status,expected,reviewed_at
       FROM lx_source.ad_capture WHERE store_id=%s AND sid=%s AND profile_id=%s
         AND tool_id=%s AND first_day=%s AND last_day=%s
       ORDER BY last_seen DESC,reviewed_at DESC,capture_id DESC LIMIT 2""",
        (*scope,TERM,day,day)).fetchall()
    if not rows:
        return None,False
    key,last,first,status,n,reviewed=rows[0]
    require(len(rows)==1 or rows[1][1]!=last,"ambiguous_term_original")
    empty=status=="empty" and n==0
    require(empty or (status=="checked" and n>0),"invalid_term_capture")
    require(bounds(day)[1]<=first<=last<=reviewed and
            first.astimezone(PT).date()==last.astimezone(PT).date(),"unclosed_term_original")
    if empty:
        # The metadata alone cannot establish even an empty response. Verify
        # the exact archived page and its original, scoped request. Never
        # promote this evidence to a zero-spend business report.
        cap=db.execute(seal._CAPTURE,(*scope,key,TERM,day,day)).fetchone()
        pages=db.execute(seal._PAGES,(scope[0],key,TERM))
        facts,meta=seal._verify(scope,day,key,cap,pages)
        require(not facts and meta[5:9]==(first,last,0,1),"invalid_term_capture")
        require(all(v in (None,0) for v in meta[-1].values()),"nonempty_term_summary")
    return key,empty


def _empty(source):
    return dict(status="held",reason="verified_empty_term",rows=0,pages=1,source=source)


class _SingleDay:
    def __init__(self,reader,profile,day):
        self.reader=reader
        self.profile=profile
        self.day=day
        self.pages=0

    def fetch(self,tool,params,profile):
        self.pages+=1
        require(tool==TERM and profile==self.profile and
                canonical(params)==canonical(request(TERM,profile,self.day,self.day,page=self.pages)),
                "unexpected_term_scope")
        return self.reader.fetch(tool,params,profile)


def receive(db,scope,day,today,reader):
    """Collect outside the write transaction, under the caller's session lock."""
    require(db.autocommit and db.info.transaction_status==TransactionStatus.IDLE
            and 3<=(today-day).days<=365,"historical_read_session_required")
    def stamp():
        t=db.execute("SELECT clock_timestamp()").fetchone()[0]
        require(t.astimezone(PT).date()==today,"business_day_changed")
        return t.astimezone(timezone.utc)
    started=stamp()
    packets=receive_pages(scope,_SingleDay(reader,scope[2],day),TERM,day,day,receipt_clock=stamp)
    # Keep an empty page for atomic archive and replay inside recover().
    return scope,day,started,packets


def recover(db,ctx,scope,day,today,reader,*,write=False,received=None):
    require(db.info.transaction_status==TransactionStatus.INTRANS and type(write) is bool,
            "capture_transaction_required")
    require(scope[:2]==(ctx["store_id"],ctx["sid"]) and scope[0].lower()==STORE and ctx["stage"]=="preview",
            "store_not_authorized")
    require(type(day) is date and type(today) is date and 3<=(today-day).days<=365,
            "outside_missing_day_window")
    if _exists(db,scope,day):
        return dict(status="preserved")
    key,empty=_original(db,scope,day)
    if empty:
        return _empty("original")
    if not write:
        return dict(status="unsealed" if key else "missing_original")

    def clock():
        at=db.execute("SELECT clock_timestamp()").fetchone()[0]
        require(isinstance(at,datetime) and at.utcoffset() is not None and at.astimezone(PT).date()==today,
                "business_day_changed")
        return at.astimezone(timezone.utc)

    started=clock()
    fresh=not key
    if fresh and received is not None:
        original_scope,original_day,first,packets=received
        require(original_scope==scope and original_day==day and first.astimezone(PT).date()==today
                and first<=packets[1][0][1]<=packets[1][-1][1]<=started,
                "invalid_staged_term_scope")
        started=first
        data=store_pages(db,scope,TERM,day,day,packets,include_capture_id=True)
        key=data["capture_id"]
    elif fresh:
        require(reader is not None,"missing_term_packets")
        data=capture(db,_SingleDay(reader,scope[2],day),TERM,day,day,include_capture_id=True,
                     receipt_clock=clock)
        key=data["capture_id"]
    replayed,empty=_original(db,scope,day)
    require(not _exists(db,scope,day) and replayed==key,"term_day_changed")
    if empty:
        require(fresh and data["rows"]==0 and data["pages"]==1,"term_packet_mismatch")
        clock()
        return _empty("new")
    result=seal.seal(db,scope,day,key,pagewise=True)
    require(result["verified"] and not result["reused"] and result["rows"]>0,"term_day_not_verified")
    rows=db.execute(terms._BATCHES,(*scope,day,day,TERM)).fetchall()
    latest=terms._inventory(rows,scope,[day]).get(day)
    require(latest and latest[0]==key and latest[3]==result["rows"] and latest[4]=="ready"
            and rows[0][4]<=clock() and len(rows)==1,"term_recovery_readback")
    if fresh:
        require(started<=rows[0][2] and data["rows"]==result["rows"] and data["pages"]==result["pages"],
                "term_packet_mismatch")
    require(db.execute("""SELECT count(*) FROM lx_source.term_batch WHERE store_id=%s AND sid=%s
                  AND profile_id=%s AND report_day=%s""",(*scope,day)).fetchone()==(1,),
            "duplicate_term_seal")
    return dict(status="committed",rows=result["rows"],pages=result["pages"],
                received=latest[2].astimezone(PT).isoformat(timespec="seconds"),
                source="new" if fresh else "original")
