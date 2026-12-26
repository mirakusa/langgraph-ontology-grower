import json
import os
import re
import shutil
import signal
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from core.model import encode

from .base import Stop, decode

OPTIONS = [
    "--sandbox",
    "read-only",
    "--ephemeral",
    "--skip-git-repo-check",
    "--ignore-user-config",
    "--web-search",
    "disabled",
    "--no-subagents",
    "--no-read-memories",
    "--json",
]
for feature in ("shell_tool", "apps", "hooks", "multi_agent_v2"):
    OPTIONS.extend(["--disable", feature])
OPTIONS.extend(
    [
        "-c",
        'forced_login_method="chatgpt"',
        "-c",
        'model_provider="openai"',
        "-c",
        'approval_policy="never"',
        "-c",
        "project_doc_max_bytes=0",
    ]
)


def environment():
    return {
        k: os.environ[k]
        for k in ("HOME", "PATH", "USER", "LOGNAME", "LANG", "TMPDIR", "CODEX_HOME")
        if k in os.environ
    }


def doctor(binary):
    path = shutil.which(binary)
    if not path:
        raise Stop("codex_missing")

    def check(*args):
        try:
            p = subprocess.run([path, *args], capture_output=True, env=environment(), timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            raise Stop("doctor_failed") from None
        return p.returncode, (p.stdout + b"\n" + p.stderr).decode(errors="replace")

    rc, v = check("--version")
    match = re.search(r"codex-cli ([\w.\-]+)", v)
    if rc or not match:
        raise Stop("version_unknown")
    rc, help_text = check("exec", "--help")
    flags = {s for s in OPTIONS if s.startswith("--")} | {
        "--output-schema",
        "--output-last-message",
        "--config",
    }
    if rc or any(s not in help_text for s in flags):
        raise Stop("unsupported_cli")
    rc, login = check("login", "status")
    if (
        rc
        or not re.search(r"(?im)^Logged in using ChatGPT\s*$", login)
        or re.search("api[ _-]?key", login, re.I)
    ):
        raise Stop("auth: codex login で ChatGPT にサインインしてください")
    return {
        "provider": "codex_cli",
        "version": match.group(1),
        "auth": "ChatGPT",
        "model": "CLI default",
        "options": OPTIONS,
    }


def failure(msg):
    msg = msg.lower()
    for reason, words in {
        "quota": ["429", "usage limit", "rate limit", "quota", "out of credits", "usage_limit"],
        "auth": ["401", "403", "unauthorized", "login", "authentication", "not logged in"],
        "timeout": ["timed out", "timeout"],
        "network": ["connection", "stream disconnected", "network", "dns", "sending request"],
    }.items():
        if any(word in msg for word in words):
            return reason
    return "cli_exit"


class Codex:
    def __init__(self, binary, confirmed, timeout=240):
        self.config = doctor(binary)
        if not confirmed:
            raise Stop("追加消費禁止を確認後 --included-usage-confirmed が必要です")
        self.binary = str(Path(shutil.which(binary)).absolute())
        self.timeout = timeout

    def generate(self, task, instructions, payload, response_schema):
        # 毎回独立の作業ディレクトリ。終了時に成果物ごと回収する。
        with TemporaryDirectory(prefix="onto-") as d:
            schema = Path(d).resolve() / "schema.json"
            result = schema.with_name("result.json")
            schema.write_text(encode(response_schema))
            args = [
                self.binary,
                "exec",
                *OPTIONS,
                "--output-schema",
                str(schema),
                "--output-last-message",
                str(result),
                "-",
            ]
            try:
                p = subprocess.Popen(
                    args,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    cwd=d,
                    env=environment(),
                    start_new_session=True,
                )
            except OSError:
                raise Stop("cli_start") from None
            try:
                out, err = p.communicate(
                    (instructions + "\nDATA\n" + encode(payload)).encode(), timeout=self.timeout
                )
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                p.communicate()
                raise Stop("timeout") from None
            usage = None
            errors = []
            for line in out.splitlines():
                try:
                    event = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if not isinstance(event, dict):
                    continue
                if event.get("type") == "turn.completed" and isinstance(event.get("usage"), dict):
                    usage = {
                        k: v
                        for k, v in event["usage"].items()
                        if k.endswith("tokens") and isinstance(v, int)
                    }
                if event.get("type") in ("turn.failed", "error"):
                    errors.append(str(event))
            if p.returncode:
                raise Stop(failure(err.decode(errors="replace") + " ".join(errors)))
            if not result.is_file() or result.is_symlink():
                raise Stop("invalid_response")
            return decode(task, result.read_bytes(), usage)
