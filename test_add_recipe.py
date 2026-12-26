"""Exercise the real versioned save with disposable data."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock

from household import save, visible, validate


class AddRecipeTests(TestCase):
    def setUp(self):
        self.card = dict(id="family-123456", title="Skillet supper", protein="chicken", url="",
                         active=15, total=30, servings=4, ingredients=["2 cups peas"], steps=["Heat the peas."])
        self.state = dict(schema=1, profile=dict(extra=3, dinner=4, giftSeenBy={"a": True, "b": False}),
                          weeks={"2027-01-04":dict(phase="locked",plan={str(d):"a" for d in range(7)})})
        self.doc = dict(schema=1, revision=3, edits=[], state=self.state)
        self.edit = dict(op="addRecipe", id="change-01", recipe=self.card, version=3)
        self.repo = Mock()

    def send(self, **changes):
        return save(self.repo,"sha",self.doc,"b",{**self.edit,**changes})

    def test_library_only_and_duplicate_protection(self):
        self.assertEqual(self.send(state={"weeks":{}}),"saved")
        self.doc = self.repo.put.call_args.args[2]
        self.assertEqual(self.doc["state"], dict(self.state,personalRecipes=[self.card]))
        self.assertEqual(visible(self.doc,"a")["personalRecipes"],[self.card])
        self.assertEqual(self.send(),"already-saved")
        self.assertEqual(self.send(id="change-02"),"conflict")
        self.assertEqual(self.send(id="change-02",version=4),"rejected")
        self.assertEqual(self.send(id="change-03",version=4,op="edit",state=self.state),"conflict")
        self.repo.put.assert_called_once()

    def test_first_edit(self):
        self.doc["state"] = None
        self.assertEqual(self.send(initial=dict(self.state,weeks={})),"saved")
        self.assertEqual(self.repo.put.call_args.args[2]["state"]["weeks"],{})

    def test_incomplete_or_untrusted_fields(self):
        for change in [dict(id="unsafe"),dict(url="javascript:example"),dict(ingredients=[]),dict(servings=0),
                       dict(steps=[" "]),dict(active=60),dict(protein="bad"),dict(sku="shelf"),
                       dict(url="https://example.org/dinner?token=sample")]:
            self.assertEqual(self.send(recipe={**self.card,**change}),"rejected")
        self.repo.put.assert_not_called()
        validate(dict(self.state,personalRecipes=[dict(self.card,active=None,total=None,
                                                       url="https://www.example.org/dinner")]))
