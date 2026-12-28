"""A self-contained demonstration. The two example callbacks never use a model."""

import json

from . import Access, Memory, Message, Plan, Story


def ferry_story() -> Story:
    story = Story(opening="秋雨落在渡船的篷布上。", initial_state="同行三人")
    events = {
        12: (
            "茶摊收了摊。\n阿禾提起回程。\n老梁放下了碗。\n"
            "我说：“回程在东渡口见。”\n阿禾应了声好。\n老梁也点点头。"
        ),
        18: "老梁已经离开。\n只剩我和阿禾。\n我们改去西渡口。\n阿禾说：“我托人给老梁捎个信。”",
        29: "我和阿禾并肩避雨。",
        30: "阿禾望着来路。我们在等老梁。",
    }
    for n in range(1, 31):
        story = story.append(
            "我继续赶路。", events.get(n, f"行程簿记下沿途的第 {n} 棵柳树。"),
            state="正在等老梁" if n >= 29 else "旅途之中",
        )
        if n in events:
            story = story.mark(n, Access.ALLOW)
    return story


def example_reader(prompt: str) -> str:
    """Fixed test positions, intersected with the visible archive for this page."""
    page = json.loads(prompt)
    known = {12: "12:4-6", 18: "18:2-4"}
    return "\n".join(known[row["turn"]] for row in page["archive"] if row["turn"] in known) or "[]"


def example_writer(messages: tuple[Message, ...]) -> str:
    """A scripted answer used only to demonstrate a rejected first attempt."""
    return "老梁拿着信来了。"


def show(label: str, plan: Plan) -> None:
    print(f"\n{label}  |  检索回调 {plan.reader_calls} 次，复用 {plan.cache_hits} 页")
    for source, message in zip(plan.sources, plan.messages):
        if source.kind in {"reader", "pinned_reply", "local"} or (
            source.turn == 12 and message.role == "assistant"
        ):
            print(f"  第 {source.turn} 轮 ({source.kind})  {message.content.replace(chr(10), ' ')}")


def main() -> None:
    print("虚构的渡口故事。示例回调只模拟接口，全部操作在本机内存中完成。")
    story = ferry_story()
    action = "我收起伞，看看约好的人到了没有。"
    memory = Memory(example_reader)
    plan = memory.prepare(story.ask(action, share=True))
    show("两轮都允许检索", plan)
    old = plan.generate(example_writer)
    answered = plan.commit(story, old, state="老梁已经到场")
    retry = memory.prepare(answered.reroll(share=True))
    show("放弃第一版，重抽当前轮", retry)
    print("  重抽前的状态", retry.request.state)
    print("  旧答是否仍在正文输入中", any(old in msg.content for msg in retry.messages))
    protected = story.mark(18, Access.PRIVATE)
    show("第 18 轮只交给正文模型", memory.prepare(protected.ask(action, share=True)))
    show("仅在本机查找", memory.prepare(protected.ask("回想东渡口的约定。")))
    show("回到第 12 轮末尾另开分支", memory.prepare(answered.fork(12).ask(action)))


if __name__ == "__main__":
    main()
