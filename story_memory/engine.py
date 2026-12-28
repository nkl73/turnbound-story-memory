"""A provider-independent memory planner. No network, file IO or generation state."""

from __future__ import annotations

from collections import OrderedDict, defaultdict
from dataclasses import dataclass, field
from threading import Lock
from typing import Callable

from . import retrieval
from .retrieval import Reference
from .story import Access, Request, Story, _digest, _text


@dataclass(frozen=True, slots=True)
class Message:
    role: str
    content: str = field(repr=False)


Reader = Callable[[str], str]
Writer = Callable[[tuple[Message, ...]], str]
Counter = Callable[[tuple[Message, ...]], int]


@dataclass(frozen=True, slots=True)
class Source:
    """Local audit data. The writer receives only the associated Message."""

    kind: str
    turn: int = 0
    first: int = 0
    last: int = 0


@dataclass(frozen=True, slots=True)
class Options:
    keep_first: bool = True
    recent: int = 6
    stride: int = 6
    reader_chars: int = 48_000
    local_hits: int = 4
    cache_pages: int = 64
    max_units: int | None = None

    def __post_init__(self) -> None:
        if type(self.keep_first) is not bool:
            raise ValueError("keep_first must be a boolean")
        for name in ("recent", "stride", "reader_chars", "local_hits", "cache_pages", "max_units"):
            value = getattr(self, name)
            if name == "max_units" and value is None:
                continue
            minimum = 0 if name in {"local_hits", "cache_pages"} else 1
            if type(value) is not int or value < minimum:
                raise ValueError(f"Invalid option: {name}")


@dataclass(frozen=True, slots=True)
class Plan:
    request: Request = field(repr=False)
    messages: tuple[Message, ...] = field(repr=False)
    sources: tuple[Source, ...]
    units: int
    reader_calls: int
    cache_hits: int
    ignored_lines: int
    _current: Callable[[], Story] | None = field(default=None, repr=False, compare=False)

    def generate(self, writer: Writer) -> str:
        """Invoke the supplied writer once. There is no automatic retry."""
        if self._current is not None:
            self.request.check(self._current())
        answer = writer(self.messages)
        _text(answer)
        return answer

    def commit(self, current: Story, answer: str, *, state: str | None = None) -> Story:
        """Return a new snapshot only if the selected branch is still current."""
        if self._current is not None:
            self.request.check(self._current())
        return self.request._commit(current, answer, state)


class BudgetExceeded(ValueError):
    """Never silently shorten a source or send an over-budget writer request."""

    def __init__(self, required: int, limit: int, stage: str):
        self.required, self.limit, self.stage = required, limit, stage
        super().__init__(f"{stage} input requires {required} units, limit is {limit}")


def _characters(messages: tuple[Message, ...]) -> int:
    return sum(len(m.content) for m in messages)


def _window(req: Request, options: Options) -> tuple[tuple[int, ...], tuple[int, ...]]:
    n = len(req.history)
    anchor = int(options.keep_first and n > 0)
    shift = max(0, (n - anchor - options.recent) // options.stride) * options.stride
    older = tuple(range(anchor + 1, anchor + shift + 1))
    fixed = tuple(range(1, anchor + 1)) + tuple(range(anchor + shift + 1, n + 1))
    return fixed, older


def _spans(numbers: set[int]) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for number in sorted(numbers):
        if spans and spans[-1][1] + 1 == number:
            spans[-1] = (spans[-1][0], number)
        else:
            spans.append((number, number))
    return spans


def _assemble(
    req: Request, rules: str, fixed: tuple[int, ...], refs: list[Reference], local: tuple[int, ...],
) -> tuple[tuple[Message, ...], tuple[Source, ...]]:
    messages: list[Message] = []
    sources: list[Source] = []
    whole = set(fixed)
    matches = set(local)
    lines: dict[int, set[int]] = defaultdict(set)
    for n, p in refs:
        lines[n].add(p)

    def add(role: str, text: str, kind: str, turn: int = 0, start: int = 0, end: int = 0):
        if text:
            messages.append(Message(role, text))
            sources.append(Source(kind, turn, start, end))

    add("system", rules, "rules")
    add("system", req.state, "state")
    add("assistant", req.origin.opening, "opening")
    for n, turn in enumerate(req.history, 1):
        if n in whole:
            add("user", turn.action, "window", n)
            add("assistant", turn.reply, "window", n)
            continue
        if turn.private_input:
            add("user", turn.action, "pinned_input", n)
        if turn.access is Access.PRIVATE:
            add("assistant", turn.reply, "pinned_reply", n)
        elif n in matches:
            add("assistant", turn.reply, "local", n)
        elif n in lines:
            parts = retrieval.paragraphs(turn.reply)
            for start, end in _spans(lines[n]):
                add("assistant", "".join(parts[start - 1:end]), "reader", n, start, end)
    add("user", req.action, "action")
    add("assistant", req.partial, "partial")
    return tuple(messages), tuple(sources)


class Memory:
    """One reader configuration per instance. Cache only verified positions."""

    def __init__(
        self, reader: Reader | None = None, *, options: Options = Options(),
        count: Counter = _characters,
    ):
        self._reader = reader
        self._options = options
        self._count = count
        self._cache: OrderedDict[str, tuple[Reference, ...]] = OrderedDict()
        self._lock = Lock()
        self._epoch = 0

    def clear_cache(self) -> None:
        with self._lock:
            self._epoch += 1
            self._cache.clear()

    def _read(self, scope: str, page: retrieval.Page) -> tuple[tuple[Reference, ...], int, bool]:
        assert self._reader is not None
        key = _digest([scope, page.prompt])
        with self._lock:
            epoch = self._epoch
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key], 0, True
        raw = self._reader(page.prompt)
        positions, ignored = retrieval.parse(raw, page)
        if self._options.cache_pages and not ignored:
            with self._lock:
                if self._epoch == epoch:
                    self._cache[key] = positions
                    self._cache.move_to_end(key)
                    while len(self._cache) > self._options.cache_pages:
                        self._cache.popitem(last=False)
        return positions, ignored, False

    def _check(self, messages: tuple[Message, ...], stage: str) -> int:
        units = self._count(messages)
        if type(units) is not int or units < 0:
            raise ValueError("Counter must return a nonnegative integer")
        limit = self._options.max_units
        if limit is not None and units > limit:
            raise BudgetExceeded(units, limit, stage)
        return units

    def prepare(
        self, request: Request, *, rules: str = "",
        current: Callable[[], Story] | None = None,
    ) -> Plan:
        _text(rules, empty=True)
        request.origin._validate_marks()
        if current is not None:
            request.check(current())
        fixed, older = _window(request, self._options)
        if self._options.max_units is not None:
            required, _ = _assemble(request, rules, fixed, [], ())
            self._check(required, "required")
        turns = request.history
        refs: list[Reference] = []
        covered: set[int] = set()
        calls = hits = ignored = 0
        if self._reader is not None and request.allow_reader:
            # A continuation depends on the selected partial's grant as well.
            # A reroll intentionally excludes the discarded result.
            scoped = request.origin.turns if request.mode == "continue" else turns
            scope = _digest([
                request.origin.branch,
                [(t.variant, t.revision, t.access, t.private_input) for t in scoped],
            ])
            for page in retrieval.pages(request, fixed, older, self._options.reader_chars):
                if current is not None:
                    request.check(current())
                selected, bad, cached = self._read(scope, page)
                calls += int(not cached)
                hits += int(cached)
                ignored += bad
                refs.extend(selected)
                # An unusable answer falls back to local lookup for this page.
                if selected or not bad:
                    covered.update(page.sizes)
        candidates = tuple(
            n for n in older
            if n not in covered and turns[n - 1].access is not Access.PRIVATE
        )
        nearby = "\n".join(turns[n - 1].reply for n in fixed[-2:])
        local = retrieval.local_search(
            turns, candidates, request.action, nearby + "\n" + request.partial,
            self._options.local_hits,
        )
        messages, sources = _assemble(request, rules, fixed, refs, local)
        if current is not None:
            request.check(current())
        return Plan(
            request, messages, sources, self._check(messages, "final"), calls, hits, ignored, current
        )
