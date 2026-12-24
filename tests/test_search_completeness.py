"""Tests that a search or message cut short says so, and that body matches are in the text a reader sees."""

import base64
import itertools
import re
import unittest
from unittest import mock

import thunderbird_mcp as server
from fake_profile import ProfileTest, message, store


def subjects(found):
    return [m["subject"] for m in found["messages"]]


def before_in(found):
    """The value for `before` that the note suggests."""
    return re.search(r'before="([^"]+)"', found["note"])[1]


class LimitTest(ProfileTest):
    def setUp(self):
        super().setUp()
        self.without_live_state()

    def test_says_when_more_matched_than_the_limit(self):
        self.write_folder("INBOX", *(message(f"m{i}", minute=i) for i in range(5)))
        found = server.search_messages(limit=2)
        self.assertEqual(subjects(found), ["m4", "m3"])
        self.assertEqual((found["has_more"], found["truncated"]), (True, False))
        self.assertIn("limit", found["note"])
        self.assertEqual(subjects(server.search_messages(before=before_in(found))), ["m2", "m1", "m0"])

    def test_complete_result_has_no_note(self):
        self.write_folder("INBOX", message("a"), message("b", minute=1))
        self.write_folder("All Mail", message("a"), message("b", minute=1))  # copies don't count as more
        found = server.search_messages(limit=2)
        self.assertEqual(subjects(found), ["b", "a"])
        self.assertEqual((found["has_more"], found["truncated"]), (False, False))
        self.assertNotIn("note", found)

    def test_unknown_folder_is_not_just_an_empty_result(self):
        self.write_folder("INBOX", message("a"))
        found = server.search_messages(folder="Imbox")
        self.assertEqual(found["messages"], [])
        self.assertIn("list_accounts", found["note"])


class OutOfTimeTest(ProfileTest):
    def setUp(self):
        super().setUp()
        # Each look at the clock takes a second, so a budget of n seconds reads about n messages.
        patch = mock.patch.object(store, "time", mock.Mock(monotonic=mock.Mock(side_effect=itertools.count())))
        patch.start()
        self.addCleanup(patch.stop)

    def budget(self, seconds):
        return mock.patch.object(store, "BODY_SECONDS", seconds)

    def test_unfinished_body_search_says_so_and_can_be_continued(self):
        self.write_folder("INBOX", message("old", body="needle"), *(message(f"m{i}", minute=i) for i in range(1, 30)))
        with self.budget(10):
            found = server.search_messages(body="needle")
            self.assertEqual((found["messages"], found["has_more"], found["truncated"]), ([], False, True))
            self.assertIn("not checked", found["note"])
            for _ in range(5):
                if not found["truncated"]:
                    break
                found = server.search_messages(body="needle", before=before_in(found))
        self.assertEqual((subjects(found), found["truncated"]), (["old"], False))

    def test_no_message_is_skipped_between_two_searches(self):
        # All in one minute: the note must be exact to the second.
        dates = [f"Mon, 07 Dec 2026 10:00:{s:02d} +0000" for s in range(20)]
        self.write_folder("INBOX", *(message(f"m{s}", body="needle", date=d) for s, d in enumerate(dates)))
        with self.budget(7):
            found = server.search_messages(body="needle")
            got = subjects(found)
            while found["truncated"]:
                found = server.search_messages(body="needle", before=before_in(found))
                got += subjects(found)
        self.assertEqual(list(dict.fromkeys(got)), [f"m{s}" for s in reversed(range(20))])

    def test_full_list_does_not_use_the_whole_budget(self):
        self.write_folder("INBOX", *(message(f"m{i}", minute=i, body=f"text {i}") for i in range(30)))
        with self.budget(1000), mock.patch.object(store, "_body_matches", wraps=store._body_matches) as read:
            found = server.search_messages(body="text 29", limit=1)
        self.assertEqual((subjects(found), found["has_more"], found["truncated"]), (["m29"], False, True))
        self.assertLess(read.call_count, 5)

    def test_says_when_a_message_could_not_be_read(self):
        self.write_folder("INBOX", message("a", body="needle"))
        with mock.patch.object(store, "body_text", side_effect=LookupError("unknown encoding")):
            found = server.search_messages(body="needle")
        self.assertEqual(found["messages"], [])
        self.assertIn("1 message(s) could not be read", found["note"])

    def test_copies_are_read_once(self):
        mail = [message(f"m{i}", minute=i) for i in range(5)]
        for folder in ("INBOX", "All Mail", "Important"):
            self.write_folder(folder, *mail)
        with mock.patch.object(store, "_body_matches", wraps=store._body_matches) as read:
            self.assertFalse(server.search_messages(body="needle")["truncated"])
        self.assertEqual(read.call_count, 5)

    def test_different_messages_with_the_same_message_id_are_all_read(self):
        self.write_folder("INBOX", message("a", body="code 111", message_id="<x>"))
        self.write_folder("Sent", message("a", body="longer code 222", message_id="<x>"))
        self.write_folder("Shop", message("a", body="code 333", message_id="<x>", minute=1))
        for code in ("111", "222", "333"):
            self.assertEqual(subjects(server.search_messages(body=code)), ["a"])


class WildcardTest(ProfileTest):
    def test_wildcards_are_plain_text(self):
        self.write_folder("INBOX", message("first_last"), message("firstXlast"), message("50% off"), message("50 off"))
        self.write_folder("Sent", message("a\\b"))
        for text, expected in (("first_last", "first_last"), ("50% o", "50% off"), ("A\\B", "a\\b")):
            self.assertEqual(subjects(server.search_messages(subject=text)), [expected])
            self.assertEqual(subjects(server.search_messages(query=text)), [expected])
        self.assertEqual(subjects(server.search_messages(sender="%")), [])


class BodyMatchTest(ProfileTest):
    def assertFinds(self, needle, expected=True, **mail):
        self.write_folder("INBOX", message("subj", **mail))
        self.assertEqual(subjects(server.search_messages(body=needle)), ["subj"] if expected else [], needle)

    def test_headers_and_undecoded_parts_are_not_the_body(self):
        page = '<head><style>.red{}</style></head><p id="wide">Hi<!-- secret --> <a href="https://x.test/track">there'
        self.assertFinds("news@example.com", False)
        self.assertFinds("plain", False)
        for needle in (".red", "wide", "secret", "track"):
            self.assertFinds(needle, False, body=page, content_type="text/html")
        self.assertFinds("hi there", body=page, content_type="text/html")
        encoded = base64.b64encode(b"hello there").decode()
        self.assertFinds(encoded[:6], False, body=encoded, content_transfer_encoding="base64")
        self.assertFinds("hello", body=encoded, content_transfer_encoding="base64")

    def test_finds_text_as_it_reads(self):
        page = {"content_type": "text/html; charset=utf-8"}
        self.assertFinds("caf\u00c9", body="Un caf\u00e9")
        self.assertFinds("at&t", body="<p>AT&amp;T</p>", **page)
        self.assertFinds("very big sale", body="<p>very <b>big</b>\n   sale</p>", **page)
        self.assertFinds("wrapped over a line", body="this is wrapped\nover a line")
        self.assertFinds("see you from monday", body="see you\n>From monday")  # as an mbox file stores "From " lines
        self.assertFinds("nowhere", False, body="no where")


class LongBodyTest(ProfileTest):
    def read(self, body, **args):
        self.write_folder("INBOX", message("long", body=body))
        return server.get_message(server.search_messages()["messages"][0]["id"], **args)

    def part(self, msg):
        """The text between the untrusted markers."""
        return re.fullmatch(r"<<untrusted [^>]+>>\n(.*)\n<<end of [^>]+>>", msg["body"], re.S)[1]

    def test_long_body_is_read_in_parts(self):
        text = "".join(f"line {i} \n" for i in range(50)).strip()
        msg = self.read(text, max_chars=100)
        parts = [self.part(msg)]
        while msg.get("body_truncated"):
            msg = self.read(text, max_chars=100, body_offset=msg["next_body_offset"])
            parts.append(self.part(msg))
        self.assertEqual("".join(parts), text)
        self.assertNotIn("next_body_offset", msg)

    def test_whole_body_is_not_marked_as_cut(self):
        msg = self.read("x" * 100, max_chars=100)
        self.assertEqual(self.part(msg), "x" * 100)
        self.assertNotIn("body_truncated", msg)

    def test_offset_past_the_end_is_empty(self):
        msg = self.read("short", body_offset=99)
        self.assertEqual(msg["body"], "")
        self.assertNotIn("body_truncated", msg)


if __name__ == "__main__":
    unittest.main()
