# 接入自己的应用

[项目首页](../README.md) · [设计说明](design.md) · [实验记录](evaluation.md)

`story_memory` 只在内存中工作。传入一条当前选中的故事线和本轮行动，取出有来源记录的正文输入。应用提供两个可独立替换的函数。下面的函数都是本机演示，不需要网络。

## 一个完整例子

```python
import json
from story_memory import Access, Memory, Options, Story

def reader(prompt):
    page = json.loads(prompt)
    # 示例按固定词选段。真实的检索模型可以直接阅读 prompt 并返回编号。
    return "\n".join(
        f"{turn['turn']}:{line_id}"
        for turn in page["archive"]
        for line_id, text in turn["lines"]
        if "渡口" in text
    ) or "[]"

def writer(messages):
    # 真实接入时，把 messages 当作本轮完整输入。
    assert any("东渡口" in m.content for m in messages)
    assert all("检索建议" not in m.content for m in messages)
    return "阿禾回头望了一眼。"

story = Story(opening="雨落江面。")
story = story.append("约个地点。", "明日东渡口见。\n天色已晚。")
story = story.mark(1, Access.ALLOW)
story = story.append("走吧。", "两人沿江而行。", state="沿江")
memory = Memory(reader, options=Options(keep_first=False, recent=1, stride=1))

def selected_story():
    return story

# 玩家明确放行本轮输入和可见场景后才传 share=True。
req = story.ask("快到了吗？", share=True)
plan = memory.prepare(req, rules="按当前故事线续写。", current=selected_story)
assert plan.reader_calls == 1
assert any(s.kind == "reader" and s.turn == 1 for s in plan.sources)
answer = plan.generate(writer)
story = plan.commit(selected_story(), answer, state="江边")
assert story.turns[-1].access is Access.PENDING
assert Story.loads(story.dumps()) == story
```

如果应用中有多个用户，请为每个用户、每组检索配置分别创建 `Memory`。把 `current` 绑定到当前选择的实际存档。不要让它一直返回开始请求时捕获的旧快照。

## 检索回调

`reader(prompt: str) -> str` 只接收一个 JSON 字符串。它应在独立的读取环境中工作，不应拥有整个存档或正文模型的历史。当次行动、获准的近文和待查档案都在字符串中。

| 字段 | 内容 |
| --- | --- |
| `task` | 查找原文的任务说明 |
| `action` | 本轮获准的玩家输入 |
| `partial` | 续写时获准的未完正文，其他情况为空 |
| `context` | 获准的首轮和连续近文，仅供辨认情境 |
| `archive` | 当前页可引用的旧文。每条含 `turn` 和 `lines`，后者为段号、原文组成的数组 |

每一行非空正文开始一个新段落，空行和换行符随原文保留。轮号和段号从 1 开始。回复每行一个位置，例如 `3:2` 或 `3:2-5`，没有要补的段落时返回 `[]`。

- 只采纳当前页档案内完整有效的范围。相邻或重叠的区间会合并。范围越界时丢弃该行。
- 夹杂解释但有可用编号时，继续采用有效编号。若只收到无法解析的文字，该页转到本机查找。包含无效行的回复不进入缓存。
- 明确返回 `[]` 表示这一页没有补充，不会再用本机查找重复选择这一页。回调抛出异常则交给应用处理，不自动重试或切换服务。
- 单轮过长、获准内容不足或本轮未放行时，相关内容留给本机查找。每个检索请求包含完整的轮次，不裁切超长回复。

接口不会把后台状态、写作规则、历史玩家输入、未选回复或分支标识作为字段交给检索端。**应用应先从原始聊天记录中分离剧情正文和后台数据。** 如果调用方把后台变量、私密引文或其他元数据拼在 `reply` 中，模块无法自行认出它们。

## 正文回调

`writer(messages) -> str` 接收一组不可变的 `Message(role, content)`，返回新写的文字。应用可将它们转换为目标模型的消息格式。续写时只返回新增部分。不要让正文端另外拼入旧会话、未选候选或被重抽的回复。

`plan.sources` 与 `plan.messages` 一一对应。`kind` 说明出处，`turn` 为轮号，`first` 和 `last` 在按段取回时给出原始范围。旧文摘选可能不连续，正文模型可能收到相邻的多条同角色消息。需要展示出处时，使用 `sources` 显示这些间断。只将 `messages` 传给正文模型，避免序列化整个 `Plan`，后者引用当前存档。

状态由应用处理。`commit(..., state=...)` 接收完整的新状态字符串，省略时沿用本轮开始时的状态。应用负责检查角色规则和状态变化。提交返回新的 `Story`，旧对象保持不变。

## 选择和标记

| API | 语义 |
| --- | --- |
| `s.append(action, reply, state=...)` | 导入选定的一轮，初始标记待确认 |
| `s.mark(n, Access.ALLOW)` | 允许检索该轮所选回复，本轮请求仍须放行 |
| `s.mark(n, Access.PRIVATE)` | 回复只给正文端，移出近文后仍保留 |
| `s.mark(n, Access.PENDING, private_input=True)` | 保护该轮输入，并把回复改为待确认。只修改输入标记时传入原有回复标记 |
| `s.ask(action, private=True)` | 当前输入不交给检索端。提交后保留输入标记 |
| `s.reroll(action=...)` | 排除最后的回复和状态，可改行动。原输入受保护时继续保护 |
| `s.continue_reply(share=True)` | 只有未完正文已允许且输入未受保护时，才可交给检索端 |
| `s.choose(n, reply, state=...)` | 切换旧候选或编辑，丢弃新路径中该轮之后的历史。请保留旧快照以便切回 |
| `s.fork(n)` | 以第 n 轮结束时的状态开新线。回复重新待确认，输入保护保留。0 表示开场 |
| `s.dumps() / Story.loads(text)` | 在应用自己的可信本机存储中保存和恢复单条分支，包含授权信息 |

`Story.dumps()` 会返回完整明文。校验值只检查误改，不能防止有人重写文件。请自行管理访问权限，避免把快照、提示、调试输出或真实存档加入公共仓库。

## 限额与并发

- `Options(keep_first=True, recent=6, stride=6)` 配置首轮和近文。若希望每次只保留最近固定轮数，把 `stride` 设为 1。
- `reader_chars` 是每页检索 JSON 的字符数上限，默认 48,000。`local_hits` 是本机最多选取的普通旧回复数，默认 4。将 `cache_pages` 设为 0 可关闭编号缓存。以上都是模块设置，不代表任何服务的实际能力。
- `max_units` 默认不限制正文。设置后，先核算必需材料，再核算取回后的总量。默认以正文字符数计，应用可以传入 `Memory(count=...)`，按目标模型的实际消息格式估算 token，并自行预留输出空间。超出时捕获 `BudgetExceeded`，查看 `stage`、`required` 和 `limit`。在第二次核算失败前，检索端可能已运行。
- 提供 `current` 后，会在检索分页之间、生成前和提交前检查快照。切换分支或改标记会触发 `StalePlan`。已经发送的请求无法撤销。宿主应用仍应在最终保存时持锁或按版本做条件写入，防止两个并发回复互相覆盖。
- 已缓存的出处随分支、版本、授权修订和读取内容变化而失效。切换用户、模型或检索指令后重建实例，或显式调用 `clear_cache()`。
