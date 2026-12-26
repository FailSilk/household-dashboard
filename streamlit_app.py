"""Authenticate before opening any connection to the private dashboard."""
import hashlib
import hmac
import json
import secrets
import time
from pathlib import Path

import jwt
import recipe_link
from github_store import GitStore, StorageError
from household import visible, save, restore
import streamlit as st
import streamlit.components.v1 as components

st.set_page_config(page_title="Household dashboard", layout="wide", initial_sidebar_state="collapsed")


remember = components.declare_component("browser_session", path=str(Path(__file__).parent / "session"))


def save_session(token):
    st.session_state.access_token = token
    st.session_state.browser_command = {"id": secrets.token_hex(12), "op": "store" if token else "clear"}
    st.session_state.pop("last_edit", None)
    st.session_state.pop("weekly_claim", None)
    st.session_state.pop("recipe_preview", None)


def verified_user(token, key, accounts):
    if not isinstance(token, str) or len(token) > 2048:
        return None
    try:
        claims = jwt.decode(token, key, algorithms=["HS256"], audience="household-dashboard",
                            options={"require": ["exp", "iat", "sub", "aud"]})
    except jwt.InvalidTokenError:
        return None
    return claims["sub"] if claims["sub"] in accounts else None


@st.cache_data(max_entries=16, show_spinner=False)
def load_blob(repository, sha, _repo):
    return _repo.blob(sha)


def authenticate():
    try:
        passwords = dict(st.secrets["accounts"])
        if not passwords or not all(isinstance(p, str) and 16 <= len(p.encode()) <= 72 for p in passwords.values()):
            raise ValueError("Incomplete configuration")
    except (KeyError, ValueError, FileNotFoundError):
        st.title("Sign In")
        st.info("Sign-in is temporarily unavailable.")
        st.stop()
    key = hashlib.sha256(b"household-dashboard/session/v2\0" + json.dumps(passwords, sort_keys=True).encode()).digest()
    cmd = st.session_state.get("browser_command", {"op": "read", "id": "initial"})
    token = st.session_state.get("access_token")
    reply = remember(command=cmd, token=token if cmd["op"] == "store" else None, key="session", default=None)
    if cmd["op"] == "read" and isinstance(reply, dict) and reply.get("id") == cmd["id"]:
        token = reply.get("token")
    viewer = verified_user(token, key, passwords)
    if viewer:
        st.session_state.access_token = token
        return viewer, key, tuple(passwords)
    with st.form("access", clear_on_submit=True):
        st.subheader("Household Sign-In")
        username = st.text_input("Username", autocomplete="username").strip().lower()
        password = st.text_input("Password", type="password", autocomplete="current-password")
        submitted = st.form_submit_button("Sign In")
    if submitted:
        matches = hmac.compare_digest(hashlib.sha256(password.encode()).digest(),
                                      hashlib.sha256(passwords.get(username, "").encode()).digest())
        if matches and username in passwords:
            now = int(time.time())
            save_session(jwt.encode({"sub": username, "aud": "household-dashboard", "iat": now,
                                     "exp": now + 30 * 86400}, key, algorithm="HS256"))
            st.rerun()
        time.sleep(0.4)
        st.error("Check your username and password and try again.")
    st.stop()


viewer, signing_key, accounts = authenticate()
st.markdown("""<style>[data-testid="stMainBlockContainer"]{max-width:1200px;padding:.3rem .5rem 0}
    @media print{[data-testid="stHeader"]{display:none}}</style>""", unsafe_allow_html=True)
view = components.declare_component("private_dashboard", path=str(Path(__file__).parent / "bridge"))


try:
    settings = st.secrets["github"]
    repo = GitStore(settings["repository"],settings["token"])
except (KeyError, TypeError, StorageError, FileNotFoundError):
    st.info("The private GitHub connection needs to be set up in Streamlit Secrets." if viewer=="planner"
            else "The dashboard is temporarily unavailable.")
    st.button("Sign Out", on_click=save_session, args=(None,))
    st.stop()


@st.fragment(run_every=15)
def dashboard():
    if verified_user(st.session_state.get("access_token"), signing_key, accounts) != viewer:
        st.rerun()
    try:
        index = repo.index()
        def read(path):
            return load_blob(repo.repository,index[path],repo)
        doc = read("state.json")
        state = visible(doc,viewer)
        release = read("app.json")
        weekly = read("weekly.json")
        latest = weekly["published"]
        data = release["data"]
        if latest:
            if latest["store"]["store_id"] != data["store"]["store_id"] or latest["store"]["source"] != "heb":
                raise ValueError("Wrong catalog")
            data["store"] = latest["store"]
            data["recipes"].extend(latest["recipes"])
        else:
            st.caption("No verified store prices yet. You can still plan dinners.")
        last = st.session_state.get("last_edit", {})
        catalog_id = latest["week"] if latest else "initial"
        preview = st.session_state.get("recipe_preview", {})
        edit = view(assets=release["assets"], data=data, state=state, version=doc["revision"],
                    recipePreview=preview, lookupEnabled=True, rejected=last.get("rejected",False),
                    ack=last.get("id"), conflict=last.get("conflict",False),
                    key=f"dashboard_{index['app.json']}_{catalog_id}", default=None)
        if edit and edit.get("op") == "recipeLookup":
            # A link preview is an explicit, transient read. Polling the same
            # widget id never requests the page again or writes to GitHub.
            request_id = edit.get("id")
            if isinstance(request_id, str) and 5 <= len(request_id) <= 100 and request_id != preview.get("id"):
                try:
                    card = recipe_link.lookup(edit.get("url"))
                except ValueError:
                    card = None
                st.session_state.recipe_preview = {"id": request_id, "recipe": card}
                st.rerun()
        elif edit and edit.get("id") != last.get("id"):
            st.session_state.pop("recipe_preview", None)
            result = save(repo,index["state.json"],doc,viewer,edit)
            st.session_state.last_edit = {"id":edit["id"],"conflict":result=="conflict","rejected":result=="rejected"}
            st.rerun()
        if last.get("rejected"):
            st.error("Your last change could not be saved. Your saved dashboard is open. You can try again.")
    except (StorageError, KeyError, ValueError, TypeError, AttributeError):
        st.warning("Waiting for the private GitHub files. Keep this page open while it reconnects.")


def backups():
    st.title("Household Backup")
    try:
        sha = repo.index()["state.json"]
        doc = repo.blob(sha)
        if doc["state"] is not None:
            st.download_button("Download Household Backup",json.dumps(doc["state"],ensure_ascii=False),
                               file_name="household.json",mime="application/json")
            st.caption("An existing household cannot be replaced from this screen.")
        elif doc["revision"] == 0:
            st.info("Optional. Import a household JSON export before the first save. Do not upload credentials.")
            file = st.file_uploader("Household JSON",type=["json"])
            if file and st.button("Import Saved Household"):
                if file.size > 7_000_000:
                    raise ValueError("Export too large")
                restore(repo,sha,doc,file.getvalue())
                st.rerun()
    except (StorageError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        st.warning("Unable to load or restore this household. Check the private connection and export format.")


if viewer == "planner" and st.query_params.get("weekly") == "1":
    from weekly_import import panel
    panel(repo,viewer)
elif viewer == "planner" and st.query_params.get("backup") == "1":
    backups()
else:
    dashboard()
st.button("Sign Out", on_click=save_session, args=(None,))
