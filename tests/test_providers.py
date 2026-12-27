import json
import os
import sys
from types import SimpleNamespace as NS

import pytest

from core.model import MODELS
from providers.llm import ProviderResult, Stop, create
from providers.llm.azure import Azure
from providers.llm.codex import OPTIONS, Codex

SCHEMA = MODELS["Align"].model_json_schema()
URL = "https://test.openai.azure.com/openai/v1/"
DATA = {
    "decisions": [
        dict(
            local_id="a",
            action="new",
            candidate_id=None,
            definition="水中を移動する動作。",
            reason="候補なし",
        ),
        dict(local_id="b", action="reuse", candidate_id="C1", definition=None, reason="同じ意味"),
    ]
}


def binary(tmp_path, mode="ok", login="Logged in using ChatGPT"):
    path = tmp_path / "codex"
    path.write_text(f"""#!{sys.executable}
import sys,pathlib,os,json,time
args=sys.argv[1:]
mode={mode!r}
if args==['--version']:print('codex-cli 1.0')
elif args==['login','status']:print({login!r})
elif '--help' in args:print({str(OPTIONS)!r},'--config --output-schema --output-last-message')
else:
    pathlib.Path(__file__).with_name('called').write_text(os.getcwd())
    assert args[0]=='exec' and args[-1]=='-' and '--ephemeral' in args
    assert 'forced_login_method="chatgpt"' in args and 'model_provider="openai"' in args
    assert args[args.index('--sandbox')+1]=='read-only'
    assert not set(os.environ).intersection(['OPENAI_API_KEY','AZURE_OPENAI_API_KEY','NEO4J_PASSWORD','OPENAI_BASE_URL','CODEX_API_KEY'])
    assert sys.stdin.read().startswith("instructions")
    schema=pathlib.Path(args[args.index('--output-schema')+1])
    out=pathlib.Path(args[args.index('--output-last-message')+1])
    assert schema.parent==out.parent==pathlib.Path.cwd() and schema.is_absolute()
    contract=json.loads(schema.read_text())
    assert contract['required']==['decisions']
    assert 'definition' in contract['$defs']['Decision']['required']
    print('progress is not output')
    if mode=='timeout': time.sleep(10)
    if mode in ('quota','network','exit'):
        print('SECRET',mode,file=sys.stderr)
        sys.exit(7)
    out.write_text(dict(ok={json.dumps(DATA)!r},empty='',bad='x',schema='{{}}')[mode])
""")
    path.chmod(0o700)
    return str(path)


def call(p):
    return p.generate("Align", "instructions", {"x": 1}, SCHEMA)


def test_contract(tmp_path, monkeypatch):
    for k in (
        "OPENAI_API_KEY",
        "CODEX_API_KEY",
        "AZURE_OPENAI_API_KEY",
        "NEO4J_PASSWORD",
        "OPENAI_BASE_URL",
    ):
        monkeypatch.setenv(k, "SECRET")
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.setenv("CODEX_BIN", binary(tmp_path))
    requests = []

    def factory(**kw):
        assert kw == dict(base_url=URL, api_key="test", max_retries=0, timeout=240)

        def request(**params):
            requests.append(params)
            return NS(choices=[NS(message=NS(content=json.dumps(DATA)))])

        return NS(chat=NS(completions=NS(create=request)))

    az = Azure(URL, "deployment", "test", factory)
    result = call(create(True))
    assert not requests
    assert result == call(az) == ProviderResult(DATA)
    assert (
        requests[0]["model"] == "deployment"
        and requests[0]["response_format"]["json_schema"]["schema"] == SCHEMA
    )
    assert not os.path.exists((tmp_path / "called").read_text())


@pytest.mark.parametrize(
    "mode,reason",
    [
        ("empty", "invalid_response"),
        ("bad", "invalid_response"),
        ("schema", "invalid_response"),
        ("exit", "cli_exit"),
        ("quota", "quota"),
        ("network", "network"),
        ("timeout", "timeout"),
    ],
)
def test_fail(tmp_path, mode, reason):
    with pytest.raises(Stop, match=reason) as exc:
        call(Codex(binary(tmp_path, mode), True, timeout=0.4))
    assert "SECRET" not in str(exc.value)
    assert not os.path.exists((tmp_path / "called").read_text())


@pytest.mark.parametrize(
    "status", ["Not logged in", "Logged in using API key", "unknown", "Logged in using ChatGPT"]
)
def test_guard(tmp_path, status):
    with pytest.raises(Stop):
        call(Codex(binary(tmp_path, login=status), status != "Logged in using ChatGPT"))
    assert not (tmp_path / "called").exists()


@pytest.mark.parametrize(
    "args",
    [
        (URL, "", "key"),
        (URL, "name", ""),
        ("", "name", "key"),
        ("https://api.openai.com/v1/", "name", "key"),
    ],
)
def test_azure_guard(args):
    with pytest.raises(Stop, match="azure_config"):
        Azure(*args)


def test_real_sdk_without_network(monkeypatch):
    """SDK 使用時も HTTP 送信はメモリ内で完結させる。"""
    openai = pytest.importorskip("openai")
    import httpx

    seen = []

    def handle(request):
        assert str(request.url) == URL + "chat/completions"
        payload = json.loads(request.content)
        seen.append(payload)
        if len(seen) > 1:
            return httpx.Response(429, json={"error": {"message": "limit"}})
        return httpx.Response(
            200,
            json={
                "id": "mock",
                "object": "chat.completion",
                "model": "deployment",
                "created": 0,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": json.dumps(DATA)},
                    }
                ],
            },
        )

    real = openai.OpenAI
    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        monkeypatch.setattr(openai, "OpenAI", lambda **args: real(http_client=http, **args))
        client = Azure(URL, "deployment", "test")
        assert call(client) == ProviderResult(DATA)
        assert seen[0]["response_format"]["json_schema"]["strict"]
        with pytest.raises(Stop, match="quota"):
            call(client)
        assert len(seen) == 2


def test_schema_strict():
    for model in MODELS.values():
        schema = model.model_json_schema()
        for obj in (schema, *schema["$defs"].values()):
            assert obj["additionalProperties"] is False
            assert set(obj["properties"]) == set(obj["required"])
