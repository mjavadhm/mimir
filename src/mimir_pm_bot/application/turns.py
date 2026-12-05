from dataclasses import dataclass

from pydantic import Field

from mimir_pm_bot.application.memory import Request


@dataclass(frozen=True)
class Turn:
    pile: int
    prompt: str


@dataclass(frozen=True)
class Output:
    id: int
    kind: str
    payload: str
    target: int | None
    attempts: int
    chat: int
    topic: int


@dataclass(frozen=True)
class Control:
    actor: int
    command: str
    pile: int | None


class TopicHistory(Request):
    message: int | None = Field(default=None, gt=0, lt=2**52)
    before: int | None = Field(default=None, gt=0, lt=2**52)
    limit: int = Field(default=5, ge=1, le=10)
