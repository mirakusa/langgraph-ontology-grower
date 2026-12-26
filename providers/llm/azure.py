import importlib.metadata
import re

from core.model import encode

from .base import Stop, decode


class Azure:
    def __init__(self, url, deployment, key, client_factory=None):
        if (
            not deployment.strip()
            or not key.strip()
            or not re.fullmatch(
                r"https://[a-zA-Z0-9-]+\.(openai\.azure\.com|services\.ai\.azure\.com)/openai/v1/", url
            )
        ):
            raise Stop("azure_config")
        version = "mock"
        if client_factory is None:
            try:
                from openai import OpenAI
            except ImportError:
                raise Stop("install requirements-azure.txt") from None
            client_factory = OpenAI
            version = importlib.metadata.version("openai")
        self.config = {"provider": "azure_openai", "model": deployment, "url": url, "version": version}
        self.client = client_factory(base_url=url, api_key=key, max_retries=0, timeout=240)

    def generate(self, task, instructions, payload, response_schema):
        try:
            response = self.client.chat.completions.create(
                model=self.config["model"],
                messages=[
                    {"role": "system", "content": instructions},
                    {"role": "user", "content": encode(payload)},
                ],
                response_format={
                    "type": "json_schema",
                    "json_schema": {"name": task, "strict": True, "schema": response_schema},
                },
            )
        except Exception as exc:
            name = type(exc).__name__
            reason = {401: "auth", 403: "auth", 429: "quota", 408: "timeout"}.get(
                getattr(exc, "status_code", None)
            )
            raise Stop(
                reason
                or (
                    "timeout" if "Timeout" in name else "network" if "Connection" in name else "azure_error"
                )
            ) from None
        if not response.choices:
            raise Stop("invalid_response")
        usage = getattr(response, "usage", None)
        tokens = (
            {k: getattr(usage, k, None) for k in ("prompt_tokens", "completion_tokens")} if usage else None
        )
        return decode(task, response.choices[0].message.content, tokens)
