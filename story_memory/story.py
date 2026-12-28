"""Immutable story snapshots and version-specific reading permissions."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field, replace
from enum import Enum
from uuid import uuid4


def _id() -> str:
    return uuid4().hex


def _text(value: str, *, empty: bool = False) -> None:
    if not isinstance(value, str) or (not empty and not value.strip()):
        raise ValueError("Expected plain text")


def _flag(value: bool) -> None:
    if type(value) is not bool:
        raise ValueError("Expected a boolean flag")


def _digest(data: object) -> str:
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class Access(str, Enum):
    PENDING = "pending"
    ALLOW = "allow"
    PRIVATE = "private"


class StalePlan(ValueError):
    """The caller switched or edited the selected story during generation."""


@dataclass(frozen=True, slots=True)
class Turn:
    action: str = field(repr=False)
    reply: str = field(repr=False)
    state: str = field(repr=False)
    private_input: bool = False
    access: Access = Access.PENDING
    variant: str = field(default_factory=_id)
    revision: str = field(default_factory=_id)
    binding: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        _text(self.action)
        _text(self.reply)
        _text(self.state, empty=True)
        _flag(self.private_input)
        _text(self.variant)
        _text(self.revision)
        _text(self.binding, empty=True)
        if not isinstance(self.access, Access):
            raise ValueError("Invalid reply access")

    @property
    def readable(self) -> bool:
        return self.access is Access.ALLOW and not self.private_input

    def _binding(self, branch: str, number: int) -> str:
        return _digest([
            branch, number, self.variant, self.revision, self.action,
            self.reply, self.state, self.access, self.private_input,
        ])


@dataclass(frozen=True, slots=True)
class Story:
    """One selected path. Keep an older object to keep its alternative ending."""

    opening: str = field(default="", repr=False)
    initial_state: str = field(default="", repr=False)
    turns: tuple[Turn, ...] = field(default=(), repr=False)
    branch: str = field(default_factory=_id)
    revision: str = field(default_factory=_id)

    def __post_init__(self) -> None:
        _text(self.opening, empty=True)
        _text(self.initial_state, empty=True)
        _text(self.branch)
        _text(self.revision)
        if type(self.turns) is not tuple or any(not isinstance(t, Turn) for t in self.turns):
            raise ValueError("Invalid story turns")

    @property
    def state(self) -> str:
        return self.turns[-1].state if self.turns else self.initial_state

    def _index(self, number: int) -> int:
        if type(number) is not int or not 1 <= number <= len(self.turns):
            raise IndexError("Turn numbers start at 1")
        return number - 1

    def _with(self, turns: tuple[Turn, ...]) -> Story:
        return replace(self, turns=turns, revision=_id())

    def _validate_marks(self) -> None:
        for n, turn in enumerate(self.turns, 1):
            if turn.access is Access.PENDING and not turn.binding:
                continue
            if turn.binding != turn._binding(self.branch, n):
                raise ValueError("The selected version changed. Review its permission again.")

    def append(
        self, action: str, reply: str, *, state: str | None = None, private_input: bool = False
    ) -> Story:
        # No new text ever inherits an ALLOW mark.
        turn = Turn(action, reply, self.state if state is None else state, private_input)
        return self._with(self.turns + (turn,))

    def mark(self, number: int, access: Access, *, private_input: bool | None = None) -> Story:
        """Change the selected reply's mark. Input protection is independent."""
        i = self._index(number)
        old = self.turns[i]
        protected = old.private_input if private_input is None else private_input
        marked = replace(old, access=Access(access), private_input=protected, revision=_id())
        marked = replace(marked, binding=marked._binding(self.branch, number))
        return self._with(self.turns[:i] + (marked,) + self.turns[i + 1:])

    def choose(
        self, number: int, reply: str, *, state: str, action: str | None = None
    ) -> Story:
        """Replace a selected version and discard its descendants in the new path."""
        i = self._index(number)
        old = self.turns[i]
        text = old.action if action is None else action
        return self._with(self.turns[:i]).append(
            text, reply, state=state, private_input=old.private_input
        )

    def fork(self, through: int) -> Story:
        """Start a new branch with no inherited permissions to read externally."""
        if type(through) is not int or not 0 <= through <= len(self.turns):
            raise IndexError("Fork point outside this story")
        copies = tuple(
            replace(t, access=Access.PENDING, revision=_id(), binding="") for t in self.turns[:through]
        )
        return Story(self.opening, self.initial_state, copies)

    def ask(self, action: str, *, share: bool = False, private: bool = False) -> Request:
        """Share is a one-request decision, covering the input and visible scene."""
        return Request(self, "ask", action, share, private)

    def reroll(
        self, *, action: str | None = None, share: bool = False, private: bool = False
    ) -> Request:
        if not self.turns:
            raise ValueError("Nothing to reroll")
        last = self.turns[-1]
        _flag(private)
        return Request(
            self, "reroll", last.action if action is None else action,
            share, private or last.private_input,
        )

    def continue_reply(self, *, share: bool = False) -> Request:
        if not self.turns:
            raise ValueError("Nothing to continue")
        last = self.turns[-1]
        return Request(self, "continue", last.action, share, last.private_input)

    def dumps(self) -> str:
        """Plaintext for trusted local storage only. The checksum detects accidental edits."""
        data = {"version": 1, "story": asdict(self)}
        return json.dumps({**data, "checksum": _digest(data)}, ensure_ascii=False)

    @classmethod
    def loads(cls, snapshot: str) -> Story:
        try:
            data = json.loads(snapshot)
            checksum = data.pop("checksum")
            if data["version"] != 1 or _digest(data) != checksum:
                raise ValueError
            values = data["story"]
            rows = values.pop("turns")
            turns = tuple(Turn(**{**t, "access": Access(t["access"])}) for t in rows)
            story = cls(turns=turns, **values)
            story._validate_marks()
            return story
        except (KeyError, TypeError, AttributeError, ValueError):
            raise ValueError("Invalid or edited story snapshot") from None


@dataclass(frozen=True, slots=True)
class Request:
    origin: Story = field(repr=False)
    mode: str
    action: str = field(repr=False)
    share: bool = False
    private: bool = False

    def __post_init__(self) -> None:
        _text(self.action)
        _flag(self.share)
        _flag(self.private)
        if self.mode not in ("ask", "reroll", "continue"):
            raise ValueError("Unknown request mode")
        if self.mode != "ask":
            if not self.origin.turns:
                raise ValueError("This operation requires an existing reply")
            last = self.origin.turns[-1]
            if last.private_input and not self.private:
                raise ValueError("Protected input cannot become public on a reroll")
            if self.mode == "continue" and self.action != last.action:
                raise ValueError("Continuation must use the original action")

    @property
    def history(self) -> tuple[Turn, ...]:
        return self.origin.turns if self.mode == "ask" else self.origin.turns[:-1]

    @property
    def partial(self) -> str:
        return self.origin.turns[-1].reply if self.mode == "continue" else ""

    @property
    def state(self) -> str:
        if self.mode == "continue":
            return self.origin.state
        return self.history[-1].state if self.history else self.origin.initial_state

    @property
    def allow_reader(self) -> bool:
        if self.private or not self.share:
            return False
        return self.mode != "continue" or self.origin.turns[-1].readable

    def check(self, current: Story) -> None:
        if current != self.origin:
            raise StalePlan("The selected story changed. Rebuild the request.")

    def _commit(self, current: Story, answer: str, state: str | None) -> Story:
        _text(answer)
        self.check(current)
        return current._with(self.history).append(
            self.action, self.partial + answer,
            state=self.state if state is None else state,
            private_input=self.private,
        )
