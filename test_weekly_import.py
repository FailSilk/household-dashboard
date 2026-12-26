from datetime import date
import json
import unittest
from unittest.mock import Mock, patch

from weekly_import import status, claim, stage, panel, validate
from github_store import Conflict
from household import save, visible, restore

WEEK=date(2027,1,4)
URL="https://www.heb.com/product-detail/test-example/123"
PINS={"item":{"url":URL,"pack_label":"1 lb"}}
STORE={"store":"Test store","channel":"In-store"}
ITEM={**STORE,"url":URL,"title":"Example","hero":"1 lb $1.00 each","location":"","struck":[]}
RAW={**STORE,"store_id":999,"observed":"2027-01-02","publication":"Dec 30 - Jan 5",
     "index_count":0,"ad_labels":[],"ad_count":0,"coupons":[],"recipes":[],"products":{"item":ITEM}}
DOC={"schema":1,"state":None,"revision":0,"edits":[]}
STATE={"schema":1,"weeks":{},"profile":{"extra":3,"dinner":4,"giftSeen":True}}
EDIT={"id":"edit-first","version":0,"state":STATE}


class Repo:
    def __init__(self):
        self.data={"weekly.json":{"schema":1,"status":"available","week":WEEK.isoformat(),
                                  "bindings":PINS,"published":None},"state.json":DOC}
        self.version=0

    def index(self):
        return {key:(self.version,key) for key in self.data}

    def blob(self,sha):
        return self.data[sha[1]]

    def put(self,key,sha,value):
        if self.index()[key]!=sha:
            raise Conflict
        self.version+=1
        self.data[key]=value
        return self.index()[key]


class Tests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("weekly_import.saturday",return_value=WEEK))
        self.enterContext(patch("weekly_import.matching_store",side_effect=lambda n,name:n==999 and name=="Test store"))
        self.repo=Repo()

    def test_signed_in_owner_only(self):
        repo=Mock()
        panel(repo,"other")
        repo.index.assert_not_called()

    def test_completed_visits_require_complete_coverage_for_success(self):
        row=self.repo.data["weekly.json"]
        store={**RAW,"source":"heb","offers":[]}
        row.update(status="published",published={"week":WEEK.isoformat(),"store":store})
        with patch("weekly_import.matching_id",side_effect=lambda n:n==999):
            for expected,label in ((None,"Catalog verification failed"), (0,"Catalog verification failed"),
                                   (True,"Catalog verification failed"), (2,"Partial catalog"), (1,"Published")):
                row["published"]["expected"]=expected
                state,details=status(row,WEEK)
                self.assertEqual(state,label)
                self.assertIsNone(claim(self.repo,WEEK))
                if label in ("Published","Partial catalog"):
                    self.assertEqual(details,(999,"2027-01-02",1,expected,0))
                else:
                    self.assertIsNone(details)
            store["observed"]="2026-12-26"
            self.assertEqual(status(row,WEEK),("Catalog verification failed",None))
            row["published"]=None
            self.assertEqual(status(row,WEEK),("Catalog verification failed",None))
        self.assertEqual(self.repo.version,0)

    def test_seven_dinners_independent_of_price_coverage(self):
        row=self.repo.data["weekly.json"]
        plan={"slots":7,"dinners":7,"pending":7,"priced":0}
        store={**RAW,"source":"heb","offers":[],"flyer_version":4,"products":{},
               "recipe_review":{"check":{"planned":plan},"gaps":[]}}
        row.update(status="published",published={"week":WEEK.isoformat(),"store":store,"expected":4})
        with patch("weekly_import.matching_id",side_effect=lambda n:n==999):
            self.assertEqual(status(row,WEEK)[0],"Published")
            plan["dinners"]=6
            self.assertEqual(status(row,WEEK)[0],"Partial menu")
            self.assertIsNone(claim(self.repo,WEEK))

    def test_claim_and_stage_once(self):
        sha,bindings=claim(self.repo,WEEK)
        self.assertIsNone(claim(self.repo,WEEK))
        self.assertFalse(stage(self.repo,WEEK,"other",bindings,json.dumps(RAW)))
        self.assertTrue(stage(self.repo,WEEK,sha,bindings,json.dumps(RAW)))
        self.assertFalse(stage(self.repo,WEEK,sha,bindings,json.dumps(RAW)))
        self.assertEqual(status(self.repo.data["weekly.json"],WEEK)[0],"Staged")
        self.assertEqual(self.repo.data["state.json"],DOC)

    def test_cannot_claim_another_week_or_reserved_visit(self):
        self.assertIsNone(claim(self.repo,date(2026,12,21)))
        for name in ("unverified","reserved","collecting","staged","published"):
            self.repo.data["weekly.json"]["status"]=name
            self.assertIsNone(claim(self.repo,WEEK))

    def test_invalid_data(self):
        validate(RAW,WEEK,PINS)
        for bad in ({"store_id":1},{"observed":"2026-12-12"},{"channel":"Delivery"},{"ad_count":4},
                    {"products":{}},{"products":{"item":{**ITEM,"url":URL+"4"}}},
                    {"products":{"item":{**ITEM,"store":"Other"}}}):
            with self.assertRaises(ValueError):
                validate({**RAW,**bad},WEEK,PINS)

    def test_optimistic_writes_and_per_person_gift(self):
        sha=self.repo.index()["state.json"]
        self.assertEqual(save(self.repo,sha,DOC,"a",EDIT),"saved")
        self.assertEqual(save(self.repo,sha,DOC,"b",{**EDIT,"id":"edit-other"}),"conflict")
        new=self.repo.data["state.json"]
        self.assertEqual(save(self.repo,sha,new,"a",EDIT),"already-saved")
        self.assertTrue(visible(new,"a")["profile"]["giftSeen"])
        self.assertFalse(visible(new,"b")["profile"]["giftSeen"])

    def test_import_only_before_first_save(self):
        sha=self.repo.index()["state.json"]
        restore(self.repo,sha,DOC,json.dumps([{"body":json.dumps(STATE)}]))
        self.assertEqual(self.repo.data["state.json"]["state"],STATE)
        with self.assertRaises(ValueError):
            restore(self.repo,sha,self.repo.data["state.json"],json.dumps(STATE))

    def test_locked_plan(self):
        week={"plan":{day:"dinner" for day in "01356"},"phase":"locked"}
        prior={**DOC,"state":{**STATE,"weeks":{"2027-01-04":week}}}
        self.assertEqual(save(self.repo,None,prior,"a",EDIT),"conflict")
        self.assertEqual(save(self.repo,None,DOC,"a",{**EDIT,"state":{}}),"rejected")
