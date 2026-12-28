"""Verify rolling activity views, explicit corrections and dated budget observations."""
from datetime import date, datetime, timedelta
import unittest

from assemble_reconciliation import PACIFIC
from campaign_evidence import BudgetObservation, Campaign, CampaignDay, CampaignEvidence, CampaignSnapshot
from campaign_workbench import merge_report
from reconcile_30d import ScopeError


START = date(2026,11,1)


def report(start, end, days, *, budget_day=None, budget="25"):
    observed = datetime.combine(budget_day,datetime.min.time(),tzinfo=PACIFIC) if budget_day else None
    snapshot = CampaignSnapshot(observed_from=observed,observed_to=observed,name="Fixture campaign",state="enabled",
                                budget_type="daily",budget=budget,daily_budget=budget) if observed else None
    observation = {budget_day:BudgetObservation(amount=budget,observed_at=observed)} if observed else {}
    rows = {day:CampaignDay(spend=spend,ad_sales="10.0000",ad_orders=1) for day,spend in days.items()}
    hashes = {start+timedelta(days=i): f"{(start+timedelta(days=i)).toordinal():064x}" for i in range((end-start).days+1)}
    return CampaignEvidence(purpose="lingxing_campaign_daily",store_id="PILOT",start_date=start,end_date=end,
                            source_days={"SP":list(hashes),"SBV":list(hashes)},creative_gaps={},
                            source_sha256=list(hashes.values()),day_sha256=hashes,
                            campaigns=[Campaign(ad_type="SP",profile_id=2,campaign_id=3,snapshot=snapshot,
                                                days=rows,budget_days=observation,brand_spend_days={})])


class CampaignWorkbenchTest(unittest.TestCase):
    def test_overlapping_days_replace_rows_while_prior_coverage_and_budget_remain(self):
        day = START+timedelta(days=1)
        end = START+timedelta(days=2)
        older = report(START,day,{START:"1",day:"8"},budget_day=end)
        rolling = report(day,end,{end:"3"})
        combined = merge_report(older,rolling)
        campaign, = combined.campaigns
        self.assertEqual({day:fact.spend for day,fact in campaign.days.items()},{START:"1",end:"3"})
        self.assertEqual(combined.source_days["SP"],[START,day,end])
        self.assertEqual(campaign.budget_days[end].amount,"25")
        self.assertEqual(merge_report(combined,rolling),combined)

    def test_window_trims_historical_days_and_same_day_budget_conflict_stays_unverified(self):
        end = START+timedelta(days=30)
        old_end = end-timedelta(days=1)
        before = report(START,old_end,{START:"10",old_end:"1"},budget_day=end)
        incoming = report(end,end,{end:"6"},budget_day=end,budget="30")
        campaign = incoming.campaigns[0]
        point = campaign.snapshot
        campaign.snapshot = point.model_copy(update={"observed_to":point.observed_to+timedelta(minutes=1)})
        joined = merge_report(before,incoming)
        self.assertEqual((joined.start_date,joined.end_date),(START+timedelta(days=1),end))
        self.assertEqual(set(joined.campaigns[0].days),{old_end,end})
        self.assertNotIn(end,joined.campaigns[0].budget_days)
        self.assertEqual(joined.campaigns[0].budget_conflicts,[end])
        self.assertNotIn(START,joined.day_sha256)
        with self.assertRaises(ScopeError):
            merge_report(before,incoming.model_copy(update={"store_id":"OTHER"}))
