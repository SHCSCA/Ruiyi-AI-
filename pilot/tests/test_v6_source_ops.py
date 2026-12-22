"""Exercise the PC operation parser with synthetic source-file reader output only."""
from pathlib import Path
import shutil
import subprocess
import unittest


ENGINE = Path(__file__).resolve().parents[1] / "static" / "v6" / "source-ops.js"
HARNESS = r"""
const assert = require("node:assert/strict");
const window={};
const HEAD=['操作时间(US时间)','操作员','广告组合','广告活动','广告组','操作对象','对象详情','功能来源',
            '类型','操作前的数据','操作后的数据','是否成功','备注'];
const row=(props={})=>Object.assign(['2026-11-30 08:00:00','','组合','广告活动一','','SP 广告活动',
                                      '广告活动一','分时策略','更新','每日预算 : 1.00','每日预算 : 15.00','SUCCESS',''],props);
const book=(rows,headers=HEAD)=>({sheet:"明细",sheets:["明细"],format:"xlsx",rows:[headers,...rows],
   rowNumbers:[1,...rows.map((_,i)=>i+2)]});
const bid=(n,from,to,source='网页操作')=>row({0:'2026-11-30 08:00:'+String(n).padStart(2,'0'),
      4:'广告组一',5:'SP 关键词',6:'样本',7:source,9:'竞价 : '+from,10:'竞价 : '+to});
const parse=(...records)=>window.PilotSourceOps.parse(book(records));
"""


@unittest.skipUnless(shutil.which("node"), "Node.js is required to test the PC workbench")
class OperationReader(unittest.TestCase):
    def js(self, tests):
        result = subprocess.run(["node","-"],input=HARNESS+"\n"+ENGINE.read_text("utf8")+"\n"+tests,
                                encoding="utf8", timeout=12,capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_example_executions_count_changes_separately(self):
        self.js(r"""
const result=window.PilotSourceOps.parse({rows:[HEAD,
 row({0:'2026-11-30 23:03:13',9:'每日预算 : 15.00',10:'每日预算 : 1.00'}),
 row({0:'2026-11-30 06:06:13'}),row({0:'2026-11-30 00:32:04',10:'每日预算 : 1'})],rowNumbers:[1,2,14,36]});
const {stats,items}=result;
assert.deepEqual([stats.rows,stats.days,stats.scheduledBudget,stats.scheduledChanged,stats.scheduledSame],
                 [3,1,3,2,1]);
assert.equal(stats.first,'2026-11-30 00:32:04');
assert.equal(stats.last,'2026-11-30 23:03:13');
assert.equal(result.timeLabel,HEAD[0]);
assert.equal(items[2].line,36);
assert.equal(items[2].after,'每日预算 : 1');
assert.equal(items[2].level,'campaign');
assert.equal(items[2].channel,'SP');
assert.equal(items[0].fields[0].after,'1.00');
""")

    def test_agencies_and_default_bid_transitions_never_produce_numeric_delta(self):
        self.js(r"""
const {stats,items}=parse(bid(1,'广告组默认竞价','1.20'),bid(2,'2.70','2.90','关键词抢位'),
  bid(3,'1.20','1.28','AI托管'),bid(4,'1.20','1.2'),bid(5,'1.00','广告组默认竞价'),
  bid(6,'2.20','3.20','分时策略'),bid(7,'-2','7'),bid(8,'5%','7%'));
assert.deepEqual([stats.bidChanges,stats.numericBidChanges,stats.defaultBidChanges,stats.scheduledBidChanges],
                 [5,3,2,1]);
assert.equal(stats.scheduledBudget,0);
assert.equal(items[0].fields[0].fromDefault,true);
assert.equal(items[0].fields[0].numeric,false);
assert.equal(items[4].fields[0].toDefault,true);
assert.equal(items[2].level,'group');
assert.equal(stats.bySource['关键词抢位'],1);
assert.equal(items[6].fields[0].state,'unknown');
assert.equal(items[7].fields[0].state,'unknown');
""")

    def test_repeat_codes_are_paired_by_ordinal_and_one_sided_fields_stay_separate(self):
        self.js(r"""
const {items,stats}=parse(row({9:'搜索结果顶部（首页） : 5%,商品页面 : 30%,搜索结果顶部(首页) : 12%,状态 : 启用',
  10:'状态 : 暂停,搜索结果顶部（首页） : 5.00%,搜索结果的其余位置 : 10%,搜索结果顶部(首页) : 0%'}));
const top=items[0].fields.filter(f=>f.key==='搜索结果顶部（首页）');
assert.deepEqual(top.map(f=>[f.occurrence,f.before,f.after,f.state]),
                 [[1,'5%','5.00%','same'],[2,'12%','0%','change']]);
assert.equal(stats.placementChanges,1);
assert.equal(stats.placementOneSided,2);
assert.equal(stats.paused,1);
assert.deepEqual(items[0].fields.filter(f=>['before_only','after_only'].includes(f.state))
  .map(f=>[f.before,f.after]),[['30%',null],[null,'10%']]);
""")

    def test_creation_initials_and_incomplete_records_are_not_executed_changes(self):
        self.js(r"""
const {items,stats}=parse(row({8:'新增',9:'',10:'每日预算 : 50,状态 : 启用,默认竞价 : 1,商品页面 : 5%'}),
   row({9:'',10:'预算 : 20'}),row({9:'每日预算 : null',10:'每日预算 : 30'}),
   row({9:'状态 : NULL',10:'状态 : 启用'}),row({9:'状态 : 暂停',10:'状态 : 启用'}));
assert.ok(items[0].fields.every(x=>x.state==='initial'));
assert.equal(items[2].fields[0].state,'after_only');
assert.equal(stats.scheduledUnknown,2);
assert.equal(stats.budgetChanges,0);
assert.equal(stats.bidChanges,0);
assert.equal(stats.placementChanges,0);
assert.equal(stats.enabled,1);
""")

    def test_negative_words_level_match_and_provenance_are_per_event(self):
        self.js(r"""
const g={5:'SP 广告组否定关键词',4:'广告组一',7:'网页操作',6:'12.0',8:'新增',9:'',10:'状态 : 启用,关键词 : 12,匹配方式 : 否定精准'};
const {items,stats}=parse(row(g),
 row({...g,5:'SP 广告活动否定关键词',4:'',10:'状态 : 启用,关键词 : 前缀, 后缀:one,匹配方式 : 否定词组'}),
 row({...g,8:'--',9:'状态 : 启用',10:'状态 : 归档'}),
 row({...g,8:'删除',9:'关键词 : 12,匹配方式 : 否定精准',10:''}),
 row({...g,5:'SP 广告组否定商品投放',10:'状态 : 启用'}));
assert.deepEqual([stats.negativeAdds,stats.negativeExact,stats.negativePhrase,stats.negativeArchives,
     stats.negativeRemovals,stats.negativeTargetAdds,stats.negativeWords],[2,1,1,1,1,1,2]);
assert.equal(items[0].negative.text,'12');
assert.equal(items[0].negative.textSource,'after');
assert.equal(items[1].negative.text,'前缀, 后缀:one');
assert.equal(items[1].level,'campaign');
assert.equal(items[2].negative.match,null);
assert.equal(items[2].negative.textSource,'detail');
assert.equal(items[3].negative.matchSource,'before');
assert.equal(items[4].negative.text,null);
""")

    def test_new_negative_does_not_borrow_an_earlier_match_type(self):
        self.js(r"""
const neg={5:'SB 广告组否定关键词',4:'组',6:'原文',8:'新增',9:'匹配方式 : 否定词组'};
const {items,stats}=parse(row({...neg,10:'关键词 :  Foo  Bar '}),
 row({...neg,10:'关键词 : Foo,匹配方式 : 否定词组,匹配方式 : 否定精准'}));
assert.equal(items[0].negative.text,' Foo  Bar ');
assert.equal(items[0].negative.match,null);
assert.equal(items[1].negative.match,null);
assert.equal(items[1].negative.matchSource,'ambiguous');
assert.equal(stats.negativeAdds,2);
assert.equal(stats.negativePhrase,0);
assert.equal(stats.negativeExact,0);
""")

    def test_numeric_precision_currency_and_status_preserved(self):
        self.js(r"""
const {items,stats}=parse(row({5:'SB 广告活动',9:'预算：$9,007,199,254,740,992.01',10:'预算：9007199254740992.02'}),
  row({9:'预算 : 1.000000000000000000000001',10:'预算 : 1.000000000000000000000000'}),
  row({9:'预算 : 0.0',10:'预算 : 0'}),row({9:'预算 : -',10:'预算 : 0'}));
assert.equal(stats.scheduledBudget,4);
assert.equal(stats.scheduledChanged,2);
assert.equal(stats.scheduledSame,1);
assert.equal(stats.scheduledUnknown,1);
assert.equal(items[0].fields[0].before,'$9,007,199,254,740,992.01');
assert.equal(items[0].channel,'SB');
assert.equal(items[3].fields[0].state,'after_only');
""")

    def test_failure_unknown_and_exact_duplicate_not_counted_as_new_successes(self):
        self.js(r"""
const {items,stats}=parse(row(),row(),row({11:'FAIL'}),row({11:'未知'}),row({11:'失败'}),
 row({11:'SUCCESS',12:'另一条'}),row({7:'__proto__'}));
assert.deepEqual([stats.rows,stats.success,stats.failed,stats.unknown,stats.duplicates,stats.counted],[7,4,2,1,1,3]);
assert.equal(items[1].duplicateOf,2);
assert.equal(items[1].counted,false);
assert.equal(items[2].success,false);
assert.equal(items[3].success,null);
assert.equal(stats.budgetChanges,3);
assert.equal(stats.scheduledChanged,2);
assert.equal(stats.bySource['__proto__'],1);
assert.equal(Object.getPrototypeOf(stats.bySource),null);
assert.equal({}.polluted,undefined);
""")

    def test_sheet_preamble_reordered_optional_columns_and_no_mutation(self):
        self.js(r"""
const cols=[8,11,6,4,5,3,0,7,10,9];
const b={rows:[['说明'],cols.map(i=>i===0?'操作时间（US时间）':HEAD[i]),cols.map(i=>row()[i])],rowNumbers:[2,7,22]};
const copy=JSON.stringify(b);
const d=window.PilotSourceOps.parse(b);
assert.equal(d.headerLine,7);assert.equal(d.items[0].line,22);
assert.equal(d.items[0].operator,'');assert.equal(d.items[0].remark,'');
assert.equal(JSON.stringify(b),copy);
assert.equal(d.stats.scheduledBudget,1);
""")

    def test_invalid_header_clock_and_grain_rejected(self):
        self.js(r"""
for (const data of [null,{},book([]),book([row()],HEAD.slice(0,11)),book([row()],[...HEAD,'操作时间']),
  book([row()],['其他']),{rows:[HEAD,row()],rowNumbers:[4,4]},book([row({11:1})]),
  ...['','2026-02-29 00:00:00','2026-12-01','2026-12-01 24:00:00','not a time'].map(d=>book([row({0:d})]))])
  assert.throws(()=>window.PilotSourceOps.parse(data));
""")

    def test_original_day_and_same_second_independent_changes_stay_separate(self):
        self.js(r"""
const a='2026-11-01 01:30:00';
const {items,stats}=parse(row({0:a}),row({0:a,3:'另一活动'}),row({0:'2026-9-3 2:01:02'}));
assert.equal(items.length,3);
assert.equal(stats.first,'2026-9-3 2:01:02');
assert.equal(stats.last,a);assert.equal(stats.days,2);
assert.equal(items[0].at,a);assert.equal(items[2].day,'2026-09-03');
assert.equal(stats.duplicates,0);
assert.equal(stats.campaigns,2);
""")
