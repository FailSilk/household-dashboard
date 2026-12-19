"""A small, authenticated import screen. It has no menu or release writes."""
from datetime import datetime, timedelta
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


def status(db, week):
    # Never send the household state, recipe library or release body to this page.
    result = db.execute("""SELECT r.catalog#>>'{store,source}', r.catalog#>>'{store,store_id}',
            r.catalog#>>'{store,observed}', (SELECT count(*) FROM jsonb_object_keys(r.catalog#>'{store,products}')),
            jsonb_array_length(r.catalog#>'{store,offers}'),
            (r.catalog->'store')=(d.body::jsonb#>'{data,store}')
            FROM family_weekly_runs r LEFT JOIN dashboard_release d ON d.id=1
            WHERE r.week=%s AND r.source='heb'""", (week,)).fetchone()
    if result:
        source, store, observed, products, offers, live = result
        if (source, observed, live) != ("heb", (week-timedelta(days=2)).isoformat(), True) or not products or not store or not matching_id(store):
            return "Catalog verification failed", None
        return "Published", (store, observed, products, offers)
    row = db.execute("""SELECT backup_state FROM family_heb_visits WHERE week=%s""", (week,)).fetchone()
    if not row:
        return "No handoff", None
    return {"available":"Available", "collecting":"Collecting", "staged":"Staged"}.get(row[0],"Visit reserved"), None


def claim(db, week):
    if week != saturday():
        raise ValueError("Week changed")
    row = db.execute("""UPDATE family_heb_visits SET backup_state='collecting'
        WHERE week=%s AND backup_state='available'
        AND NOT EXISTS (SELECT 1 FROM family_weekly_runs WHERE week=%s AND source='heb')
        RETURNING observations->'bindings'""", (week, week)).fetchone()
    if not row:
        return None
    # Validate inside the transaction, so an invalid mapping cancels the claim.
    pin_map(row[0])
    return row[0]


def stage(db, week, bindings, payload):
    if week != saturday() or len(payload.encode()) > 4_000_000:
        raise ValueError("Wrong week or size")
    raw = json.loads(payload)
    validate(raw, week, bindings)
    return db.execute("""UPDATE family_heb_visits SET observations=%s::jsonb, backup_state='staged'
        WHERE week=%s AND backup_state='collecting' AND observations->'bindings'=%s::jsonb
        AND NOT EXISTS (SELECT 1 FROM family_weekly_runs WHERE week=%s AND source='heb')
        RETURNING week""", (json.dumps(raw,allow_nan=False), week, json.dumps(bindings), week)).fetchone() is not None


def panel(connect, viewer):
    if viewer != "planner":
        return
    import psycopg
    import streamlit as st
    st.title("Saturday Refresh")
    try:
        week = saturday()
    except ValueError:
        st.info("Weekly imports are available on Saturday only.")
        return
    st.caption(f"Week of {week} · Central time")
    try:
        with connect() as db:
            state, details = status(db, week)
        st.subheader(state)
        if details:
            store, observed, count, offers = details
            st.success(f"Store {store} · Observed {observed} · {count} products · {offers} offers")
        if state == "Available" and st.button("Claim Available Handoff"):
            with connect() as db:
                pins = claim(db, week)
            if pins:
                st.session_state.weekly_claim = (viewer, week, pins)
            st.rerun()
        active = st.session_state.get("weekly_claim")
        if state == "Collecting" and active and active[:2] == (viewer, week):
            pins = active[2]
            st.success(f"Claim confirmed for {week} · {len(pins)} pinned products")
            with st.expander("Pinned Products"):
                st.code(json.dumps({k:[p["url"],p["pack_label"]] for k,p in pins.items()}), language=None)
            with st.form("stage_week"):
                payload = st.text_area("Verified observations (JSON)", height=175, max_chars=4000000)
                submit = st.form_submit_button("Stage Verified Observations")
            if submit:
                with connect() as db:
                    accepted = stage(db, week, pins, payload)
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
    except psycopg.Error:
        st.warning("Weekly storage is unavailable. No new collection should start.")
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError, OverflowError):
        st.error("Import rejected. Check the date, store, pinned products and observation format.")
