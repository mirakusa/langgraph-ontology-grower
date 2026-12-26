from dataclasses import dataclass
from typing import Protocol

from pydantic import ValidationError

from core.model import MODELS


class Stop(RuntimeError):
    """Application-level reason only. Never store raw stderr or credentials."""


@dataclass
class ProviderResult:
    data: dict
    usage: dict | None = None


class Provider(Protocol):
    config: dict

    def generate(
        self, task: str, instructions: str, payload: dict, response_schema: dict
    ) -> ProviderResult: ...


def decode(task, raw, usage=None):
    try:
        return ProviderResult(MODELS[task].model_validate_json(raw).model_dump(), usage)
    except (ValidationError, TypeError, ValueError):
        raise Stop("invalid_response") from None
