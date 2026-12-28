import json
import unittest

from story_memory import Access, BudgetExceeded, Memory, Options, StalePlan, Story
from story_memory.retrieval import paragraphs

SMALL = Options(keep_first=False, recent=1, stride=1, local_hits=0)


def book():
    s = Story(opening="OPENING_NOT_FOR_READER")
    s = s.append("ACTION_1", "allow-a\r\nallow-b\n\nallow-c").mark(1, Access.ALLOW)
    s = s.append("ACTION_2", "UNDECIDED")
    s = s.append("ACTION_3", "PRIVATE").mark(3, Access.PRIVATE)
    s = s.append("STICKY_INPUT", "REPLY_WITH_PRIVATE_INPUT", private_input=True).mark(4, Access.ALLOW)
    return s.append("ACTION_5", "CURRENT_SCENE", state="VARIABLES")


class ReaderTests(unittest.TestCase):
    def test_only_requested_text_crosses_reader_boundary(self):
        seen = []
        memory = Memory(lambda prompt: seen.append(prompt) or "1:2", options=SMALL)
        story = book()
        plan = memory.prepare(story.ask("NOW", share=True), rules="WORLD_RULES")
        self.assertEqual(len(seen), 1)
        packet = json.loads(seen[0])
        self.assertEqual(packet["action"], "NOW")
        self.assertEqual(packet["context"], [])
        self.assertEqual([v["turn"] for v in packet["archive"]], [1])
        for needle in (
            "OPENING_NOT_FOR_READER", "WORLD_RULES", "VARIABLES", "ACTION_", "PRIVATE",
            "STICKY_INPUT", "UNDECIDED", "CURRENT_SCENE", story.branch,
        ):
            self.assertNotIn(needle, seen[0])
        writer = "".join(m.content for m in plan.messages)
        for needle in ("allow-b\n\n", "PRIVATE", "STICKY_INPUT", "CURRENT_SCENE", "NOW", "WORLD_RULES"):
            self.assertEqual(writer.count(needle), 1)
        self.assertNotIn("allow-a", writer)
        self.assertNotIn("REPLY_WITH_PRIVATE_INPUT", writer)
        self.assertNotIn("PRIVATE", repr(plan))
        self.assertNotIn("STICKY_INPUT", repr(story))
        self.assertNotIn("allow-b", repr(plan.messages))

    def test_no_reader_without_one_time_permission(self):
        memory = Memory(lambda _: self.fail("unapproved external call"), options=SMALL)
        story = book()
        for request in (story.ask("local"), story.ask("private", share=True, private=True)):
            plan = memory.prepare(request)
            self.assertEqual(plan.reader_calls, 0)
        pending = story.mark(1, Access.PENDING)
        self.assertEqual(memory.prepare(pending.ask("ok", share=True)).reader_calls, 0)

    def test_private_recent_turn_included_exactly_once(self):
        s = book().mark(5, Access.PRIVATE, private_input=True)
        plan = Memory(lambda _: "[]", options=SMALL).prepare(s.ask("now", share=True))
        for val in ("ACTION_5", "CURRENT_SCENE"):
            self.assertEqual(sum(m.content == val for m in plan.messages), 1)

    def test_approved_recent_turn_can_only_supply_context(self):
        seen = []
        reader = Memory(lambda prompt: seen.append(prompt) or "5:1\n1:2", options=SMALL)
        plan = reader.prepare(book().mark(5, Access.ALLOW).ask("now", share=True))
        self.assertIn("CURRENT_SCENE", seen[0])
        self.assertNotIn("ACTION_5", seen[0])
        self.assertEqual(plan.ignored_lines, 1)
        self.assertEqual(sum(m.content == "CURRENT_SCENE" for m in plan.messages), 1)

    def test_mixed_commentary_duplicate_ranges_and_unknown_locations(self):
        output = "\n".join([
            "我建议另写一个结局", "1:2-3", "1:1-2", "1:1-2", "1:3-2",
            "2:1", "3:1", "999:1", "1:0", "1:1-100", "1:1; advise", "1:" + "9" * 5000,
        ])
        story = book()
        memory = Memory(lambda _: output, options=SMALL)
        plan = memory.prepare(story.ask("now", share=True))
        found = [m.content for src, m in zip(plan.sources, plan.messages) if src.kind == "reader"]
        self.assertEqual(found, [story.turns[0].reply])
        self.assertEqual(plan.ignored_lines, 9)
        self.assertNotIn("结局", "".join(m.content for m in plan.messages))
        self.assertEqual(memory.prepare(story.ask("now", share=True)).reader_calls, 1)

    def test_non_adjacent_intervals_are_not_glued(self):
        plan = Memory(lambda _: "1:3\n1:1", options=SMALL).prepare(book().ask("now", share=True))
        self.assertEqual(
            [m.content for src, m in zip(plan.sources, plan.messages) if src.kind == "reader"],
            ["allow-a\r\n", "allow-c"],
        )

    def test_blank_lines_and_line_endings_survive(self):
        source = "\n  \r\n第一行 \r\n\r\n第二行\n第三行"
        self.assertEqual(len(paragraphs(source)), 3)
        self.assertEqual("".join(paragraphs(source)), source)

    def test_cross_page_reference_is_rejected(self):
        story = Story()
        for i in range(1, 6):
            story = story.append("go", f"turn-{i} " + ("x" * 130)).mark(i, Access.ALLOW)
        seen = []

        def reader(prompt):
            seen.append(prompt)
            page = json.loads(prompt)
            self.assertEqual(len(page["archive"]), 1)
            return "2:1" if page["archive"][0]["turn"] == 1 else "[]"

        opts = Options(keep_first=False, recent=1, stride=1, reader_chars=600, local_hits=0)
        plan = Memory(reader, options=opts).prepare(story.ask("go", share=True))
        self.assertEqual(len(seen), 4)
        self.assertTrue(all(len(p) <= opts.reader_chars for p in seen))
        self.assertEqual(plan.ignored_lines, 1)
        self.assertNotIn("turn-2", "".join(m.content for m in plan.messages))

    def test_permission_revoked_mid_page_stops_the_next_callback(self):
        story = Story()
        for i in range(1, 6):
            story = story.append("go", f"turn-{i} " + "x" * 130).mark(i, Access.ALLOW)
        selected = [story]
        calls = []

        def reader(prompt):
            calls.append(prompt)
            selected[0] = story.mark(2, Access.PRIVATE)
            return "[]"

        opts = Options(keep_first=False, recent=1, stride=1, reader_chars=600)
        with self.assertRaises(StalePlan):
            Memory(reader, options=opts).prepare(story.ask("go", share=True), current=lambda: selected[0])
        self.assertEqual(len(calls), 1)
        self.assertNotIn("turn-2", calls[0])

    def test_oversize_turn_kept_whole_for_local_search(self):
        s = Story().append("first", "东渡口" + "雨" * 1200).mark(1, Access.ALLOW)
        s = s.append("recent", "山雾")
        opts = Options(keep_first=False, recent=1, stride=1, reader_chars=500)
        plan = Memory(lambda _: self.fail("too long"), options=opts).prepare(s.ask("回东渡口", share=True))
        self.assertIn(s.turns[0].reply, [m.content for m in plan.messages])

    def test_cache_scopes_include_permissions_branch_and_current_action(self):
        m = Memory(lambda _: "1:1", options=SMALL)
        s = book()
        req = s.ask("same", share=True)
        self.assertEqual(m.prepare(req).reader_calls, 1)
        self.assertEqual(m.prepare(req).cache_hits, 1)
        m.clear_cache()
        self.assertEqual(m.prepare(req).reader_calls, 1)
        changed = s.mark(1, Access.PRIVATE).mark(1, Access.ALLOW)
        self.assertEqual(m.prepare(changed.ask("same", share=True)).cache_hits, 0)
        new_branch = s.fork(5).mark(1, Access.ALLOW)
        self.assertEqual(m.prepare(new_branch.ask("same", share=True)).cache_hits, 0)
        self.assertEqual(m.prepare(s.ask("different", share=True)).cache_hits, 0)
        self.assertFalse(any("allow-a" in str(v) for v in m._cache.values()))

    def test_empty_or_unusable_output_and_explicit_empty_selection_differ(self):
        opts = Options(keep_first=False, recent=1, stride=1)
        s = Story().append("a", "江心有一艘白帆船").mark(1, Access.ALLOW).append("b", "近文")
        req = s.ask("白帆船", share=True)
        for bad in ("", "no valid references", "88:1"):
            plan = Memory(lambda _: bad, options=opts).prepare(req)
            self.assertIn("local", [src.kind for src in plan.sources])
        declined = Memory(lambda _: "[]", options=opts).prepare(req)
        self.assertNotIn("local", [src.kind for src in declined.sources])

    def test_same_partial_text_still_requires_a_fresh_grant_and_cache_scope(self):
        memory = Memory(lambda _: "1:2", options=SMALL)
        current = book().mark(5, Access.ALLOW)
        request = current.continue_reply(share=True)
        self.assertEqual(memory.prepare(request).reader_calls, 1)
        self.assertEqual(memory.prepare(request).cache_hits, 1)
        renewed = current.mark(5, Access.PRIVATE).mark(5, Access.ALLOW)
        self.assertEqual(memory.prepare(renewed.continue_reply(share=True)).cache_hits, 0)
        chosen = current.choose(5, "CURRENT_SCENE", state="different").mark(5, Access.ALLOW)
        self.assertEqual(memory.prepare(chosen.continue_reply(share=True)).cache_hits, 0)

    def test_reader_failure_propagates_once(self):
        attempts = []

        def reader(prompt):
            attempts.append(1)
            raise RuntimeError("service unavailable")

        with self.assertRaises(RuntimeError):
            Memory(reader, options=SMALL).prepare(book().ask("query", share=True))
        self.assertEqual(attempts, [1])

    def test_budget_checks_before_reading_and_after_selection(self):
        s = book()
        req = s.ask("now", share=True)
        no_room = Options(keep_first=False, recent=1, stride=1, max_units=1)
        with self.assertRaises(BudgetExceeded) as e:
            Memory(lambda _: self.fail("should not call"), options=no_room).prepare(req)
        self.assertEqual(e.exception.stage, "required")
        small = Memory(lambda _: "[]", options=SMALL).prepare(req)
        limited = Options(keep_first=False, recent=1, stride=1, local_hits=0, max_units=small.units)
        with self.assertRaises(BudgetExceeded) as e:
            Memory(lambda _: "1:1", options=limited).prepare(req)
        self.assertEqual(e.exception.stage, "final")
        self.assertNotIn("PRIVATE", str(e.exception))

    def test_custom_counter_counts_entire_message_payload(self):
        custom = lambda messages: sum(len(m.content.encode("utf-8")) + 2 for m in messages)
        plan = Memory(count=custom).prepare(book().ask("渡口"))
        self.assertEqual(plan.units, custom(plan.messages))
        self.assertGreater(plan.units, sum(len(m.content) for m in plan.messages))


if __name__ == "__main__":
    unittest.main()
