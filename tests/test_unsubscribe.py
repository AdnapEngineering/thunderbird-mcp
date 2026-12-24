"""Tests reading unsubscribe links from stored mail, on a made-up profile.

Run: uv run python -m unittest discover tests
"""

import socket
import unittest
from unittest import mock

import thunderbird_mcp as server
from fake_profile import ProfileTest, message, store
from thunderbird_mcp import bridge, unsubscribe

ONE_CLICK = "List-Unsubscribe=One-Click"
WEB = "https://shop.example/u?id=1"


def parse(*values, post=None):
    headers = "".join(f"List-Unsubscribe: {v}\n" for v in values)
    if post is not None:
        headers += f"List-Unsubscribe-Post: {post}\n"
    return unsubscribe.parse(f"From: a@b.example\n{headers}\nbody\n".encode())


def urls(*values):
    return [link["url"] for link in parse(*values)[0]]


class ParseTest(unittest.TestCase):
    def test_several_targets_with_their_hosts(self):
        links, one_click, left_out = parse(f"<mailto:u@Lists.example?subject=stop%20it>, <{WEB}>")
        self.assertEqual(
            links,
            [{"url": "mailto:u@Lists.example?subject=stop%20it", "host": "lists.example"},
             {"url": WEB, "host": "shop.example"}],
        )
        self.assertEqual((one_click, left_out), (False, 0))

    def test_one_click_needs_https_and_the_matching_header(self):
        for value, post, expected in (
            (f"<{WEB}>", ONE_CLICK, True),
            (f"<{WEB}>", " list-unsubscribe=one-click ", True),
            (f"<{WEB}>", None, False),
            (f"<{WEB}>", "yes", False),
            (f"<{WEB}>", ONE_CLICK + "&x=1", False),
            ("<mailto:u@shop.example>", ONE_CLICK, False),
            ("<http://shop.example/u>", ONE_CLICK, False),
        ):
            with self.subTest(value=value, post=post):
                self.assertIs(parse(value, post=post)[1], expected)

    def test_folded_headers(self):
        self.assertEqual(urls(f"<{WEB}>,\n <mailto:u@shop.example>"), [WEB, "mailto:u@shop.example"])
        self.assertEqual(urls("\n <https://shop.example/\n\tu?id=1>"), [WEB])
        self.assertEqual(urls(f"{WEB},\n mailto:u@shop.example"), [WEB, "mailto:u@shop.example"])

    def test_encoded_words(self):
        self.assertEqual(
            urls("=?us-ascii?Q?=3Chttps=3A//shop.example/u=3F?=\n =?us-ascii?Q?id=3D1=3E=2C?= <mailto:u@shop.example>"),
            [WEB, "mailto:u@shop.example"],
        )
        self.assertEqual(urls("<=?utf-8?B?aHR0cHM6Ly9zaG9wLmV4YW1wbGUvdT9pZD0x?=>"), [WEB])
        # A line break hidden in an encoded word is not a folded header.
        self.assertEqual(urls("=?utf-8?Q?=3Chttps://shop.example/=0A_u=3E?="), [])

    def test_without_angle_brackets(self):
        self.assertEqual(urls(WEB), [WEB])
        self.assertEqual(urls(f"{WEB}, mailto:u@shop.example"), [WEB, "mailto:u@shop.example"])
        self.assertEqual(urls(f"{WEB}&tags=a,b"), [f"{WEB}&tags=a,b"])

    def test_missing_and_broken_headers(self):
        self.assertEqual(parse(), ([], False, 0))
        for value in ("", "<>", ",", "< >"):
            self.assertEqual(parse(value), ([], False, 0), value)
        for value in ("click here", "=?nope?Q?abc?=", "=?utf-8?B?a?=", "<https://>", "<mailto:>", "<https://[::1/u>"):
            self.assertEqual(parse(value), ([], False, 1), value)
        self.assertEqual(urls(f"<{WEB}"), [WEB])
        self.assertEqual(urls(f"<{WEB}>", "<mailto:u@shop.example>"), [WEB, "mailto:u@shop.example"])
        self.assertEqual(unsubscribe.parse(b"\xff\x00 not a message"), ([], False, 0))

    def test_unsafe_targets_are_left_out_and_counted(self):
        for bad in (
            "http://shop.example/u",
            "javascript:alert(1)",
            "data:text/html,hi",
            "file:///etc/passwd",
            "//shop.example/u",
            "https:shop.example/u",
            "https:///shop.example/u",
            "https://user:pw@shop.example/u",
            "https://shop.example@evil.example/u",
            "https://shop.example\\@evil.example/u",
            "https://shop.example\\.evil.example/u",
            "https://shop.example/a b",
            "https://shop.example/a\tb",
            "https://shop.example/a\x07b",
            "https://shop.example/a\u200bb",
            "https://shop.example/a\u202eb",
            "https://sh\u043ep.example/u",  # Cyrillic o
            "https://sh%6fp.example/u",
            "https://shop.example:port/u",
            "https://192.168.1.1/reboot",
            "https://0x7f.1/",
            "https://router/reboot",
            "https://shop.example/" + "x" * 5000,
            "mailto:nobody",
            "mailto:a@b.example,c@d.example",
            "mailto:a%0Ab@shop.example",
            "mailto:u@shop.example?bcc=boss@work.example",
            "mailto:u@shop.example?subject=a%0D%0ABcc:%20x@y.example",
            "mailto:u@shop.example?subject=a%E2%80%8Bb",
        ):
            with self.subTest(bad=bad[:60]):
                self.assertEqual(parse(f"<{bad}>"), ([], False, 1))
                links, _, left_out = parse(f"<{bad}>, <{WEB}>")
                self.assertEqual(([link["url"] for link in links], left_out), ([WEB], 1))

    def test_a_flood_of_targets_is_cut_short(self):
        links, _, left_out = parse(", ".join(f"<https://h{i}.example/>" for i in range(50)))
        self.assertEqual((len(links), left_out), (unsubscribe.MAX_LINKS, 50 - unsubscribe.MAX_LINKS))
        for flood in ("<", " ", ",", "=?a?q?x ", "https:", "<\n "):
            for size in (unsubscribe.MAX_HEADER - 10, 10**5):
                self.assertEqual(parse(flood * (size // len(flood)))[0], [])


class LinksTest(ProfileTest):
    """The tool. Any use of the network, or of Thunderbird itself, fails the test."""

    def setUp(self):
        super().setUp()
        self.without_live_state()
        patch = mock.patch.object(socket, "socket", side_effect=AssertionError("nothing may be opened"))
        patch.start()
        self.addCleanup(patch.stop)

    def links(self, *senders, **args):
        return server.get_unsubscribe_links(list(senders), **args)["senders"]

    def test_newest_message_with_a_usable_link(self):
        self.write_folder(
            "INBOX",
            message("old", minute=1, list_unsubscribe="<https://shop.example/old>"),
            message("new", minute=2, list_unsubscribe=f"<{WEB}>", list_unsubscribe_post=ONE_CLICK),
            message("receipt", minute=3),
            message("odd", minute=4, list_unsubscribe="<http://shop.example/u>"),
        )
        [found] = self.links("News@Example.com ")
        self.assertEqual(found["sender"], "news@example.com")
        self.assertEqual(found["account"], "me@example.org")
        self.assertEqual(found["links"], [{"url": WEB, "host": "shop.example"}])
        self.assertIs(found["one_click"], True)
        self.assertNotIn("note", found)
        newest = server.search_messages(subject="new")["messages"][0]
        self.assertEqual(found["message"], {k: newest[k] for k in ("id", "date", "subject", "folder")})

    def test_only_the_exact_address(self):
        def mail(name, sender):
            return message(name, list_unsubscribe=f"<https://{name}.example/>", **{"from": sender})

        self.write_folder(
            "INBOX",
            mail("longer", "bad.news@example.com"),
            mail("suffix", "news@example.com.evil.example"),
            mail("name", '"news@example.com" <x@evil.example>'),
            mail("wildcard", "first_last@example.com"),
        )
        for sender in ("news@example.com", "first%last@example.com", "firstxlast@example.com"):
            [found] = self.links(sender)
            self.assertEqual(found["links"], [])
            self.assertIn("No mail from this address", found["note"])
        self.assertEqual(self.links("FIRST_last@example.com")[0]["links"][0]["host"], "wildcard.example")

    def test_says_when_there_is_none(self):
        self.write_folder(
            "INBOX",
            message("a", **{"from": "none@x.example"}),
            message("b", list_unsubscribe="<http://x.example>, <javascript:x>", **{"from": "bad@x.example"}),
            message("c", list_unsubscribe=f"<http://x.example>, <{WEB}>", **{"from": "mixed@x.example"}),
        )
        none, bad, mixed = self.links("none@x.example", "bad@x.example", "mixed@x.example")
        self.assertEqual(none["links"], [])
        self.assertIn("No unsubscribe header", none["note"])
        self.assertEqual(bad["links"], [])
        self.assertIn("2 targets were left out", bad["note"])
        self.assertEqual(mixed["links"], [{"url": WEB, "host": "shop.example"}])
        self.assertIn("1 target was left out", mixed["note"])
        self.assertNotIn("http://", str([bad, mixed]))

    def test_each_account_has_its_own_link(self):
        # A link stops mail to one address only, so the other account needs its own.
        other = self.mail.parent / "imap.other.example"
        other.mkdir()
        with open(self.mail.parents[1] / "prefs.js", "a") as f:
            f.write('user_pref("mail.server.server2.directory-rel", "[ProfD]ImapMail/imap.other.example");\n')
            f.write('user_pref("mail.server.server2.name", "me@other.example");\n')
        self.write_folder("INBOX", message("a", minute=1, list_unsubscribe="<https://shop.example/a>"))
        self.write_folder("../imap.other.example/INBOX", message("b", list_unsubscribe="<https://shop.example/b>"))
        found = {f["account"]: f["links"][0]["url"] for f in self.links("news@example.com")}
        both = {"me@example.org": "https://shop.example/a", "me@other.example": "https://shop.example/b"}
        self.assertEqual(found, both)
        [one] = self.links("news@example.com", account="other")
        self.assertEqual(one["account"], "me@other.example")
        with self.assertRaisesRegex(ValueError, "No account matches"):
            self.links("news@example.com", account="nobody")

    def test_looks_at_the_newest_messages_only_and_counts_copies_once(self):
        old = message("old", list_unsubscribe=f"<{WEB}>")
        plain = [message(f"m{i}", minute=i) for i in range(1, unsubscribe.NEWEST)]
        self.write_folder("INBOX", old, *plain)
        self.write_folder("All Mail", old, *plain)
        self.assertEqual(self.links("news@example.com")[0]["message"]["subject"], "old")
        self.write_folder("INBOX", old, *plain, message("one more", minute=50))
        self.assertIn(f"newest {unsubscribe.NEWEST} messages", self.links("news@example.com")[0]["note"])

    def test_deleted_messages_are_skipped(self):
        self.write_folder("INBOX", message("a", list_unsubscribe=f"<{WEB}>", x_mozilla_status="0008"))
        self.assertIn("No mail from this address", self.links("news@example.com")[0]["note"])

    def test_messages_that_cannot_be_read(self):
        self.write_folder("INBOX", message("a", list_unsubscribe=f"<{WEB}>"))
        with mock.patch.object(store.Store, "raw", side_effect=KeyError("moved")):
            self.assertIn("could not be read", self.links("news@example.com")[0]["note"])

    def test_bad_senders(self):
        for bad in ([], [""], ["example.com"], ["@example.com"], ["Shop <news@example.com>"]):
            with self.assertRaises(ValueError):
                self.links(*bad)

    def test_links_are_not_written_down(self):
        self.write_folder("INBOX", message("a", list_unsubscribe=f"<{WEB}>"))
        self.links("news@example.com")
        written = b"".join(p.read_bytes() for p in store.CACHE_DIR.iterdir())
        self.assertIn(b"news@example.com", written)
        self.assertNotIn(b"shop.example", written)


class PreviewTest(ProfileTest):
    def preview(self, *senders, subjects=("a",), **args):
        live = [
            {"id": i, "headerMessageId": f"{s}@example.com", "date": "2026-12-07", "from": "Shop <news@example.com>",
             "address": "news@example.com", "subject": s, "account": "me@example.org", "folder": "/INBOX"}
            for i, s in enumerate(subjects)
        ]
        with mock.patch.object(bridge, "call", return_value={"total": len(live), "messages": live}):
            return server.preview_trash(list(senders), **args)

    def test_adds_links_for_senders_in_the_preview(self):
        self.write_folder("INBOX", message("a", list_unsubscribe=f"<{WEB}>"))
        found = self.preview("News@example.com", "nothing@example.com")
        self.assertEqual([m["subject"] for m in found["messages"]], ["a"])
        self.assertEqual(found["unsubscribe"], server.get_unsubscribe_links(["news@example.com"]))

    def test_nothing_to_look_up(self):
        self.assertNotIn("unsubscribe", self.preview("news@example.com", subjects=()))

    def test_preview_works_when_the_lookup_fails(self):
        for problem in (RuntimeError(WEB), OSError(WEB), store.sqlite3.OperationalError(WEB)):
            with mock.patch.object(unsubscribe, "find", side_effect=problem):
                found = self.preview("news@example.com")
            self.assertEqual(found["count"], 1)
            self.assertIn(found["preview_id"], bridge._previews)
            self.assertIn("could not be looked up", found["unsubscribe"]["note"])
            self.assertNotIn(WEB, str(found))
        with mock.patch.object(server, "store", side_effect=RuntimeError("no profile")):
            self.assertIn("preview_id", self.preview("news@example.com"))


if __name__ == "__main__":
    unittest.main()
