"""Synthetic operation envelopes. No real credentials, DB, files or network."""
from datetime import date,datetime,timezone
import json
import unittest

from v6_data_routes import public
from v6_metrics import InvalidEvidence
from v6_operation_summary import project
from test_v6_log_supplement import D,T,PROFILE,event,packet,inspect


def render(**updates):
    data=event(**updates)
    original,=inspect([packet([data])])["events"]
    return project(original,PROFILE)


class PublicOperations(unittest.TestCase):
    def test_automatic_targets_have_two_subjects_without_inventing_an_amount(self):
        rows=[event(i,operate_object="auto_target",adGroupId="88",targetId=str(771+i),typeid=771+i,
                    old_logs=["状态 : 启用","竞价 : 广告组默认竞价"],
                    new_logs=["状态 : "+("暂停" if i<4 else "启用"),"竞价 : 1.50"],
                    targeting_text="同类商品",exp_type="queryHighRelMatches",entity_type="auto")
              for i in range(1,5)]
        replay=inspect([packet(rows)])
        items=[project(r,PROFILE) for r in replay["events"]]
        self.assertEqual(len({r["event_id"] for r in items}),4)
        for original,item in zip(replay["events"],items):
            self.assertEqual(item["event_id"],original["event_id"])
            self.assertEqual((item["day"],item["received_at"],item["time_ambiguous"]),(str(D),T,False))
            self.assertEqual(item["object_id"],original["raw"]["targetId"])
            self.assertEqual((item["object_type"],item["target_label"],item["match_type"]),
                             ("auto_target","同类商品",None))
            self.assertEqual(item["categories"],["bid","state"])
            self.assertEqual(item["fields"][1],dict(label="竞价",before="广告组默认竞价",after="1.50",changed=None))
            self.assertEqual(item["omitted_fields"],0)
        self.assertEqual([r["fields"][0]["changed"] for r in items],[True,True,True,False])

    def test_one_sided_negative_evidence_never_infers_a_creation_or_removal(self):
        for match in ("否定精准","否定词组"):
            for side in ("old_logs","new_logs"):
                lines={"old_logs":[],"new_logs":[]}
                lines[side]=["状态 : 启用","关键词 : shower head","匹配方式 : "+match]
                result=render(operate_object="negative_keyword",keywordId="90071992547409939",
                              entity_type=match,expression="shower head",**lines)
                self.assertEqual((result["match_type"],result["categories"]),(match,["negative","state"]))
                self.assertEqual(result["target_label"],"shower head")
                self.assertEqual(result["object_id"],"90071992547409939")
                self.assertTrue(all(v["changed"] is None for v in result["fields"]))
                self.assertTrue(all(v["after" if side=="old_logs" else "before"] is None for v in result["fields"]))
                self.assertNotIn("新增",str(result))
                self.assertNotIn("删除",str(result))

    def test_placement_units_same_decimal_and_missing_value_do_not_become_changes(self):
        old=["每日预算 : 10.00","SPV视频：0%","商品页面 : 20%","亚马逊企业购 : 50%",
             "搜索结果顶部（首页） : 20%","搜索结果的其余位置 : 15%"]
        new=["搜索结果顶部（首页） : 40%","每日预算 : 10","亚马逊企业购 : 50",
             "SPV视频：0.00%","竞价策略 : 固定竞价"]
        result=render(old_logs=old,new_logs=new)
        self.assertCountEqual(result["categories"],["placement","budget"])
        fields={x["label"]:x for x in result["fields"]}
        self.assertEqual(fields["每日预算"]["before"],"10.00")
        self.assertIs(fields["每日预算"]["changed"],False)
        self.assertIs(fields["SPV视频"]["changed"],False)
        self.assertIs(fields["搜索结果顶部（首页）"]["changed"],True)
        self.assertIsNone(fields["亚马逊企业购"]["changed"])
        self.assertIsNone(fields["商品页面"]["after"])
        self.assertIsNone(fields["搜索结果的其余位置"]["changed"])
        self.assertIsNone(fields["竞价策略"]["before"])

    def test_explicit_match_mode_can_fill_a_gap_but_conflicts_remain_unresolved(self):
        data=dict(operate_object="negative_keyword",old_logs=[],new_logs=["匹配类型 : 否定精准"])
        self.assertEqual(render(**data,entity_type="manual")["match_type"],"否定精准")
        result=render(**data,entity_type="否定词组")
        self.assertIsNone(result["match_type"])
        self.assertEqual(result["fields"][0]["after"],"否定精准")
        self.assertEqual(result["categories"],["negative"])

    def test_duplicate_labels_stay_as_independent_unpaired_observations(self):
        result=render(old_logs=["状态 : 启用","竞价 : 1","竞价 : 2"],
                      new_logs=["竞价 : 5","状态 : 暂停","状态 : 启用","默认竞价 : 8.00"])
        self.assertEqual(len(result["fields"]),7)
        self.assertTrue(all(v["changed"] is None for v in result["fields"]))
        self.assertTrue(all((v["before"] is None)!=(v["after"] is None) for v in result["fields"]))
        self.assertEqual(result["omitted_fields"],0)
        result=render(old_logs=["竞价 : 1","竞价 : https://invalid.invalid"],new_logs=["竞价 : 2"])
        self.assertEqual(result["omitted_fields"],1)
        self.assertEqual(len(result["fields"]),2)
        self.assertTrue(all(v["changed"] is None for v in result["fields"]))

    def test_unknown_code_type_and_multi_option_filter_prove_no_action(self):
        for code,want in ((None,None),("other",None),("FAIL",False),("SUCCESS",True)):
            result=render(operate_object="not_a_public_type",sponsored_type="unknown",code=code,
                          operate_type=["created","archived"],from_source="unpublished_source")
            self.assertIs(result["success"],want)
            self.assertEqual(result["object_type"],"other")
            self.assertEqual(result["ad_type"],"UNKNOWN")
            self.assertEqual(result["source"],"其他来源")
            self.assertEqual(result["categories"],["state"])
            self.assertIs(result["fields"][0]["changed"],True if code=="SUCCESS" else None)
        empty=render(operate_object="unknown",old_logs=[],new_logs=[],operate_type="bidding")
        self.assertEqual((empty["categories"],empty["fields"]),(["other"],[]))

    def test_typed_ids_channels_and_labels_are_explicit(self):
        for kind,key,value in (
            ("campaign","campaignId","230"),("ad_group","adGroupId","31"),("product_ad","adId","34"),
            ("product_target","targetId","81"),("negative_target","targetId","82"),
            ("keyword","keywordId","83"),("audience","audienceId","84"),("portfolio","portfolioId","85")
        ):
            result=render(operate_object=kind,typeid=value,sponsored_type="sbv",**{key:int(value)})
            self.assertEqual((result["object_type"],result["object_id"],result["ad_type"]),(kind,value,"SB"))
        self.assertEqual(render(operate_object="ad_group",adGroupId="81",old_logs=[],
                                new_logs=["名称 : 浴室","默认竞价 : 1.50"])["target_label"],"浴室")
        self.assertEqual(render(operate_object="product_ad",old_logs=[],new_logs=["MSKU : TEST-211"])["target_label"],
                         "TEST-211")
        self.assertEqual(render(operate_object="product_target",targeting_text='asin="B000000001"',
                                sponsored_type="sd")["target_label"],'asin="B000000001"')
        self.assertEqual(render(operate_object="keyword",expression="term",entity_type="广泛匹配")["match_type"],"广泛匹配")
        self.assertIsNone(render(operate_object="profile",typeid=PROFILE)["object_id"])
        with self.assertRaises(InvalidEvidence):
            render(operate_object="keyword",typeid="45",keywordId="46")

    def test_private_fields_urls_and_untrusted_labels_not_emitted(self):
        result=render(operate_object="keyword",expression="https://private.example/path",adGroupId="12",
                      campaigns_name="Private_Name",ad_groups_name=PROFILE,
                      old_logs=["操作员 : Private_Name","状态 : 启用","名称 : https://example.org"],
                      new_logs=["状态 : 暂停","关键词 : jane@private.org","备注 : private",
                                "网址 : private.example","名称 : <a>private</a>","名称 : www.private.org",
                                "名称 : remark: private","未知 : private","名称 : "+PROFILE])
        self.assertEqual(set(result),{"event_id","day","local_time","time_ambiguous","received_at","page","row",
            "ad_type","campaign_id","group_id","campaign_name","group_name","object_type","object_id","target_label",
            "match_type","success","source","categories","fields","omitted_fields"})
        self.assertIsNone(result["target_label"])
        self.assertIsNone(result["group_name"])
        self.assertIsNone(result["campaign_name"])
        self.assertEqual(result["fields"],[dict(label="状态",before="启用",after="暂停",changed=True)])
        self.assertEqual(result["omitted_fields"],10)
        text=json.dumps(public(result),ensure_ascii=False)
        for word in (PROFILE,"Private_Name","Private_Remark","private","http","user_name","targeting_text","raw","<a>"):
            self.assertNotIn(word,text)

    def test_day_hash_coordinates_and_ambiguous_local_time_are_validated(self):
        day=date(2026,11,1)
        at=datetime(2026,11,1,10,tzinfo=timezone.utc)
        packet1=packet([event(1,local_time="2026-11-01 01:30:00")],day=day,stamp=at)
        raw,=inspect([packet1],day=day)["events"]
        self.assertTrue(project(raw,PROFILE)["time_ambiguous"])
        for changes in (dict(ambiguous=False),dict(event_id="outside"),dict(page=True),dict(day=D),
                        dict(group_id="50"),dict(campaign_id="55"),dict(at=at.replace(tzinfo=None))):
            with self.subTest(fields=list(changes)), self.assertRaises(InvalidEvidence):
                project({**raw,**changes},PROFILE)
