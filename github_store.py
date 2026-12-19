"""Private GitHub branch. Each write must name the file version it replaces."""
import base64
import json
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, HTTPRedirectHandler, build_opener

BRANCH = "household-data"
FILES = ("state.json", "weekly.json", "app.json")


class StorageError(Exception):
    pass


class Conflict(StorageError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def encoded(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


class GitStore:
    def __init__(self, repository, token):
        if not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+", repository) or not token:
            raise StorageError("Check the GitHub connection")
        self.repository = repository
        self._token = token
        self._client = build_opener(NoRedirect())
        self._private = False

    def _request(self, path, body=None):
        headers = {"Authorization": "Bearer " + self._token, "Accept": "application/vnd.github+json",
                   "User-Agent": "Household-Streamlit", "Content-Type": "application/json"}
        req = Request("https://api.github.com/repos/" + self.repository + path,
                      headers=headers, method="GET" if body is None else "PUT",
                      data=encoded(body) if body is not None else None)
        try:
            with self._client.open(req, timeout=25) as response:
                return json.load(response)
        except HTTPError as exc:
            if body is not None and exc.code in (409, 422):
                raise Conflict("Changed by another session") from None
            raise StorageError(f"GitHub returned HTTP {exc.code}") from None
        except (ValueError, OSError, URLError):
            raise StorageError("GitHub connection unavailable") from None

    def index(self):
        if self._request("").get("private") is not True:
            raise StorageError("Only private repositories are supported")
        self._private = True
        tree = self._request("/git/trees/" + BRANCH)
        files = {entry["path"]:entry["sha"] for entry in tree["tree"]
                 if entry["type"] == "blob" and entry["path"] in FILES}
        if tree.get("truncated") or not {"state.json", "weekly.json"} <= files.keys():
            raise StorageError("Incomplete data branch")
        return files

    def blob(self, sha):
        if not self._private or not re.fullmatch("[a-f0-9]{40}", sha):
            raise StorageError("Unexpected revision")
        result = self._request("/git/blobs/" + sha)
        if result["sha"] != sha or result["encoding"] != "base64":
            raise StorageError("Invalid blob")
        return json.loads(base64.b64decode(result["content"]))

    def put(self, path, prior, document):
        if not self._private or path not in FILES or (not prior and path != "app.json"):
            raise StorageError("Missing expected version")
        data = encoded(document)
        if len(data) > 8_000_000:
            raise StorageError("Document too large")
        body = {"message":"Update " + path, "branch":BRANCH,
                "content":base64.b64encode(data).decode("ascii")}
        if prior:
            body["sha"] = prior
        return self._request("/contents/" + path, body)["content"]["sha"]
