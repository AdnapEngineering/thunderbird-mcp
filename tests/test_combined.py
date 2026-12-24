"""Tests what only shows when the features work together, on a made-up profile."""

import unittest

import thunderbird_mcp as server
from fake_profile import ProfileTest, message
from thunderbird_mcp.text import html_to_text


class CombinedTest(ProfileTest):
    def setUp(self):
        super().setUp()
        self.without_live_state()

    def test_body_search_finds_a_phrase_with_a_link_in_it(self):
        page = '<p>Click <a href="https://shop.example/pay">here</a> to pay</p>'
        self.write_folder("INBOX", message("bill", body=page, content_type="text/html"))
        for needle in ("click here to pay", "shop.example/pay"):  # as it reads, and as get_message shows it
            self.assertEqual(len(server.search_messages(body=needle)["messages"]), 1, needle)

    def test_invisible_characters_are_removed_everywhere(self):
        odd = {"from": "Sh\u200bop <news@example.com>", "to": "m\u200be <me@example.org>"}
        odd |= {"message_id": "<1@x>", "list_unsubscribe": "<https://a.test/u>"}
        self.write_folder("INBOX", message("a\u200bb", **odd))
        [found] = server.search_messages()["messages"]
        [in_thread] = server.get_thread(found["id"])["messages"]
        [sender] = server.get_unsubscribe_links(["news@example.com"])["senders"]
        for shown in (found, in_thread, sender["message"], server.get_message(found["id"])["headers"]):
            self.assertNotIn("\u200b", str(shown.values()))
            self.assertNotIn("\\u200b", str(shown.values()))

    def test_impossible_dates_do_not_break_search(self):
        dates = ("Fri, 31 Dec 9999 23:59:59 -1200", "Mon, 01 Jan 1900 00:00:00 +0000")
        self.write_folder("INBOX", message("fine"), *(message(f"odd{i}", date=d) for i, d in enumerate(dates)))
        found = server.search_messages()["messages"]
        self.assertEqual({m["subject"] for m in found}, {"fine", "odd0", "odd1"})
        self.assertEqual({m["date"][:10] for m in found}, {"2026-12-07"})  # when it arrived, from the file

    def test_unknown_character_set_can_still_be_read(self):
        self.write_folder("INBOX", message("odd", body="hello", content_type="text/plain; charset=no-such-set"))
        [found] = server.search_messages(body="hello")["messages"]
        self.assertIn("hello", server.get_message(found["id"])["body"])

    def test_text_hidden_from_outlook_only_is_shown(self):
        self.assertEqual(html_to_text('<p style="mso-hide:all">Everyone else sees this</p>'), "Everyone else sees this")


if __name__ == "__main__":
    unittest.main()
