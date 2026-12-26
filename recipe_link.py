"""Read a single public recipe page into a temporary, editable preview.

Only a signed-in user's explicit import should call lookup. No cookies, API
keys, household data or external services are used. Pages are never executed.
"""
from concurrent.futures import ThreadPoolExecutor
import http.client
from html.parser import HTMLParser
import ipaddress
import json
import re
import socket
import ssl
import threading
import time
from urllib.parse import quote, urljoin, urlsplit

_LIMIT = 3 * 1024 * 1024
_SECONDS = 10
_REDIRECTS = 3
# Bound DNS work and caller latency even if a resolver or server stalls.
_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="recipe")
_SLOTS = threading.BoundedSemaphore(2)
_ERROR = "Could not read a public recipe. Paste the ingredients and directions instead."


def _address(url):
    if not isinstance(url, str) or not 1 <= len(url) <= 2048 or re.search(r"[\s\\\x00-\x1f\x7f]", url):
        raise ValueError()
    # Keep tracking and access parameters out of URL caches and requests.
    parts = urlsplit(url.partition("#")[0].partition("?")[0])
    host = parts.hostname or ""
    if (parts.scheme != "https" or parts.netloc.lower() not in (host, host + ":443")
            or len(host) > 253 or not re.fullmatch(
                r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host)
            or host.endswith((".localhost", ".internal", ".local", ".arpa", ".onion", ".lan"))
            or host == "heb.com" or host.endswith(".heb.com")):
        raise ValueError()
    path = quote(parts.path or "/", safe="/%:;=@!$&'()*+,-._~")
    if path.startswith("//") or len(path) + len(host) + 8 > 2048:
        raise ValueError()
    return host, path


def _public_ip(host):
    # Pin an IPv4 address. No literal IP hosts, proxies, DNS suffix searches,
    # IPv6 transition mechanisms or re-resolution at connection time.
    answers = socket.getaddrinfo(host + ".", 443, socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
    if not answers:
        raise ValueError()
    addresses = [ipaddress.IPv4Address(a[4][0]) for a in answers]
    if any(not ip.is_global or ip.is_multicast or ip.is_reserved or str(ip) == "168.63.129.16"
           for ip in addresses):
        raise ValueError()
    return str(addresses[0])


def _remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError()
    return seconds


def _download(host, path, deadline):
    ip = _public_ip(host)
    # Keep the original host for SNI, certificate verification and Host.
    context = ssl.create_default_context()
    connection = http.client.HTTPSConnection(host, timeout=_remaining(deadline), context=context)
    connection.auto_open = False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as raw:
        raw.settimeout(_remaining(deadline))
        raw.connect((ip, 443))
        raw.settimeout(_remaining(deadline))
        with context.wrap_socket(raw, server_hostname=host) as tls:
            tls.settimeout(_remaining(deadline))
            connection.sock = tls
            connection.request("GET", path, headers={
                "Accept": "text/html, application/xhtml+xml, application/ld+json",
                "Accept-Encoding": "identity", "Connection": "close", "User-Agent": "RecipePreview/1.0",
            })
            with connection.getresponse() as response:
                if response.status in (301, 302, 303, 307, 308):
                    return response.getheader("Location") or "", None
                kind = response.headers.get_content_type()
                if (response.status != 200 or kind not in ("text/html", "application/xhtml+xml", "application/ld+json")
                        or response.getheader("Content-Encoding", "identity").lower() != "identity"
                        or (response.length is not None and response.length > _LIMIT)):
                    raise ValueError()
                content = bytearray()
                while len(content) <= _LIMIT:
                    _remaining(deadline)
                    block = response.read1(min(65536, _LIMIT + 1 - len(content)))
                    if not block:
                        break
                    content.extend(block)
                if len(content) > _LIMIT or not content or response.length:
                    raise ValueError()
                return kind, content.decode("utf-8-sig", errors="replace")


class _Scripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.active = False
        self.documents = []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            kind = (dict(attrs).get("type") or "").split(";", 1)[0].strip().lower()
            self.active = kind == "application/ld+json"

    def handle_data(self, data):
        if self.active:
            self.documents.append(data)

    def handle_endtag(self, tag):
        if tag == "script":
            self.active = False


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.chunks = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "iframe"):
            self.hidden += 1
        elif tag in ("br", "p", "li", "div"):
            self.chunks.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "iframe") and self.hidden:
            self.hidden -= 1
        elif tag in ("p", "li", "div"):
            self.chunks.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.chunks.append(data)


def _lines(value):
    if isinstance(value, list):
        return [line for v in value for line in _lines(v)]
    if isinstance(value, dict):
        value = value.get("itemListElement") or value.get("text") or value.get("@value")
        if not value:
            raise ValueError()
        return _lines(value)
    if not isinstance(value, str):
        raise ValueError()
    parser = _Text()
    parser.feed(value)
    parser.close()
    return [" ".join(line.split()) for line in "".join(parser.chunks).splitlines() if line.strip()]


def _recipes(value):
    if isinstance(value, list):
        for child in value:
            yield from _recipes(child)
    elif isinstance(value, dict):
        types = value.get("@type", [])
        for kind in types if isinstance(types, list) else [types]:
            if kind in ("Recipe", "https://schema.org/Recipe", "http://schema.org/Recipe", "schema:Recipe"):
                yield value
                break
        for child in value.values():
            if isinstance(child, (dict, list)):
                yield from _recipes(child)


def _servings(value):
    choices = value if isinstance(value, list) else [value]
    for entry in choices:
        match = re.fullmatch(r"(?:serves?\s+)?(\d{1,3})(?:\s+(?:servings?|portions?|people))?",
                             str(entry).strip(), re.I)
        if match and int(match[1]):
            return int(match[1])
    return None


def _minutes(value):
    if type(value) is int and value > 0:
        return value
    duration = re.fullmatch(r"P(?:(\d{1,3})D)?T(?:(\d{1,4})H)?(?:(\d{1,5})M)?(?:(\d{1,3})S)?",
                            str(value).strip(), re.I)
    if duration:
        d, h, m, s = (int(part or 0) for part in duration.groups())
        return (1440*d + 60*h + m + (s+59)//60) or None
    return None


def _extract(kind, body, url):
    if kind == "application/ld+json":
        documents = [body]
    else:
        html = _Scripts()
        html.feed(body)
        html.close()
        documents = html.documents
    for document in documents:
        try:
            data = json.loads(document.strip().lstrip("\ufeff"))
        except (ValueError, RecursionError):
            continue
        for recipe in _recipes(data):
            try:
                title = " ".join(_lines(recipe.get("name", "")))
                ingredients = _lines(recipe.get("recipeIngredient") or recipe.get("ingredients"))
                steps = _lines(recipe.get("recipeInstructions"))
            except (ValueError, RecursionError):
                continue
            if not title or not ingredients or not steps:
                continue
            active = _minutes(recipe.get("prepTime"))
            cook = _minutes(recipe.get("cookTime"))
            total = _minutes(recipe.get("totalTime"))
            if total is None and active is not None and cook is not None:
                total = active + cook
            result = dict(title=title, servings=_servings(recipe.get("recipeYield")),
                          active=active, total=total, ingredients=ingredients, steps=steps, url=url)
            # UI limits are narrower. Reject oversized data without silently dropping lines.
            if len(json.dumps(result, ensure_ascii=False).encode()) > 128_000:
                raise ValueError()
            return result
    raise ValueError()


def _fetch(url, deadline):
    host, path = _address(url)
    origin = host.removeprefix("www.")
    for hop in range(_REDIRECTS + 1):
        _remaining(deadline)
        source = "https://" + host + path
        kind, body = _download(host, path, deadline)
        if body is not None:
            return _extract(kind, body, source)
        if not kind or hop == _REDIRECTS:
            raise ValueError()
        host, path = _address(urljoin(source, kind))
        if host.removeprefix("www.") != origin:
            raise ValueError()
    raise ValueError()


def lookup(url):
    """Return plain fields for editing. Neither the page nor preview is persisted."""
    if not _SLOTS.acquire(blocking=False):
        raise ValueError(_ERROR)
    try:
        worker = _POOL.submit(_fetch, url, time.monotonic() + _SECONDS)
    except RuntimeError:
        _SLOTS.release()
        raise ValueError(_ERROR) from None
    worker.add_done_callback(lambda _: _SLOTS.release())
    try:
        return worker.result(timeout=_SECONDS)
    except Exception:
        worker.cancel()
        raise ValueError(_ERROR) from None
