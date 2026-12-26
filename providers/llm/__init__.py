import os
import time

from core.files import append, read, write
from core.model import MODELS, PROMPTS, uid

from .base import Provider, ProviderResult, Stop, decode
from .codex import Codex


class Replay:
    def __init__(self, root):
        self.root = root
        self.config = read(root / "settings.json")["llm"]

    def lookup(self, key):
        answer = read(self.root / "responses" / (key + ".json"))
        if not answer or answer.get("key") != key:
            raise Stop("replay_miss")
        return answer


def create(confirmed=False, replay=None):
    provider = os.getenv("LLM_PROVIDER", "codex_cli")
    if provider == "codex_cli":
        return Codex(
            os.getenv("CODEX_BIN", "codex"),
            confirmed,
            timeout=int(os.getenv("CODEX_TIMEOUT_SECONDS", "240")),
        )
    if provider == "azure_openai":
        from .azure import Azure

        return Azure(*(os.getenv("AZURE_OPENAI_" + k, "") for k in ("BASE_URL", "DEPLOYMENT", "API_KEY")))
    if provider == "replay" and replay:
        return Replay(replay)
    raise Stop("provider_config")


def ask(root, provider: Provider, source, task, payload, attempt):
    schema = MODELS[task].model_json_schema()
    instructions = PROMPTS[task]
    key = uid(provider.config, source, task, payload, instructions, schema, attempt)
    path = root / "responses" / (key + ".json")
    mode = "cache" if path.exists() else "replay" if isinstance(provider, Replay) else "call"
    meta = dict(source=source, task=task, attempt=attempt, mode=mode, key=key)
    start = time.monotonic()
    status = "interrupted"
    usage = None
    try:
        if mode == "call":
            result = provider.generate(task, instructions, payload, schema)
            data = MODELS[task].model_validate(result.data).model_dump()
            usage = result.usage
            write(path, dict(key=key, data=data, usage=usage))
        else:
            record = read(path) if mode == "cache" else provider.lookup(key)
            if record.get("error"):
                raise Stop(record["error"])
            data = MODELS[task].model_validate(record["data"]).model_dump()
        status = "ok"
        return data
    except Stop as e:
        status = str(e)
        if status == "invalid_response":
            write(path, dict(key=key, error=status))
            return None
        raise
    finally:
        append(
            root / "calls.jsonl",
            **meta,
            seconds=round(time.monotonic() - start, 3),
            status=status,
            usage=usage,
        )


__all__ = ["Provider", "ProviderResult", "Stop", "decode", "create", "ask"]
