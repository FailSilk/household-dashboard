import json
from datetime import date
import unittest
from unittest.mock import Mock, patch

from weekly_import import status, claim, stage, panel, validate


MONDAY = date(2026, 12, 21)
URL = "https://www.heb.com/product-detail/test-example/123"
PINS = {"item":{"url":URL,"pack_label":"1 lb"}}
STORE = {"store":"Test store", "channel":"In-store"}
ITEM = {**STORE, "url":URL, "title":"Example", "hero":"1 lb $1.00 each", "location":"", "struck":[]}
RAW = {**STORE, "store_id":999, "observed":"2026-12-19", "publication":"Dec 16 - Dec 22",
       "index_count":0,"ad_labels":[],"ad_count":0, "coupons":[],"recipes":[],"products":{"item":ITEM}}


class Tests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("weekly_import.matching_id", side_effect=lambda value: str(value) == "999"))
        self.enterContext(patch("weekly_import.matching_store", side_effect=lambda n, name: n == 999 and name == "Test store"))

    def test_unauthorized_viewer_never_connects(self):
        connect=Mock()
        panel(connect,"another")
        connect.assert_not_called()

    def test_status_is_read_only(self):
        db=Mock()
        db.execute.return_value.fetchone.side_effect=[
            ("heb","999","2026-12-19",1,0,True),
            ("heb","999","2026-12-19",1,0,False),
            None, None, None, (None,), None, ("available",), None, ("collecting",), None, ("staged",)]
        for state in ("Published","Catalog verification failed","No handoff","Visit reserved","Available","Collecting","Staged"):
            self.assertEqual(status(db, MONDAY)[0],state)
        for call in db.execute.call_args_list:
            self.assertTrue(call.args[0].startswith("SELECT"))

    @patch("weekly_import.saturday",return_value=MONDAY)
    def test_claim_and_stage_require_guarded_returned_rows(self, _):
        db=Mock()
        db.execute.return_value.fetchone.side_effect=[(PINS,),None,(MONDAY,),None]
        self.assertEqual(claim(db,MONDAY),PINS)
        self.assertIsNone(claim(db,MONDAY))
        sql, args=db.execute.call_args.args
        self.assertIn("backup_state='available'", sql)
        self.assertIn("NOT EXISTS",sql)
        self.assertEqual(args,(MONDAY,MONDAY))
        payload=json.dumps({**RAW,"products":{"item":{**ITEM,"title":"baker's item $demo$"}}})
        self.assertTrue(stage(db,MONDAY,PINS,payload))
        self.assertFalse(stage(db,MONDAY,PINS,payload))
        sql, args=db.execute.call_args.args
        self.assertIn("backup_state='collecting'",sql)
        self.assertIn("NOT EXISTS",sql)
        self.assertNotIn("baker",sql)
        self.assertEqual(json.loads(args[0]),json.loads(payload))

    def test_reject_untrusted_data(self):
        validate(RAW,MONDAY,PINS)
        for bad in ({"store_id":1},{"observed":"2026-12-12"},{"channel":"Delivery"},{"ad_count":4},
                    {"products":{}},{"products":{"item":{**ITEM,"url":URL+"4"}}},
                    {"products":{"item":{**ITEM,"store":"Other"}}}):
            with self.assertRaises(ValueError):
                validate({**RAW,**bad},MONDAY,PINS)

    @patch("weekly_import.saturday",return_value=date(2026,12,28))
    def test_week_rollover_never_writes(self,_):
        db=Mock()
        with self.assertRaises(ValueError):
            claim(db,MONDAY)
        with self.assertRaises(ValueError):
            stage(db,MONDAY,PINS,json.dumps(RAW))
        db.execute.assert_not_called()
