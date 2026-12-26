"""Backwards compatibility for the weekly editor."""
import unittest
from copy import deepcopy

from household import saved_plan_changed, validate, save


class SevenDays(unittest.TestCase):
    def setUp(self):
        self.plan = {str(d): "recipe-" + str(d) for d in range(7)}
        self.week = {"phase": "draft", "plan": self.plan, "skipped": {}}
        self.state = {"schema": 1, "profile": {"extra": 3, "dinner": 4},
                      "weeks": {"2026-12-28": self.week}}

    def test_seven_and_skip_save(self):
        validate(self.state)
        self.plan["3"] = None
        self.week["skipped"]["3"] = True
        self.week["phase"] = "published"
        validate(self.state)
        from unittest.mock import Mock
        store = Mock()
        self.assertEqual("saved", save(store, "sha", {"state": None, "revision": 0, "edits": []}, "user",
                                      {"id": "edit-1", "state": self.state, "version": 0}))
        store.put.assert_called_once()
        old = deepcopy(self.state)
        self.week.update(phase="draft", reopened=True, approved={}, declines=[])
        self.assertFalse(saved_plan_changed(old, self.state))
        self.week["skipped"] = {}
        self.assertTrue(saved_plan_changed(old, self.state))

    def test_legacy(self):
        del self.plan["2"], self.plan["4"]
        self.week["phase"] = "locked"
        validate(self.state)
        self.assertFalse(saved_plan_changed(self.state, deepcopy(self.state)))
        self.plan["2"] = None
        with self.assertRaises(ValueError):
            validate(self.state)

    def test_invalid_skips_and_unresolved_days(self):
        for skips in ({"7": True}, {"3": True}, {"2": False}, []):
            self.week["skipped"] = skips
            with self.assertRaises(ValueError):
                validate(self.state)
        self.week["skipped"] = {}
        self.plan["2"] = None
        validate(self.state)
        self.week["phase"] = "locked"
        with self.assertRaises(ValueError):
            validate(self.state)
