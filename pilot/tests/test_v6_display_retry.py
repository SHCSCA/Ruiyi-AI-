from datetime import datetime,timedelta,timezone,date
from unittest import TestCase
from unittest.mock import MagicMock,patch
import v6_data_routes as routes

CLOCK=datetime(2026,12,21,1,30,tzinfo=timezone.utc)
CTX=dict(stage="preview",release_kind="focus",store_id="GOTONOVO-US",release_id=1000000106,
         first=date(2025,12,16),last=date(2026,12,19),closed_through=date(2026,12,18),
         effective_day=date(2026,12,14),scope_id="c"*64,legacy_release_id=564,
         product_received_at=CLOCK-timedelta(hours=40),published=CLOCK-timedelta(hours=40)+timedelta(seconds=4),
         sid=1,batches={date(2026,12,19):"f"*64})

class RetryWindow(TestCase):
    def test_archived_and_current_versions_do_not_expose_an_unrelated_mcp_window(self):
        db=MagicMock()
        until=CLOCK+timedelta(minutes=20)
        with patch.object(routes.focus,'active',return_value=True):
            for row in ((until,),None,(CLOCK,),(CLOCK-timedelta(minutes=1),),('private',)):
                db.execute.return_value.fetchone.side_effect=[(CLOCK,[]),("lingxing_openapi",),row]
                notice=routes.public(routes.store_data(db,CTX))
                self.assertNotIn("provider_retry_at",notice)
                self.assertEqual(notice["stores"][0]["release_id"],1000000106)
                self.assertEqual(notice["stores"][0]["product_provider"],"openapi")
            db.execute.return_value.fetchone.side_effect=[(CLOCK,[]),("lingxing_mcp",),RuntimeError('private')]
            result=routes.store_data(db,CTX)
            self.assertNotIn('provider_retry_at',result)
            self.assertEqual(result["stores"][0]["product_provider"],"mcp")

            self.assertFalse(any("mcp_rate_window" in c.args[0] for c in db.execute.call_args_list))

    def test_outside_trial_does_not_read_rate_control(self):
        db=MagicMock()
        db.execute.return_value.fetchone.return_value=(CLOCK,[])
        with patch.object(routes.focus,'active',return_value=False):
            data=routes.store_data(db,dict(CTX,release_kind="legacy"))
            self.assertNotIn("provider_retry_at",data)
        self.assertEqual(db.execute.call_count,1)
