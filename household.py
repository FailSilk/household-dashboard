"""Validation and optimistic writes for the single shared household."""
from copy import deepcopy
from datetime import date
import json

from github_store import Conflict, StorageError


LEGACY_DAYS = {"0", "1", "3", "5", "6"}
ALL_DAYS = {str(day) for day in range(7)}


def validate(state):
    if not isinstance(state,dict) or state.get("schema") != 1 or not isinstance(state.get("weeks"),dict):
        raise ValueError("Expected a household export")
    profile = state["profile"]
    if profile["extra"] not in (2,3) or profile["dinner"] not in range(2,9):
        raise ValueError("Invalid portions")
    for key, week in state["weeks"].items():
        if date.fromisoformat(key).weekday() != 0 or not isinstance(week["plan"], dict) or set(week["plan"]) not in (LEGACY_DAYS, ALL_DAYS):
            raise ValueError("Invalid dinner week")
        skips = week.get("skipped", {})
        if not isinstance(skips, dict) or any(
            d not in week["plan"] or flag is not True or week["plan"][d] is not None
            or week.get("approved", {}).get(d) for d, flag in skips.items()
        ):
            raise ValueError("Invalid skipped day")
        if (set(week["plan"]) == ALL_DAYS and week.get("phase") in ("locked", "published")
                and any(not meal and d not in skips for d, meal in week["plan"].items())):
            raise ValueError("Unresolved dinner")
        if any(v not in (2,3) for v in week.get("extra",{}).values()):
            raise ValueError("Invalid leftovers")
    json.dumps(state, allow_nan=False)


def visible(doc, viewer):
    if doc["schema"] != 1 or type(doc["revision"]) != int:
        raise StorageError("Invalid household file")
    state = deepcopy(doc["state"])
    if state is not None:
        validate(state)
        profile = state["profile"]
        profile["giftSeen"] = bool(profile.pop("giftSeenBy",{}).get(viewer))
    return state


def saved_plan_changed(prior, incoming):
    for key, old in prior.get("weeks",{}).items():
        if key not in incoming["weeks"]:
            return True
        if old.get("phase") not in ("locked","published") and not old.get("published"):
            continue
        new = incoming["weeks"][key]
        if new["plan"] != old["plan"] or new.get("skipped", {}) != old.get("skipped", {}):
            return True
        if new.get("phase") not in ("locked","published"):
            if not (new.get("phase") == "draft" and new.get("reopened") is True
                    and new.get("published") is None and new.get("approved")=={} and new.get("declines")==[]):
                return True
    return False


def save(repo, sha, doc, viewer, edit):
    key = edit["id"]
    if not isinstance(key,str) or not 5 <= len(key) <= 100 or type(edit["version"]) != int:
        return "rejected"
    if key in doc["edits"]:
        return "already-saved"
    if doc["revision"] != edit["version"]:
        return "conflict"
    state = deepcopy(edit["state"])
    try:
        validate(state)
        prior = doc["state"] or {}
        if saved_plan_changed(prior, state):
            return "conflict"
        profile = state["profile"]
        profile["giftSeenBy"] = {**prior.get("profile",{}).get("giftSeenBy",{}),
                                 viewer:profile.get("giftSeen") is True}
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return "rejected"
    new = {"schema":1, "revision":doc["revision"]+1, "state":state, "edits":[*doc["edits"][-255:],key]}
    try:
        repo.put("state.json",sha,new)
    except Conflict:
        return "conflict"
    return "saved"


def restore(repo, sha, doc, raw):
    if doc.get("revision") != 0 or doc.get("state") is not None:
        raise ValueError("Restore is only available before the first save")
    item = json.loads(raw)
    if isinstance(item,list) and len(item)==1:
        item = item[0]
    if not isinstance(item,dict):
        raise ValueError("Expected a household document")
    state = item.get("body",item.get("state",item))
    if isinstance(state,str):
        state=json.loads(state)
    validate(state)
    if set(state) - {"schema","profile","weeks"}:
        raise ValueError("Unexpected export fields")
    repo.put("state.json",sha,{"schema":1,"revision":1,"state":state,"edits":[]})
