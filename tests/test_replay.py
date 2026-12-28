"""Long-running stories made only of invented identifiers."""

import json
import random
import unittest
from collections import Counter

from story_memory import Access, Memory, Options, Story


class ReplayTests(unittest.TestCase):
    def test_1200_turn_permission_partition(self):
        story = Story(opening="不供检索的开场")
        rng = random.Random(42)
        order = rng.sample(range(2, 1180), 177)
        private, pending = set(order[:8]), set(order[8:])
        for n in range(1, 1201):
            story = story.append(f"INPUT[{n}]", f"REPLY[{n}]", state=f"STATE[{n}]")
            if n not in pending:
                story = story.mark(n, Access.PRIVATE if n in private else Access.ALLOW)
        archived = []
        seen = []

        def reader(prompt):
            self.assertNotIn("INPUT[", prompt)
            self.assertNotIn("STATE[", prompt)
            self.assertNotIn("不供检索的开场", prompt)
            page = json.loads(prompt)
            self.assertEqual(page["action"], "观察潮汐")
            for entry in page["archive"] + page["context"]:
                self.assertNotIn(entry["turn"], private | pending)
            archived.extend(item["turn"] for item in page["archive"])
            seen.append(prompt)
            return "[]"

        memory = Memory(reader, options=Options(reader_chars=2600, local_hits=0))
        plan = memory.prepare(story.ask("观察潮汐", share=True))
        self.assertGreater(plan.reader_calls, 1)
        self.assertTrue(all(len(page) <= 2600 for page in seen))
        self.assertEqual(plan.reader_calls, len(seen))
        echoed = {s.turn for s in plan.sources if s.kind == "window"}
        self.assertEqual(archived, sorted(set(range(1, 1201)) - private - pending - echoed))
        writer = Counter(m.content for m in plan.messages)
        for n in private:
            self.assertEqual(writer[f"REPLY[{n}]"], 1)
        for n in pending:
            self.assertEqual(writer[f"REPLY[{n}]"], 0)
        self.assertEqual(len(private), 8)
        self.assertEqual(len(pending), 169)
        self.assertEqual(sum(s.kind == "pinned_reply" for s in plan.sources), 8)

    def test_rolling_window_rerolls_and_branches(self):
        s = Story(opening="序章", initial_state="最初")
        engine = Memory(lambda _: "[]", options=Options(local_hits=0))
        previous = None
        for n in range(1, 85):
            request = s.ask(f"走第 {n} 步", share=True)
            normal = engine.prepare(request)
            if n > 1:
                self.assertEqual(normal.request.state, f"进度 {n - 1}")
            if n > 14:
                fixed = {v.turn for v in normal.sources if v.kind == "window"}
                self.assertIn(1, fixed)
                self.assertIn(n - 1, fixed)
                self.assertIn(len(fixed - {1}), range(6, 12))
                start = min(fixed - {1})
                if previous is not None:
                    self.assertIn(start - previous, (0, 6))
                previous = start
            # A discarded candidate and its state cannot influence the next draw.
            rejected = normal.commit(s, f"未采纳的回复 {n}", state="错误进度")
            retry = engine.prepare(rejected.reroll(share=True))
            self.assertEqual(retry.messages, normal.messages)
            self.assertEqual(retry.reader_calls, 0)
            if normal.reader_calls:
                self.assertEqual(retry.cache_hits, normal.reader_calls)
            s = retry.commit(rejected, f"故事〈{n}〉", state=f"进度 {n}")
            s = s.mark(n, Access.PRIVATE if n == 5 else Access.ALLOW)
            if n > 5:
                self.assertEqual(sum(m.content == "故事〈5〉" for m in normal.messages), 1)
            if n % 7 == 0:
                branch = s.fork(n // 2)
                child = engine.prepare(branch.ask("另择一条路", share=True))
                self.assertEqual(child.reader_calls, 0)
                self.assertEqual(child.request.state, f"进度 {n // 2}")
                self.assertFalse(any(src.turn > n // 2 for src in child.sources))
        self.assertEqual(len(s.turns), 84)

    def test_cache_capacity_and_explicit_disable(self):
        s = Story().append("1", "first").mark(1, Access.ALLOW).append("2", "second")
        for size in (0, 1, 2):
            opts = Options(recent=1, stride=1, keep_first=False, cache_pages=size)
            memory = Memory(lambda _: "1:1", options=opts)
            for text in ("a", "b"):
                memory.prepare(s.ask(text, share=True))
            self.assertEqual(memory.prepare(s.ask("a", share=True)).cache_hits, int(size == 2))
            self.assertLessEqual(len(memory._cache), size)


if __name__ == "__main__":
    unittest.main()
