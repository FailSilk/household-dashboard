"""A small, authenticated import screen. It has no menu or release writes."""
from datetime import datetime, timedelta
from github_store import StorageError
import hashlib
import json
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo


def saturday():
    today = datetime.now(ZoneInfo("America/Chicago")).date()
    if today.weekday() != 5:
        raise ValueError("Outside the Saturday window")
    return today + timedelta(days=2)


def product_id(link):
    url = urlsplit(link)
    if (url.scheme != "https" or url.netloc != "www.heb.com" or
            not re.fullmatch(r"/product-detail/[^/]+/[0-9]+", url.path)):
        raise ValueError("Invalid product link")
    return url.path.split("/")[-1]


def pin_map(bindings):
    if not isinstance(bindings, dict) or not bindings:
        raise ValueError("No catalog pins")
    ids = {name: product_id(row["url"]) for name, row in bindings.items()}
    if len(ids) != len(set(ids.values())) or not all(row.get("pack_label") for row in bindings.values()):
        raise ValueError("Invalid pins")
    return ids


def matching_id(number):
    return hashlib.sha256(str(number).encode()).hexdigest() == "90b0ce469fbd8e30a2862bb24d562dc641c534a9b43c7c33c25cfaefe25e5e47"


def matching_store(number, name):
    # The deployment is public. Keep the location out of its source and tests.
    label = f"{number}/{name}".encode()
    return hashlib.sha256(label).hexdigest() == "b341dbd8bbb541bbecc7fa12bb89c83bddb4bca5b32531067b69eb90bd962a4f"


def validate(raw, week, bindings):
    expected = pin_map(bindings)
    if (raw["observed"] != (week-timedelta(days=2)).isoformat() or type(raw["store_id"]) is not int
            or not matching_store(raw["store_id"],raw["store"]) or raw["channel"].casefold() not in ("in-store", "in-store at")
            or not raw["publication"] or not isinstance(raw["ad_labels"], list)
            or type(raw["ad_count"]) is not int or raw["ad_count"] != len(raw["ad_labels"])
            or type(raw["index_count"]) is not int or raw["index_count"] < 0
            or not isinstance(raw["coupons"], list) or not isinstance(raw["recipes"], list)
            or len(raw["recipes"]) > 24 or not isinstance(raw["products"], dict) or not raw["products"]):
        raise ValueError("Incomplete snapshot")
    for name, record in raw["products"].items():
        if (product_id(record["url"]) != expected.get(name) or record["store"] != raw["store"]
                or record["channel"] != raw["channel"] or not record["title"] or not record["hero"]
                or not isinstance(record["location"], str) or not isinstance(record["struck"], list)):
            raise ValueError("Product mismatch")
    for coupon in raw["coupons"]:
        if (coupon["store"] != raw["store"] or coupon["channel"] != raw["channel"] or
                not coupon["terms"] or not coupon["title"] or not isinstance(coupon["events"], list)
                or not re.fullmatch(r"https://www\.heb\.com/digital-coupon/coupon-detail/(?:[^/?]+/)?[0-9]+",coupon["url"])):
            raise ValueError("Coupon mismatch")


def current(repo):
    sha=repo.index()["weekly.json"]
    row=repo.blob(sha)
    if row["schema"]!=1:
        raise ValueError("Invalid ledger")
    return sha,row


def status(row, week):
    published=row["published"]
    if published and published["week"]==week.isoformat():
        store=published["store"]
        expected=published.get("expected")
        count=len(store["products"])
        if (store["source"]!="heb" or not matching_id(store["store_id"]) or (not count and store.get("flyer_version") != 4)
                or not isinstance(store["products"],dict) or not isinstance(store["offers"],list)
                or type(expected) is not int or count>expected
                or store["observed"]!=(week-timedelta(days=2)).isoformat()
                or row["week"]!=published["week"] or row["status"]!="published"):
            return "Catalog verification failed",None
        state="Published" if count==expected else "Partial catalog"
        if store.get("flyer_version") == 4:
            review = store.get("recipe_review", {})
            plan = review.get("check", {}).get("planned", {})
            if plan.get("slots") == 7:
                state = "Published" if plan.get("dinners") == 7 and not review.get("gaps") else "Partial menu"
        return state,(store["store_id"],store["observed"],count,expected,len(store["offers"]))
    if row["week"]!=week.isoformat():
        return "No handoff",None
    if row["status"]=="published":
        return "Catalog verification failed",None
    return {"available":"Available","collecting":"Collecting","staged":"Staged",
            "unverified":"Prior visit unverified. A repeat visit is blocked."}.get(row["status"],"Visit reserved"),None


def claim(repo, week):
    sha,row=current(repo)
    if week!=saturday() or status(row,week)[0]!="Available":
        return None
    pin_map(row["bindings"])
    saved=repo.put("weekly.json",sha,{**row,"status":"collecting"})
    if repo.blob(saved)!={**row,"status":"collecting"}:
        raise StorageError("Claim unconfirmed")
    return saved,row["bindings"]


def stage(repo,week,claim_sha,bindings,payload):
    sha,row=current(repo)
    if (week!=saturday() or sha!=claim_sha or status(row,week)[0]!="Collecting"
            or row.get("bindings")!=bindings or len(payload.encode())>4_000_000):
        return False
    raw=json.loads(payload)
    validate(raw,week,bindings)
    if set(raw) - {"store_id","store","channel","observed","publication","ad_labels","ad_count",
                    "index_count","coupons","recipes","products"}:
        raise ValueError("Unexpected fields")
    staged={"schema":1,"week":row["week"],"status":"staged","observations":raw,"published":row["published"]}
    saved=repo.put("weekly.json",sha,staged)
    return repo.blob(saved)==staged


def panel(repo, viewer):
    if viewer != "planner":
        return
    import streamlit as st
    st.title("Saturday Refresh")
    try:
        week = saturday()
    except ValueError:
        st.info("Weekly imports are available on Saturday only.")
        return
    st.caption(f"Week of {week} · Central time")
    try:
        state, details = status(current(repo)[1], week)
        st.subheader(state)
        if details:
            store, observed, count, expected, offers = details
            show = st.success if state == "Published" else st.warning
            show(f"Store {store} · Observed {observed} · {count}/{expected} products · {offers} offers")
        if state == "Partial menu":
            st.info("Review the dinner suggestions and open days. Do not repeat this week's visit.")
        if state == "Partial catalog":
            st.info("Some prices are unavailable. Recipes and lists can still be used. Do not repeat this week's visit.")
        if state == "Catalog verification failed":
            st.error("Check the weekly job before using this catalog. Do not repeat the visit.")
        if state == "Available" and st.button("Claim Available Handoff"):
            receipt = claim(repo,week)
            if receipt:
                st.session_state.weekly_claim = (viewer,week,*receipt)
            st.rerun()
        active = st.session_state.get("weekly_claim")
        if state == "Collecting" and active and active[:2] == (viewer, week):
            claim_sha, pins = active[2:]
            st.success(f"Claim confirmed for {week} · {len(pins)} pinned products")
            with st.expander("Pinned Products"):
                st.code(json.dumps({k:[p["url"],p["pack_label"]] for k,p in pins.items()}), language=None)
            with st.form("stage_week"):
                payload = st.text_area("Verified observations (JSON)", height=175, max_chars=4000000)
                submit = st.form_submit_button("Stage Verified Observations")
            if submit:
                accepted = stage(repo, week, claim_sha, pins, payload)
                if accepted:
                    st.session_state.pop("weekly_claim", None)
                    st.rerun()
                else:
                    st.warning("No changes saved. Check the current status.")
        elif state == "Collecting":
            st.warning("Already claimed. Only the original session can submit observations.")
        if state == "Staged":
            st.info("Waiting for the weekly worker to verify the catalog.")
        st.button("Refresh Status")
    except StorageError:
        st.warning("Weekly storage is unavailable. No new collection should start.")
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError, OverflowError):
        st.error("Import rejected. Check the date, store, pinned products and observation format.")
