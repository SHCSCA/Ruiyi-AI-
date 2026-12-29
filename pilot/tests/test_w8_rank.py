"""Synthetic ranking contracts and an opt-in PG18 check on a new W6 private fixture."""
from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone
import os
from pathlib import Path
import re
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

import psycopg
from psycopg.conninfo import conninfo_to_dict

import v6_focus as focus
from w3_identity import STORE
import w4_cache_job as job
import w4_xiyou_client as transport
import w5_rank_project as projection
import w5_rank_read as reader
from w5_runtime import head
import w8_rank_backfill as fill
import xiyou_rank_history as ranks

ASIN=min(focus.CHILDREN)
WORD="synthetic faucet"
OLD="synthetic total only"
DAY=date(2026,12,27)
ONE=timedelta(days=1)
UTC=timezone.utc
NOW=datetime(2026,12,28,14,0,tzinfo=UTC)
SLOT=job.slot(NOW)


def point(day,organic,ad):
    def item(kind,values):
        total,page,position=values
        return dict(displayPosition=kind,totalRank=total,page=page,pageRank=position)
    return dict(date=str(day),displayPositions=[
        item("or",organic),item("sbv",(2,1,2)),item("sp",ad),item("sb",(1,1,1))])


def trends(asin=ASIN,word=WORD,end=DAY,second=False):
    records=[]
    for i in range(30):
        organic=(59,2,8) if second else (7,1,7)
        ad=(4,1,4) if second else (18,2,3)
        if i:
            organic=(8,1,8) if second else (63,2,15)
            ad=(19,2,2) if second else (12,1,12)
        records.append(point(end-i*ONE,organic,ad))
    return dict(status=200,cost_credits=2,data=dict(asin=asin,searchTerm=word,country="US",trends=records))


def daily(day=DAY,word=WORD):
    raw=point(day,(103,2,17),(18,2,6))
    records=[dict(position=item["displayPosition"],rankTime=str(day)+"T10:00:00-08:00",
                  totalRank=item["totalRank"],page=item["page"],pageRank=item["pageRank"])
             for item in raw["displayPositions"]]
    return dict(status=200,cost_credits=1,data=dict(total=1,
        queryPeriod=dict(startDate=str(day),endDate=str(day)),list=[
            dict(country="US",searchTerm=word,ranks=records)]))


class Ranking(TestCase):
    def test_daily_and_trend_use_the_same_observation_never_page_arithmetic(self):
        actual=ranks.parse_daily_ranks([daily()],[WORD],DAY,NOW.isoformat())
        self.assertEqual(fill.columns(actual[WORD]["rows"]),(103,18,2,17,2,6))
        trail=fill.decode(trends(),ASIN,WORD,DAY)
        self.assertEqual(len(trail),30)
        self.assertEqual(trail[DAY],("ranked",7,18,1,7,2,3))
        self.assertEqual(trail[DAY-ONE],("ranked",63,12,2,15,1,12))

    def test_preserve_total_only_and_avoid_cross_channel_pairs(self):
        doc=trends()
        items=doc["data"]["trends"][0]["displayPositions"]
        del items[0]["page"]
        del items[2]["pageRank"]
        self.assertEqual(fill.decode(doc,ASIN,WORD,DAY)[DAY],("ranked",7,18,None,None,None,None))
        items[2]["totalRank"]=0
        self.assertEqual(fill.decode(doc,ASIN,WORD,DAY)[DAY],("ranked",7,1,None,None,1,1))
        items.clear()
        self.assertEqual(fill.decode(doc,ASIN,WORD,DAY)[DAY],("unranked",None,None,None,None,None,None))
        doc["data"]["trends"].pop(0)
        self.assertNotIn(DAY,fill.decode(doc,ASIN,WORD,DAY))

    def test_invalid_position_identity_or_day(self):
        for field in ("page","pageRank","totalRank"):
            for invalid in (True,-1,2**31,"15"):
                doc=trends()
                doc["data"]["trends"][0]["displayPositions"][0][field]=invalid
                with self.subTest(field=field,invalid=invalid),self.assertRaises(ranks.CheckError):
                    fill.decode(doc,ASIN,WORD,DAY)
        for field,new in (("asin","B999999999"),("country","CA"),("searchTerm","not scoped")):
            doc=trends()
            doc["data"][field]=new
            with self.assertRaises(ValueError):
                fill.decode(doc,ASIN,WORD,DAY)
            del doc["data"][field]
            with self.assertRaises(ValueError):
                fill.decode(doc,ASIN,WORD,DAY)
        with self.assertRaises(ranks.CheckError):
            fill.decode(trends(end=DAY+ONE),ASIN,WORD,DAY)
        doc=trends()
        doc["data"]["trends"].append(doc["data"]["trends"][0])
        with self.assertRaises(ranks.CheckError):
            fill.decode(doc,ASIN,WORD,DAY)

    def test_whitelisted_rpc_and_bounds(self):
        source=transport.Source.__new__(transport.Source)
        source._request=Mock()
        source.trends(ASIN,WORD,DAY)
        tool,args,_=source._request.call_args.args
        self.assertEqual(tool,"get_asin_keyword_rank_trends")
        self.assertEqual(args,dict(country="US",asin=ASIN,keyword=WORD,
                                   start_date="2026-11-28",end_date=str(DAY)))
        self.assertTrue(transport.mcp.xiyou_call_allowed(tool,args))
        with self.assertRaises(ValueError):
            source.trends("invalid",WORD,DAY)
        with self.assertRaises(ValueError):
            source.ranks("invalid",[WORD],DAY)
        with self.assertRaises(ValueError):
            source.bids(["x"]*101)
        source._request.assert_called_once()

    def test_no_quota_no_call_price_or_transport_change_stops_the_slot(self):
        quota=dict(week=10000,month=30000,callable=True,cost=0)
        self.assertEqual(job.available(quota),120)
        self.assertEqual(job.available(dict(quota,week=501)),1)
        self.assertEqual(job.available(dict(quota,month=1501)),1)
        self.assertEqual(job.available(dict(quota,callable=False)),0)
        self.assertEqual(job.available(dict(quota,cost=3)),117)
        db=Mock()
        db.transaction.side_effect=nullcontext
        source=Mock()
        self.enterContext(patch.object(job,"datetime",**{"now.return_value":NOW}))
        self.enterContext(patch.object(fill,"missing",return_value=([(ASIN,WORD),(ASIN,"other")],{})))
        claim=self.enterContext(patch.object(fill,"reserve",return_value=True))
        self.enterContext(patch.object(fill,"complete",return_value=True))
        self.assertEqual(job.collect(db,source,SLOT,DAY,{ASIN:[WORD]},[],1),"budget_or_slot_end")
        self.assertEqual(job.collect(db,source,SLOT-ONE,DAY,{ASIN:[WORD]},[],99),"budget_or_slot_end")
        source.trends.assert_not_called()
        claim.assert_not_called()
        source.trends.return_value={"cost_credits":3}
        self.assertEqual(job.collect(db,source,SLOT,DAY,{ASIN:[WORD]},[],15),"pricing_changed")
        source.trends.assert_called_once()
        source.trends.side_effect=TimeoutError()
        self.assertEqual(job.collect(db,source,SLOT,DAY,{ASIN:[WORD]},[],15),"source_error")
        self.assertEqual(source.trends.call_count,2)
        source.bids.assert_not_called()
        source.ranks.assert_not_called()

    def test_cache_insert_and_daily_observation_absence(self):
        db=Mock()
        db.transaction.side_effect=nullcontext
        job.write(db,NOW,1,[WORD,OLD],asin=ASIN,day=DAY,payload=daily())
        inserts=[x.args[1] for x in db.execute.call_args_list if x.args[0]==fill.INSERT_CACHE]
        self.assertEqual(inserts[0][5:8],("ranked",103,18))
        self.assertEqual(inserts[0][-4:],(2,17,2,6))
        self.assertEqual(inserts[1][5:8],("unobserved",None,None))
        self.assertEqual(inserts[1][-4:],(None,)*4)

    def test_migration_and_fresh_install_agree(self):
        folder=Path(__file__).resolve().parents[1]
        upgrade=(folder/"w8_rank_upgrade.sql").read_text("utf8")
        for file,table in [("w4_cache.sql","w4.xiyou_keyword_rank_cache"),("w5_schema.sql","w5.keyword_rank")]:
            text=(folder/file).read_text("utf8")
            patch=text[text.index("ALTER TABLE "+table+"\n    ADD COLUMN IF NOT EXISTS organic_page"):]
            marker="END; $w8$;" if table.startswith("w4.") else ";"
            patch=patch[:patch.index(marker)+len(marker)]
            self.assertIn(patch.strip(),upgrade)
            self.assertEqual(patch.count("ADD COLUMN IF NOT EXISTS"),4)
        self.assertNotRegex(upgrade,r"(?i)\b(?:delete|truncate|drop)\b")


def isolated(name,user):
    cfg=conninfo_to_dict(os.environ[name])
    path=cfg["host"]
    if (not re.fullmatch(r"/dev/shm/w6-dr-[a-zA-Z0-9_-]+/socket",path)
        or Path(path).resolve(strict=True)!=Path(path) or cfg.get("user")!=user
        or cfg.get("port")!="58917" or cfg.get("dbname")!="ruiyi"
        or any(cfg.get(k) for k in ("service","hostaddr","options"))
        or any(os.environ.get(k) for k in ("PGHOSTADDR","PGSERVICE","PGOPTIONS"))):
        raise RuntimeError("isolated fixture only")
    return psycopg.connect(os.environ[name],autocommit=True)


@skipUnless(os.getenv("W6_ISOLATED")=="1","requires disposable W6 PG18 fixture")
class IsolatedRanks(TestCase):
    def test_charged_once_then_published_at_real_pilot_grain(self):
        owner=self.enterContext(isolated("RUIYI_V6_INTEGRATION_DSN","ruiyi"))
        app=self.enterContext(isolated("RUIYI_V6_DSN","ruiyi_pc_app"))
        reader_db=self.enterContext(isolated("RUIYI_W5_DSN","ruiyi_web_reader"))
        for db in (owner,app,reader_db):
            self.assertEqual(db.info.host,owner.info.host)
            self.assertEqual(db.execute("""SELECT current_setting('port'),current_database(),
                current_setting('server_version_num')::int/10000,inet_server_addr() IS NULL,
                current_setting('listen_addresses')=''""").fetchone(),("58917","ruiyi",18,True,True))
        self.assertEqual(owner.execute("SELECT count(*) FROM w5.keyword_rank").fetchone(),(0,))
        with owner.transaction():
            owner.execute((Path(__file__).resolve().parents[1]/"w8_rank_upgrade.sql").read_text("utf8"))
            owner.execute("""CREATE TABLE IF NOT EXISTS v6.sys_term_seed(store_id text,sid bigint,sources jsonb);
             CREATE TABLE IF NOT EXISTS v6.dwd_rank_observation(store_id text,marketplace text,child_asin text,
               keyword text,snapshot_date date,rank_type text,total_rank int,observed_at timestamptz)""")
            sid,version,scope,end=owner.execute("""SELECT sid,release_id,scope_version,closed_through
                 FROM w5.publish_manifest WHERE head AND store_id=%s""",(STORE,)).fetchone()
            key,=owner.execute("""SELECT DISTINCT batch_id FROM w5.publish_day WHERE release_id=%s
                 AND domain='xiyou' AND store_id=%s""",(version,STORE)).fetchall()
        pairs=[(p,a) for p in sorted(focus.PARENTS) for a in sorted(focus.members(p))[:2]]
        self.assertEqual(len(pairs),8)
        watch={a:[WORD] for p,a in pairs}
        second={a for _,a in pairs[1::2]}
        source=Mock()
        source.trends.side_effect=lambda a,w,d:trends(a,w,d,a in second)
        source.bids.return_value=dict(cost_credits=1,data=dict(total=1,list=[
            dict(searchTerm=WORD,abaReport=dict(reportFromDate=str(end-6*ONE),
                reportToDate=str(end),searchFrequencyRank=2345,weeklySearchVolume=1234))]))
        now=datetime.now(UTC)
        t=job.slot(now)
        app.execute("INSERT INTO w4.xiyou_run(store_id,marketplace,slot) VALUES(%s,'US',%s)",(STORE,t))
        with patch.object(job,"datetime",**{"now.return_value":now}):
            self.assertEqual(job.collect(app,source,t,end,watch,[],17),"complete")
        self.assertEqual(source.trends.call_count,8)
        source.bids.assert_called_once_with([WORD])
        source.ranks.assert_not_called()
        with app.transaction():
            self.assertEqual(fill.missing(app,watch,end),([],{}))
            pending,daily_jobs=fill.missing(app,watch,end+ONE)
            self.assertFalse(pending)
            self.assertEqual(daily_jobs,watch)
        self.assertFalse(fill.reserve(app,t,100,pairs[0][1],WORD,end))
        self.assertEqual(owner.execute("SELECT count(*),sum(credits) FROM w4.xiyou_cost WHERE slot=%s",(t,)).fetchone(),(9,17))
        first=pairs[0][1]
        old=daily(end,OLD)
        for row in old["data"]["list"][0]["ranks"]:
            row.pop("page")
        job.write(app,now,101,[OLD],asin=first,day=end,payload=old)
        with owner.transaction():
            for p,a in pairs:
                words=[WORD,OLD] if a==first else [WORD]
                owner.execute("""INSERT INTO v6.dim_asin_profiles AS profile(store_id,child_asin,variant_role,rank_keywords,revision)
                  VALUES(%s,%s,'NORMAL',%s,1) ON CONFLICT(store_id,child_asin) DO UPDATE
                  SET rank_keywords=excluded.rank_keywords,revision=profile.revision+1""",(STORE,a,words))
            mark,_=projection.watermark(owner,dict(store_id=STORE,marketplace="US",closed_through=end))
            self.assertEqual(mark,t)
            result=projection.project(owner,dict(store_id=STORE,sid=sid,marketplace="US",scope_version=scope,
                    rank_cutoff=t,rank_key=key[0],publish_id=version,closed_through=end))
            self.assertEqual(result,dict(ranks=241,bids=1))
            owner.execute("UPDATE w5.publish_manifest SET rank_cutoff=%s WHERE release_id=%s",(t,version))
        with reader_db.transaction():
            access=SimpleNamespace(unrestricted=False,parents={pairs[0][0]},scope_version=scope)
            ctx=head(reader_db,access,version)
            trail=reader.histories(reader_db,ctx,{first:[WORD.upper(),OLD],pairs[2][1]:[WORD]})
            self.assertEqual(len(trail[first][WORD.upper()]),30)
            self.assertEqual(trail[first][WORD.upper()][end]["organic_page_rank"],7)
            self.assertEqual(trail[first][WORD.upper()][end-ONE]["organic_page"],2)
            self.assertEqual(trail[first][WORD.upper()][end]["ad_page_rank"],3)
            self.assertEqual(trail[first][OLD][end]["organic"],103)
            self.assertIsNone(trail[first][OLD][end]["organic_page"])
            self.assertTrue(all(r["status"]=="unobserved" for r in trail[pairs[2][1]][WORD].values()))
            self.assertEqual(reader.bids(reader_db,STORE,[WORD])[WORD]["aba"],2345)
