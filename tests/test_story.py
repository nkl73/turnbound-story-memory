import json
import unittest
from dataclasses import replace

from story_memory import Access, Memory, Options, StalePlan, Story
from story_memory.__main__ import example_reader, example_writer, ferry_story


class StoryTests(unittest.TestCase):
    def setUp(self):
        self.book = ferry_story()
        self.query = "我收起伞，看看约好的人到了没有。"
        self.memory = Memory(example_reader)

    def test_example_locators_are_resolved_in_order(self):
        plan = self.memory.prepare(self.book.ask(self.query, share=True))
        spans = [(s.turn, s.first, s.last) for s in plan.sources if s.kind == "reader"]
        self.assertEqual(spans, [(12, 4, 6), (18, 2, 4)])
        contents = [m.content for m in plan.messages]
        self.assertIn("我说：“回程在东渡口见。”\n阿禾应了声好。\n老梁也点点头。", contents)
        self.assertNotIn("老梁已经离开。", "".join(contents))
        self.assertEqual(plan.messages[-1].content, self.query)

    def test_reroll_discards_the_answer_and_state_but_can_reuse_positions(self):
        first = self.memory.prepare(self.book.ask(self.query, share=True))
        completed = first.commit(self.book, first.generate(example_writer), state="信已送到")
        retry = self.memory.prepare(completed.reroll(share=True))
        self.assertEqual(retry.messages, first.messages)
        self.assertEqual(retry.sources, first.sources)
        self.assertEqual((retry.reader_calls, retry.cache_hits), (0, 1))
        self.assertEqual(retry.request.state, "正在等老梁")
        changed = retry.commit(completed, "雨停了。")
        self.assertEqual(len(changed.turns), 31)
        self.assertEqual(changed.state, "正在等老梁")
        self.assertEqual(completed.turns[-1].reply, "老梁拿着信来了。")
        self.assertEqual(changed.turns[-1].access, Access.PENDING)

    def test_editing_the_last_action_does_not_reuse_an_old_lookup(self):
        a = self.memory.prepare(self.book.ask(self.query, share=True))
        answered = a.commit(self.book, "旧答")
        b = self.memory.prepare(answered.reroll(action="我离开。", share=True))
        self.assertEqual(b.reader_calls, 1)
        self.assertEqual(b.messages[-1].content, "我离开。")
        self.assertNotIn("旧答", [m.content for m in b.messages])

    def test_fork_resets_grants_and_keeps_no_future_state(self):
        other = self.book.fork(12)
        self.assertNotEqual(other.branch, self.book.branch)
        self.assertEqual(other.state, "旅途之中")
        self.assertTrue(all(t.access is Access.PENDING for t in other.turns))
        plan = self.memory.prepare(other.ask(self.query, share=True))
        self.assertEqual(plan.reader_calls, 0)
        text = "".join(m.content for m in plan.messages)
        self.assertIn("东渡口", text)
        self.assertNotIn("西渡口", text)
        self.assertNotIn("正在等老梁", text)
        self.assertEqual(self.book.fork(0).state, self.book.initial_state)

    def test_changed_candidate_has_a_new_version_even_with_identical_words(self):
        old = self.book.turns[17]
        path = self.book.choose(18, old.reply, state="另一个状态")
        self.assertEqual(len(path.turns), 18)
        self.assertEqual(path.state, "另一个状态")
        self.assertEqual(path.turns[-1].access, Access.PENDING)
        self.assertNotEqual(path.turns[-1].variant, old.variant)
        self.assertEqual(len(self.book.turns), 30)

    def test_continue_appends_once_and_uses_the_selected_state(self):
        partial = self.book.append(self.query, "桥头", state="半途")
        plan = self.memory.prepare(partial.continue_reply(share=True))
        self.assertEqual(plan.reader_calls, 0)  # pending partial
        self.assertEqual(plan.request.state, "半途")
        self.assertEqual(plan.messages[-1].content, "桥头")
        final = plan.commit(partial, "起雾了。", state="起雾")
        self.assertEqual(final.turns[-1].reply, "桥头起雾了。")
        self.assertEqual(len(final.turns), len(partial.turns))
        allowed = partial.mark(31, Access.ALLOW)
        self.assertEqual(self.memory.prepare(allowed.continue_reply(share=True)).reader_calls, 1)
        self.assertEqual(
            self.memory.prepare(allowed.mark(31, Access.PRIVATE).continue_reply(share=True)).reader_calls, 0
        )

    def test_private_input_survives_regeneration(self):
        private = self.book.append("密信", "旧回复", private_input=True)
        retry = self.memory.prepare(private.reroll(share=True))
        self.assertEqual(retry.reader_calls, 0)
        new = retry.commit(private, "新回复")
        self.assertTrue(new.turns[-1].private_input)
        self.assertEqual(new.turns[-1].access, Access.PENDING)

    def test_stale_results_cannot_replace_other_versions(self):
        plan = self.memory.prepare(self.book.ask(self.query))
        for wrong in [
            self.book.fork(30), self.book.mark(12, Access.PRIVATE),
            self.book.append("新输入", "新答"), self.book.choose(30, "新候选", state="旁支"),
        ]:
            with self.assertRaises(StalePlan):
                plan.commit(wrong, "迟到的答案")

    def test_live_guard_checks_writer_and_commit(self):
        active = [self.book]
        plan = self.memory.prepare(self.book.ask("出发"), current=lambda: active[0])
        active[0] = self.book.fork(4)
        with self.assertRaises(StalePlan):
            plan.generate(lambda _: self.fail("must not write to a stale path"))
        with self.assertRaises(StalePlan):
            plan.commit(self.book, "旧答案")

    def test_plaintext_round_trip_and_unreviewed_edits(self):
        saved = self.book.dumps()
        book = Story.loads(saved)
        self.assertEqual(book, self.book)
        obj = json.loads(saved)
        obj["story"]["turns"][11]["reply"] = "手改"
        with self.assertRaises(ValueError):
            Story.loads(json.dumps(obj))
        original = self.book.turns
        forged = replace(self.book, turns=original[:11] + (replace(original[11], reply="手改"),) + original[12:])
        with self.assertRaises(ValueError):
            self.memory.prepare(forged.ask("触发", share=True))
        with self.assertRaises(ValueError):
            self.memory.prepare(replace(self.book, branch="different").ask("触发", share=True))

    def test_no_negative_index_or_implicit_sharing(self):
        with self.assertRaises(IndexError):
            self.book.mark(0, Access.PRIVATE)
        with self.assertRaises(IndexError):
            self.book.fork(31)
        with self.assertRaises(ValueError):
            self.book.ask("action", share="false")
        with self.assertRaises(ValueError):
            self.book.ask("")
        with self.assertRaises(ValueError):
            Story().reroll()
        with self.assertRaises(ValueError):
            Story().continue_reply()
        with self.assertRaises(ValueError):
            Options(stride=0)

    def test_first_reroll_returns_to_initial_state(self):
        initial = Story(initial_state="初始")
        done = initial.append("走", "过桥", state="到达")
        retry = self.memory.prepare(done.reroll())
        self.assertEqual([m.content for m in retry.messages], ["初始", "走"])


if __name__ == "__main__":
    unittest.main()
