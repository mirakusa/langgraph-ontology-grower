import os
import time

from pydantic import ValidationError

from core.files import append, read, write
from core.model import PIPELINE_VERSION, contract, matches_contract, uid

from .base import Provider, ProviderResult, Stop, decode
from .codex import Codex


class Replay:
    def __init__(self, root):
        self.root = root
        settings = read(root / "settings.json")
        if not settings or not matches_contract(settings):
            raise Stop("replay_contract_mismatch")
        self.config = settings["llm"]
        self.version = settings["pipeline_version"]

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


def pipeline_version(provider):
    # 旧版の契約は保存応答の再生専用。実推論には使わない。
    return provider.version if isinstance(provider, Replay) else PIPELINE_VERSION


def ask(root, provider: Provider, source, task, payload, attempt):
    version = pipeline_version(provider)
    models, prompts = contract(version)
    model = models[task]
    schema = model.model_json_schema()
    instructions = prompts[task]
    key = uid(provider.config, source, task, payload, instructions, schema, attempt)
    if version >= 3:
        key = uid(version, key)
    path = root / "responses" / (key + ".json")
    mode = "cache" if path.exists() else "replay" if isinstance(provider, Replay) else "call"
    meta = dict(source=source, task=task, attempt=attempt, mode=mode, key=key)
    start = time.monotonic()
    status = "interrupted"
    usage = None
    try:
        if mode == "call":
            result = provider.generate(task, instructions, payload, schema)
            data = model.model_validate(result.data).model_dump()
            usage = result.usage
            write(path, dict(key=key, data=data, usage=usage))
        else:
            record = read(path) if mode == "cache" else provider.lookup(key)
            if record.get("error"):
                raise Stop(record["error"])
            data = model.model_validate(record["data"]).model_dump()
        status = "ok"
        return data
    except (Stop, ValidationError) as e:
        status = str(e) if isinstance(e, Stop) else "invalid_response"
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
