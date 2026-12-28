"""Read a release-pinned OpenAPI #1 SP operation ledger after product authorization.

The caller proves access to the requested group (and, separately, campaign).
A complete day needs all seven response shards. One ODS row can produce
several DWD fields. Never count those fields as independent operations.
"""
from collections import Counter, defaultdict, deque
from datetime import date, datetime, timezone
from decimal import Decimal
import re

from lx_contract import strict_loads
import v6_ad_facts as facts
import v6_ad_routes as ads
import v6_focus as focus
import v6_native_bid_evidence as bids
import v6_operation_display as display
from v6_deployment import STORE
from v6_lingxing_pg import bound
from v6_metrics import InvalidEvidence, PT
from v6_operation_summary import _private, _safe, _SUBJECT
from v6_release import days, require
from v6_store import canonical, digest


_HASH = re.compile("[a-f0-9]{64}")
_EVENT = re.compile(r"([a-f0-9]{64}):([1-9][0-9]{0,8}):([1-9][0-9]{0,8}):([1-9][0-9]{0,8})")
_MONEY = re.compile(r"[0-9]{1,16}(?:\.[0-9]{1,12})?")
_LIMIT, _MAX_FIELDS, _MAX_INPUT = 5000, 64, 20000
_LEVEL = {"campaigns":"campaign", "adGroups":"ad_group", "productAds":"product_ad",
          "keywords":"keyword", "targets":"product_target",
          "negativeKeywords":"negative_keyword", "negativeTargets":"negative_target"}
_FIELDS = {"BUDGET_AMOUNT":"每日预算", "BID_AMOUNT":"竞价", "DEFAULT_BID_AMOUNT":"默认竞价",
           "NAME":"名称", "STATUS":"状态", "STRATEGY":"竞价策略", "SKU":"MSKU",
           "MATCH_TYPE":"匹配类型", "NEGATIVE_MATCH_TYPE":"匹配类型",
           "PLACEMENT_TOP":"搜索结果顶部（首页）", "PLACEMENT_TOP_OF_SEARCH":"搜索结果顶部（首页）",
           "PLACEMENT_REST_OF_SEARCH":"搜索结果的其余位置",
           "PLACEMENT_PRODUCT_PAGE":"商品页面", "PLACEMENT_PRODUCT_PAGES":"商品页面"}
_MODES = {"negativeexact":"否定精准", "negativephrase":"否定词组",
          "exact":"精准匹配", "phrase":"词组匹配", "broad":"广泛匹配"}
_AMOUNTS = {"BUDGET_CHANGE":"budget","DAYPART_BUDGET":"budget","DAYPART_BID":"bid","BID_CHANGE":"bid"}
# Exact provider module codes. These are labels for the source of an
# observation; they do not imply a schedule, a successful bid or attribution.
_ORIGIN = {"TimingTactics":"分时策略","WebPage":"网页操作","history":"历史记录",
           "GrabPosition":"关键词抢位","RuleEngine":"自动规则","timingTask":"定时任务",
           "timingTaskNew":"新版定时任务","StepBudget":"递增预算","CustomSet":"自定义设置"}
_CAMPAIGN_FIELDS = {"IN_BUDGET":"预算内标记","PORTFOLIO_ID":"广告组合 ID","START_DATE":"开始日期"}


def _check(ok):
    require(ok,"invalid_native_operations")


# select_batches checked every original page against these dates, but a
# per-day Batch intentionally has no range. Read only the chosen identities
# in the same snapshot. A one-day view can still use a seven-day original.
_PERIODS = """
    SELECT b.batch_id,b.scope_id,b.scope#>>'{filters,operate_type}',
           b.first_day,b.last_day,b.state,b.received_at,b.contract_version
    FROM v6.sys_batch b
    WHERE b.store_id=%(store)s AND b.sid=%(sid)s AND b.endpoint=%(endpoint)s
      AND b.batch_id=ANY(%(bids)s::text[]) AND b.currency='USD' AND b.source_kind='response'
      AND b.received_at<=b.verified_at AND b.verified_at<=%(published)s
      AND b.expected_rows=b.received_rows AND b.issues->'blocking'='[]'::jsonb
      AND lower(b.scope#>>'{filters,sponsored_type}')='sp' AND b.scope#>>'{filters,log_source}'='all'
      AND (b.scope->>'profile_id'=%(profile)s OR
           (b.scope->>'profile_id' IS NULL AND b.state='captured'))
"""


def _periods(db,ctx,scope,approved):
    # A legacy nonempty receipt without an explicit request profile has
    # already passed the full projection profile check in select_batches.
    wanted={r.batch_id:r for refs in approved.values() for r in refs}
    periods={}
    if not wanted:
        return periods
    args=dict(store=scope[0],sid=scope[1],profile=scope[2],endpoint=ads.LOG,
              bids=sorted(wanted),published=ctx["published"])
    for bid,key,role,first,last,state,received,version in db.execute(_PERIODS,args):
        r=wanted.get(bid)
        _check(r and bid not in periods and type(first) is date and type(last) is date
               and (key,role,state,received,version)==(r.scope_id,r.variant,r.state,r.received_at,r.contract_version)
               and first<=last<=r.received_at.astimezone(PT).date())
        periods[bid]=first,last
    _check(periods.keys()==wanted.keys())
    return periods


def _calendar(db,ctx,scope,start,end,*,authorized_campaign=None,withheld_days=None,campaign_only=False,
              needs_close=None,receipt_days=None):
    # A campaign budget receipt never certifies the group ledger. Keep the
    # default seven-shard requirement for every existing operations consumer.
    if campaign_only:
        _check(authorized_campaign and withheld_days is not None)
    if receipt_days is not None:
        _check(authorized_campaign and not campaign_only and type(receipt_days) is list and not receipt_days)
    roles=("campaigns",) if campaign_only else ads.VARIANTS[ads.LOG]
    dates=days(start,end)
    refs=ads.select_batches(db,ctx,start,end,scope[2],[ads.LOG])
    unsequenced={} if receipt_days is not None else None
    if authorized_campaign is not None:
        from v6_fold_selection import scoped
        refs=scoped(db,refs,authorized_campaign,unsequenced=unsequenced)
    calendar=[]
    chosen={}
    signatures={}
    approved={}
    for day in dates:
        valid=[]
        for role in roles:
            ref=refs.get((day,ads.LOG,role))
            _check(ref and (ref.day,ref.endpoint,ref.variant)==(day,ads.LOG,role))
            if campaign_only and ref.state=="missing":
                # A rejected, unscoped empty receipt cannot establish absence.
                _check(not ref.reason and not ref.batch_id and ref.received_at is None)
            if campaign_only and ref.state=="intraday_only":
                # A last page captured after midnight does not close the
                # preceding pages. Do not use the provisional rows as a log.
                start_at,end_at=ref.first_received_at,ref.received_at
                _check(ref.source=="response" and ref.reason=="post_close_recapture_required"
                       and _HASH.fullmatch(ref.batch_id or "") and _HASH.fullmatch(ref.scope_id or "")
                       and type(ref.rows) is int and ref.rows>=0
                       and all(isinstance(t,datetime) and t.utcoffset() is not None for t in (start_at,end_at))
                       and start_at.astimezone(timezone.utc)<=end_at.astimezone(timezone.utc)
                           <=ctx["published"].astimezone(timezone.utc)
                       and start_at.astimezone(PT).date()==day<ctx["last"]==ctx["published"].astimezone(PT).date())
                if needs_close is not None:
                    needs_close.add(day)
            if ref.state in ("missing","intraday_only"):
                continue
            if role=="campaigns" and ref.state=="unprojected" and ref.reason=="ambiguous_pacific_time":
                if authorized_campaign and withheld_days is not None:
                    withheld_days.append(str(day))
                continue
            _check(ref.state in ads.OK and ref.source in ("response","extracted"))
            if ref.source=="extracted":
                _check(not campaign_only)
                continue
            lo,hi=ref.first_received_at,ref.received_at
            _check(all(isinstance(t,datetime) and t.utcoffset() is not None for t in (lo,hi))
                   and lo.astimezone(timezone.utc)<=hi.astimezone(timezone.utc)<=ctx["published"].astimezone(timezone.utc)
                   and lo.astimezone(PT).date()>=day
                   and _HASH.fullmatch(ref.batch_id or "") and _HASH.fullmatch(ref.scope_id or "")
                   and type(ref.rows) is int and ref.rows>=0 and (ref.rows==0)==(ref.state=="empty"))
            if day==lo.astimezone(PT).date():
                _check(day==ctx["last"]==ctx["published"].astimezone(PT).date()
                       and ref.reason=="intraday_as_of_release")
            else:
                _check(ref.reason is None)
            signature=(role,ref.scope_id,lo,hi,ref.rows,ref.contract_version)
            _check(signatures.setdefault(ref.batch_id,signature)==signature)
            valid.append(ref)
        if len(valid)!=(1 if campaign_only else len(_LEVEL)):
            continue
        # A single multi-day receipt can serve several dates, but never two
        # roles on the same date. Do not treat mixed contracts or a first
        # intraday page plus a later post-close page as a closed day.
        version=valid[0].contract_version
        intraday=day==ctx["published"].astimezone(PT).date()
        _check(isinstance(version,str) and version.strip()
               and len({r.batch_id for r in valid})==len(valid)
               and all(r.contract_version==version and
                       (r.first_received_at.astimezone(PT).date()==day)==intraday and
                       (r.received_at.astimezone(PT).date()==day)==intraday for r in valid))
        approved[day]=valid
    periods=_periods(db,ctx,scope,approved)
    for day,valid in approved.items():
        daily=set()
        for ref in valid:
            first,last=periods[ref.batch_id]
            _check(first<=day<=last)
            daily.add(first==last)
            if ref.state=="captured":
                chosen[day,ref.batch_id]=ref
        basis="daily" if daily=={True} else "range" if daily=={False} else "mixed"
        stamp=max(r.received_at for r in valid)
        calendar.append(dict(day=str(day),received_at=stamp,intraday=stamp.astimezone(PT).date()==day,
                             basis=basis,empty=basis=="daily" and all(r.state=="empty" for r in valid)))
    if receipt_days is not None:
        # Reuse exactly the already scoped seven feeds. An incomplete day
        # contributes no operation or count, even when six parts are present.
        from v6_focus_receipts import _status
        from v6_sp_log_rejection import attach, describe
        parts={}
        for day in dates:
            for role in roles:
                key=day,ads.LOG,role
                parts[day,role]=_status(refs[key],key,ctx)
            _check((day in approved)==all(parts[day,role]["status"] in ads.OK for role in roles))
        attach(db,ctx,scope[2],parts,include_recovery=True)
        describe(parts)
        for day,records in unsequenced.items():
            parts[day,"campaigns"].update(dst_ambiguous=True,unsequenced=records)
        receipt_days.extend(dict(day=str(day),parts=[parts[day,role] for role in roles]) for day in dates)
    return calendar,chosen


# select_batches has validated the selected pages, complete projection, and
# equality with the ODS record. Keep this second read group- and role-scoped.
# Fetch each original only once even when it has multiple changed fields.
_ROWS = """
    WITH picked AS (
      SELECT * FROM unnest(%(days)s::date[],%(bids)s::text[],%(scopes)s::text[],%(roles)s::text[])
          AS p(day,bid,scope,kind)
    )
    SELECT p.day,p.bid,p.scope,p.kind,d.event_id,d.occurred_at,d.captured_at,
           d.campaign_id,d.ad_group_id,d.object_type,d.object_id,d.action_type,d.execution_source,
           d.field_changed,d.before_value,d.after_value,d.context_note,d.negative_match_type,
           (d.raw_payload=r.raw_payload AND r.row_no<=o.row_count AND d.captured_at=o.observed_at) IS TRUE,
           CASE WHEN split_part(d.event_id,':',4)='1' AND octet_length(r.raw_payload::text)<=65536
                THEN r.raw_payload::text END
    FROM picked p JOIN v6.dwd_ad_operation_timeline d
      ON d.batch_id=p.bid AND d.scope_id=p.scope AND d.event_date_pst=p.day
    LEFT JOIN v6.ods_response o ON o.batch_id=d.batch_id AND o.page_no=
      CASE WHEN split_part(d.event_id,':',2) ~ '^[1-9][0-9]{0,8}$' THEN split_part(d.event_id,':',2)::int END
    LEFT JOIN v6.ods_record r ON (r.batch_id,r.page_no)=(o.batch_id,o.page_no) AND r.row_no=
      CASE WHEN split_part(d.event_id,':',3) ~ '^[1-9][0-9]{0,8}$' THEN split_part(d.event_id,':',3)::int END
    WHERE d.store_id=%(store)s AND d.sid=%(sid)s AND d.profile_id=%(profile)s AND d.ad_type='SP'
      AND d.event_date_pst BETWEEN %(first)s AND %(last)s AND d.campaign_id=%(campaign)s
      AND ((d.object_type<>'CAMPAIGN' AND d.ad_group_id=%(group)s)
           OR (d.object_type='AD_GROUP' AND d.ad_group_id='' AND d.object_id=%(group)s)
           OR (%(wide)s AND d.object_type='CAMPAIGN' AND d.ad_group_id='' AND d.object_id=%(campaign)s)
           OR (%(wide)s AND p.kind='negativeKeywords' AND d.object_type='NEGATIVE_KEYWORD'
               AND d.ad_group_id='' AND d.raw_payload->>'operate_type'='campaignNegativeKeywords'
               AND d.raw_payload->'ad_group_id'='null'::jsonb))
    LIMIT %(limit)s
"""


def _originals(db,scope,chosen,campaign,group,wide):
    if not chosen:
        return
    refs=list(chosen.values())
    args=dict(days=[r.day for r in refs],bids=[r.batch_id for r in refs],scopes=[r.scope_id for r in refs],
              roles=[r.variant for r in refs],store=scope[0],sid=scope[1],profile=scope[2],
              first=min(r.day for r in refs),last=max(r.day for r in refs),
              campaign=campaign,group=group,wide=wide,limit=_MAX_INPUT+1)
    sources={}
    originals=Counter()
    for index,(day,bid,key,role,event,at,stamp,cid,gid,kind,oid,*rest) in enumerate(db.execute(_ROWS,args),1):
        require(index<=_MAX_INPUT,"range_too_large")
        ref=chosen.get((day,bid))
        pos=_EVENT.fullmatch(event or "")
        _check(ref and (key,role)==(ref.scope_id,ref.variant) and pos and pos[1]==bid
               and cid==campaign and facts.LEVELS.get(role)==kind and len(rest)==9 and rest[-2] is True
               and all(isinstance(t,datetime) and t.utcoffset() is not None for t in (at,stamp))
               and ref.first_received_at<=stamp<=ref.received_at and at<=stamp and at.astimezone(PT).date()==day)
        page,row,seq=map(int,pos.groups()[1:])
        _check(row<=ref.rows)
        if role=="campaigns":
            _check(wide and gid=="" and oid==campaign)
        elif role=="adGroups":
            _check(gid in ("",group) and oid==group)
        elif role=="negativeKeywords" and gid=="":
            _check(wide)
        else:
            _check(gid==group)
        # Keep day in the checked signature, not in the primary key: a
        # repeated source position cannot become a second operation tomorrow.
        ident=bid,page,row
        if ident not in sources:
            originals[bid]+=1
            _check(originals[bid]<=ref.rows)
        signature=day,role,at,stamp,gid,oid
        metadata,changes=sources.setdefault(ident,(signature,{}))
        _check(metadata==signature and seq not in changes)
        changes[seq]=rest
    for (bid,page,row),((day,role,at,stamp,gid,oid),changes) in sources.items():
        _check(1 in changes and changes[1][-1] and len(changes)<=_MAX_FIELDS)
        raw=strict_loads(changes[1][-1])
        _check(isinstance(raw,dict) and str(raw.get("profile_id"))==scope[2]
               and str(raw.get("campaign_id"))==campaign and str(raw.get("sid",scope[1]))==str(scope[1])
               and raw.get("currency_code") in (None,"USD") and raw.get("report_date") in (None,str(day)))
        if role=="negativeKeywords" and gid=="":
            from v6_sp_log_kinds import is_campaign_negative
            _check(wide and is_campaign_negative(raw))
        replay=list(facts._events(raw,{"operate_type":role},bid,page,row))
        _check(len(replay)==len(changes))
        for i,(date_key,x) in enumerate(replay,1):
            _check(date_key==day and i in changes and (gid,oid)==(x["ad_group_id"],x["object_id"])
                   and datetime.fromisoformat(x["occurred_at"]).astimezone(timezone.utc)==at.astimezone(timezone.utc)
                   and changes[i][:-2]==[x[k] for k in ("action_type","execution_source","field_changed",
                       "before_value","after_value","context_note","negative_match_type")])
        public_id=digest(canonical(["openapi/sp-log/1",bid,page,row]))
        yield day,role,at,stamp,oid,page,row,public_id,raw,[x for _,x in replay]


def _fields(raw,private,*,campaign=False):
    labels={**_FIELDS,**_CAMPAIGN_FIELDS} if campaign else _FIELDS
    sides=defaultdict(lambda:(deque(),deque()))
    omitted=0
    for side,name in enumerate(("operate_before","operate_after")):
        values=raw[name]
        if values is None and raw.get("change_type")!="update":
            continue
        _check(isinstance(values,list))
        for entry in values:
            code=entry["code"]
            if code not in labels:
                omitted+=1
                continue
            value=_safe(entry["value"],private)
            # Keep the provider flag distinct from a USD budget or a state
            # toggle. Never infer removal from a missing portfolio value.
            if code=="IN_BUDGET" and value not in ("true","false"):
                value=None
            if code=="PORTFOLIO_ID" and not re.fullmatch(ads.ID,value or ""):
                value=None
            if code=="START_DATE":
                try:
                    if not re.fullmatch(r"[0-9]{8}",value or ""):
                        raise ValueError
                    datetime.strptime(value,"%Y%m%d")
                except ValueError:
                    value=None
            if value in (None,"-","--","—","null"):
                value=None
                omitted+=1
            sides[code][side].append(value)
    fields=[]
    for code,(old,new) in sides.items():
        while old or new:
            a=old.popleft() if old else None
            b=new.popleft() if new else None
            if a is None and b is None:
                continue
            if len(fields)>=_MAX_FIELDS:
                omitted+=1
                continue
            field=dict(label=labels[code],before=a,after=b,changed=None)
            if code.startswith("PLACEMENT_"):
                field["delta"]=display.placement_delta(a,b)
            fields.append(field)
    return fields,omitted


def _value_category(field):
    """Compare the visible values of one paired field, never an execution outcome."""
    label,old,new=field["label"],field["before"],field["after"]
    kind="budget_state" if label=="预算内标记" else _SUBJECT.get(label)
    if not kind or old is None or new is None:
        return None
    if kind in ("budget","bid","placement"):
        if kind=="placement":
            if old.endswith("%")!=new.endswith("%"):
                return None
            old,new=old.removesuffix("%"),new.removesuffix("%")
        if not (_MONEY.fullmatch(old) and _MONEY.fullmatch(new)):
            return None
        return kind if Decimal(old)!=Decimal(new) else None
    if kind=="state":
        return kind if display.state_change(old,new) else None
    return kind if old!=new else None


def _event(scope,campaign,group,wide,entry):
    from v6_sp_log_kinds import is_campaign_negative
    day,role,at,stamp,oid,page,row,key,raw,changes=entry
    obj=_LEVEL[role]
    private=_private(raw,scope[2])
    if raw.get("user_id") not in (None,0,"","0"):
        private.append(str(raw["user_id"]))
    _check(isinstance(oid,str) and re.fullmatch(ads.ID,oid) and oid not in private)
    fields,omitted=_fields(raw,private,campaign=obj=="campaign" and wide)
    categories={_SUBJECT[x["label"]] for x in fields if x["label"] in _SUBJECT}
    if any(x["label"]=="预算内标记" for x in fields):
        categories.add("budget_state")
    actions=sorted({v["action_type"] for v in changes})
    if "STATE_TOGGLE" in actions and not any(_value_category(f)=="state" for f in fields):
        actions=[a for a in actions if a!="STATE_TOGGLE"] or ["OTHER"]
    # The field feed omits precisely this projection. Do not guess from
    # formatted, potentially redacted values in the browser.
    note=changes[0].get("context_note") if len(changes)==1 else None
    if obj.startswith("negative_"):
        categories.add("negative")
    if obj!="campaign" and ({"budget","placement"} & categories or any(
            s in ("DAYPART_BUDGET","BUDGET_CHANGE","PLACEMENT_ADJUST") for s in actions)):
        return None
    on_campaign=is_campaign_negative(raw)
    _check(not on_campaign or wide and obj=="negative_keyword")
    if obj=="campaign" or on_campaign:
        gid=None
    else:
        gid=group
    modes={x[k] for x in fields if x["label"]=="匹配类型" for k in ("before","after") if x[k]}
    match=None
    if len(modes)==1:
        match=_MODES.get(next(iter(modes)).replace("_","").lower())
        if match and match.startswith("否定")!=obj.startswith("negative_"):
            match=None
    title=_safe(raw.get("object_name"),private)
    if not title:
        names={x[k] for x in fields if x["label"]=="名称" for k in ("before","after") if x[k]}
        title=next(iter(names)) if len(names)==1 else None
    local=at.astimezone(PT)
    change=raw.get("change_type")
    base=dict(event_id=key,day=str(day),local_time=local.strftime("%Y-%m-%d %H:%M:%S"),
              occurred_at=local,time_ambiguous=False,received_at=stamp,page=page,row=row,ad_type="SP",
              campaign_id=campaign,group_id=gid,campaign_name=_safe(raw.get("campaign_name"),private),
              group_name=_safe(raw.get("ad_group_name"),private) if gid else None,
              object_id=oid,
              target_label=title,match_type=match,success=None,action_types=actions,
              log_note=note if note in ("unchanged","sp_history_no_action") else None,
              source_change=change if change in ("create","update","archive","delete") else None,
              source=_ORIGIN.get(raw.get("function_name"),"其他来源"))
    if on_campaign:
        base["campaign_negative"]=True
    amounts=[x for x in changes if x["action_type"] in _AMOUNTS]
    primary=None
    if len(amounts)==1:
        part=amounts[0]
        kind=_AMOUNTS[part["action_type"]]
        if (kind=="budget" and obj=="campaign" and wide or
                kind=="bid" and obj in ("ad_group","keyword","product_target","campaign") and
                (wide or obj!="campaign")):
            def price(name):
                value=part[name+"_value"]
                return value if isinstance(value,str) and _MONEY.fullmatch(value) and value not in private else None
            primary=dict(base,object_type="group" if obj=="ad_group" else obj,kind=kind,
                         before=price("before"),after=price("after"),before_basis=None,after_basis=None,changed=None)
            categories.add(kind)
    detail=None
    if primary is None or len(fields)!=1 or omitted or len(categories)>1:
        # Scope checks above must inspect *all* original fields, including
        # hidden/unchanged placements. Only paired updates qualify for the
        # change filters. Keep every visible field in the original evidence.
        edits={_value_category(f) for f in fields} if change=="update" else set()
        edits.discard(None)
        if obj.startswith("negative_"):
            edits.add("negative")
        if (obj=="campaign" and change=="update" and len(changes)==1
                and changes[0]["field_changed"]=="NAME" and changes[0]["context_note"]=="changed"
                and any(f["label"]=="名称" and f["before"] and f["after"] and f["before"]!=f["after"]
                        for f in fields)):
            edits={"name"}
            base["action_label"]="名称修改"
        detail=dict(base,object_type=obj,categories=sorted(edits) or ["other"],fields=fields,
                    omitted_fields=omitted,shared_event=primary is not None)
    return primary,detail


def read(db,ctx,scope,start,end,campaign,group,*,campaign_access,withheld_days=None,receipt_days=None):
    """Read only the already-authorized group. No incomplete day borrows another source."""
    _check(focus.independent() and ctx.get("release_kind")=="focus" and ctx["stage"]=="preview"
           and ctx["store_id"].lower()==STORE and ctx["scope_id"]==focus.data_scope(ctx["sid"])
           and scope[:2]==(ctx["store_id"],ctx["sid"]) and scope==bound(db)
           and type(start) is date and type(end) is date and ctx["first"]<=start<=end<=ctx["last"]
           and 0<=(end-start).days<365 and re.fullmatch(ads.ID,campaign or "") and re.fullmatch(ads.ID,group or "")
           and scope[2] not in (campaign,group) and type(campaign_access) is bool)
    try:
        calendar,chosen=_calendar(db,ctx,scope,start,end,authorized_campaign=campaign if campaign_access else None,
                                  withheld_days=withheld_days,receipt_days=receipt_days)
        if not calendar:
            return None
        events=[]
        observations={}
        for original in _originals(db,scope,chosen,campaign,group,campaign_access):
            entry=_event(scope,campaign,group,campaign_access,original)
            if entry:
                events.append(entry)
                if len(events)<=_LIMIT:
                    bids.observe(observations,original,entry)
        events.sort(key=lambda pair:((pair[0] or pair[1])["occurred_at"].astimezone(timezone.utc),
                                     (pair[0] or pair[1])["event_id"]),reverse=True)
        total=len(events)
        complete=[r["day"] for r in calendar]
        pairs=bids.candidates(observations) if total<=_LIMIT else []
        clock=dict(days=complete,intraday_days=[r["day"] for r in calendar if r["intraday"]],
                   receipts=calendar,observed_at=max(r["received_at"] for r in calendar))
        def series(index):
            n=sum(pair[index] is not None for pair in events)
            items=[pair[index] for pair in events[:_LIMIT] if pair[index] is not None]
            return dict(items=items,total=n,truncated=len(items)<n)
        return dict(store_id=ctx["store_id"],release_id=ctx["release_id"],stage=ctx["stage"],
                    timezone=PT.key,ad_type="SP",source="lingxing-openapi",campaign_id=campaign,
                    group_id=group,campaign_access=campaign_access,independent_snapshot=True,
                    historical_metrics=False,start_date=start,end_date=end,published_at=ctx["published"],
                    after_release=False,first_day=complete[0],last_day=complete[-1],
                    status="partial" if total>_LIMIT or len(calendar)<len(days(start,end)) else
                           "ready" if total else "no_record",
                    unique_events=total,bid_comparisons=[v for _,strict,v in pairs if strict],
                    **display.presentation(total,pairs,ctx["release_id"]),
                    operations=dict(**clock,**series(1)),**clock,**series(0))
    except InvalidEvidence:
        raise
    except (TypeError,ValueError,KeyError,IndexError,ArithmeticError,AttributeError,RecursionError):
        raise InvalidEvidence("invalid_native_operations") from None
