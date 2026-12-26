"""Exercise the HTTPS import with local, in-memory responses only."""
import io
import json
import socket
import ssl
import time
import unittest
from unittest.mock import patch

import recipe_link as links

LINK = "https://cook.example/recipes/noodles"
RECIPE = {
    "@type": ["Thing", "Recipe"],
    "name": "Noodles &amp; <b>peas</b>",
    "recipeYield": ["4 servings", "4"],
    "prepTime": "PT10M",
    "cookTime": "PT1H12M30S",
    "recipeIngredient": ["1 lb noodles", "&frac12; cup frozen peas", "Salt to taste"],
    "recipeInstructions": [
        {"@type": "HowToSection", "name": "Noodles", "itemListElement": [
            {"@type": "HowToStep", "text": "Boil the <em>noodles</em>."},
            {"@type": "HowToStep", "text": "Add peas. <script>never()</script>"}]},
        "Toss.<br>Serve."
    ]
}


def html(record):
    return ('<script>ignored()</script><script type="application/ld+json">{invalid}</script>'
            '<script type="application/ld+json; charset=utf-8">' + json.dumps(record) + '</script>')


class RecipeLinkTests(unittest.TestCase):
    def setUp(self):
        self.dns = self.enterContext(patch("recipe_link.socket.getaddrinfo", return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443))]))
        self.sock = self.enterContext(patch("recipe_link.socket.socket"))
        self.raw = self.sock.return_value.__enter__.return_value
        self.ssl = self.enterContext(patch("recipe_link.ssl.create_default_context"))
        # Use real HTTPResponse parsing and only fake the transport.
        self.tls = self.ssl.return_value.wrap_socket.return_value.__enter__.return_value

    def response(self, data, code=200, kind="text/html", extra=""):
        raw = data.encode()
        return io.BytesIO((f"HTTP/1.1 {code} Test\r\nContent-Type: {kind}\r\n"
                           f"Content-Length: {len(raw)}\r\n{extra}\r\n").encode() + raw)

    def test_full_import_pins_address_and_returns_only_plain_recipe(self):
        # The literal end tag in a JSON string must also be escaped by the page author.
        page = html([{"@type": "Organization"}, {"@graph": [{"@type": "Recipe"}, RECIPE]}])
        page = page.replace("never()</script>", "never()<\\/script>")
        self.tls.makefile.return_value = self.response(page)
        result = links.lookup(LINK + "?campaign=ignored#recipe")
        self.assertEqual(result, dict(title="Noodles & peas", servings=4, active=10, total=83,
                                    ingredients=["1 lb noodles", "½ cup frozen peas", "Salt to taste"],
                                    steps=["Boil the noodles.", "Add peas.", "Toss.", "Serve."], url=LINK))
        self.dns.assert_called_once_with("cook.example.", 443, socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
        self.raw.connect.assert_called_once_with(("93.184.216.34", 443))
        self.ssl.return_value.wrap_socket.assert_called_once_with(self.raw, server_hostname="cook.example")
        request = self.tls.sendall.call_args.args[0]
        self.assertIn(b"GET /recipes/noodles HTTP/1.1", request)
        self.assertIn(b"Host: cook.example", request)
        for field in [b"Cookie:", b"Referer:", b"Authorization:", b"campaign", b"ignored"]:
            self.assertNotIn(field, request)

    def test_redirect_rechecks_address_and_drops_query(self):
        self.tls.makefile.side_effect = [
            self.response("", 301, extra="Location: https://www.cook.example/lunch?token=discard\r\n"),
            self.response("", 302, extra="Location: /soup/\r\n"),
            self.response(json.dumps(RECIPE), kind="application/ld+json"),
        ]
        self.assertEqual(links.lookup(LINK)["url"], "https://www.cook.example/soup/")
        self.assertEqual(self.dns.call_count, 3)
        self.assertEqual(self.raw.connect.call_count, 3)
        self.assertNotIn("token", str(self.tls.sendall.call_args_list))

    def test_no_automatic_fallback_or_unsafe_redirect(self):
        for target in ("https://another.example/a", "http://cook.example/a", "//127.0.0.1/", "//heb.com/"):
            with self.subTest(target=target):
                self.tls.makefile.return_value = self.response("", 302, extra="Location: " + target + "\r\n")
                self.raw.connect.reset_mock()
                with self.assertRaises(ValueError):
                    links.lookup(LINK)
                self.raw.connect.assert_called_once()
        self.tls.makefile.side_effect = [self.response("", 302, extra="Location: /loop\r\n") for _ in range(5)]
        self.raw.connect.reset_mock()
        with self.assertRaises(ValueError):
            links.lookup(LINK)
        self.assertEqual(self.raw.connect.call_count, links._REDIRECTS + 1)

    def test_invalid_urls_rejected_before_dns(self):
        for url in [None, {}, "", "http://cook.example/recipe", "file:///etc/", "https://localhost/",
                    "https://www.heb.com/recipe/1", "https://heb.com/", "https://cook.example:8443/",
                    "https://cook.example:443@private.example/", "https://127.0.0.1/", "https://[::1]/",
                    "https://x.internal/", "https://cook.example\\@other.example/x",
                    "https://cook.example//other.example/", "https://cook.example/a\nX-Fake: test",
                    "https://cook.example/" + "a"*2100]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                links.lookup(url)
        self.dns.assert_not_called()
        self.sock.assert_not_called()

    def test_private_mixed_and_rebound_dns_targets_rejected_before_connect(self):
        public = self.dns.return_value
        for addr in ["0.0.0.0", "127.0.0.1", "10.1.2.3", "169.254.169.254", "192.168.0.1",
                     "100.64.0.1", "168.63.129.16", "224.0.0.1", "255.255.255.255"]:
            self.dns.return_value = [*public, (socket.AF_INET, 1, 6, "", (addr, 443))]
            with self.subTest(addr=addr), self.assertRaises(ValueError):
                links.lookup(LINK)
        self.sock.assert_not_called()
        self.dns.side_effect = [public, [(socket.AF_INET, 1, 6, "", ("127.0.0.1", 443))]]
        self.tls.makefile.return_value = self.response("", 302, extra="Location: /lunch\r\n")
        with self.assertRaises(ValueError):
            links.lookup(LINK)
        self.raw.connect.assert_called_once()

    def test_errors_are_generic_and_bounded(self):
        for response in [self.response(html(RECIPE), code=403), self.response("Sign in"),
                         self.response(json.dumps(RECIPE), kind="text/plain"),
                         self.response("binary", extra="Content-Encoding: gzip\r\n"),
                         self.response("", code=302),
                         io.BytesIO(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 10\r\n\r\nx")]:
            self.tls.makefile.return_value = response
            with self.assertRaisesRegex(ValueError, "Paste the ingredients"):
                links.lookup(LINK)
        with patch.object(links, "_LIMIT", 20):
            for response in [self.response("a"*21), io.BytesIO(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n\r\n"+b"a"*21)]:
                self.tls.makefile.return_value = response
                with self.assertRaises(ValueError):
                    links.lookup(LINK)
        self.ssl.return_value.wrap_socket.side_effect = ssl.SSLError("private error")
        with self.assertRaises(ValueError) as error:
            links.lookup(LINK)
        self.assertNotIn("private error", str(error.exception))
        with self.assertRaises(TimeoutError):
            links._fetch(LINK, time.monotonic()-1)

    def test_preserves_units_and_leaves_ambiguous_yield_or_missing_time_for_review(self):
        data = dict(RECIPE, recipeYield="4–6 servings", recipeInstructions="<ol><li>Mix.</li><li>Serve.</li></ol>",
                    prepTime=None, totalTime="PT1H20M", recipeIngredient="1½ cups rice\nPepper as needed")
        preview = links._extract("text/html", html({"mainEntity": data}), LINK)
        self.assertIsNone(preview["servings"])
        self.assertIsNone(preview["active"])
        self.assertEqual(preview["total"], 80)
        self.assertEqual(preview["ingredients"], ["1½ cups rice", "Pepper as needed"])
        self.assertEqual(preview["steps"], ["Mix.", "Serve."])

    def test_never_returns_a_partial_recipe_when_a_line_is_unreadable(self):
        for key, value in (("recipeIngredient", ["1 cup rice", {"unknown": 1}]),
                           ("recipeInstructions", [{"@type": "HowToStep", "image": "photo"}]),
                           ("recipeIngredient", []), ("recipeInstructions", None), ("name", "")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                links._extract("application/ld+json", json.dumps(dict(RECIPE, **{key:value})), LINK)
