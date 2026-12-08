"""Server-only model selection. A provider may classify an intent but never supply evidence."""
from dataclasses import dataclass, field
from http.client import HTTPSConnection, HTTPException
import json
import os
import re
from urllib.parse import urlsplit

from business_rules import AIModelConfig
from model_key_store import stored_key


PROVIDERS = {
    "deepseek": ("DeepSeek", "deepseek-flash", "https://api.deepseek.com"),
    "openai": ("OpenAI", "gpt-4.1-mini", "https://api.openai.com/v1"),
    "rules": ("只读规则", None, None),
}


@dataclass(frozen=True)
class ModelProvider:
    name: str
    model: str | None
    base_url: str = field(repr=False)
    key: str = field(repr=False)
    overridden: bool
    state: str

    def metadata(self, routing=None, reason=None):
        route = routing or ("rules_then_model" if self.state == "configured" else "rules")
        note = {
            "rules_only": "当前使用只读规则路由。",
            "missing_key": "未配置服务端密钥，使用只读规则路由。",
            "invalid_config": "服务端配置无效，使用只读规则路由。",
            "configured": "优先使用只读规则，未识别的问题可由模型选择取证查询。",
        }[self.state]
        if reason:
            note = "模型未返回可用的查询类型，已回退到只读规则。"
        elif route == "model_intent":
            note = "模型已选择查询类型，回答来自已核验的只读证据。"
        elif route == "rules" and self.state == "configured":
            note = "本次使用只读规则路由。"
        return {"model_provider": self.name, "model": self.model, "provider_key_configured": bool(self.key),
                "provider_overridden": self.overridden, "routing": route,
                "active_model": self.model if self.state == "configured" else "只读规则",
                "used_model": self.model if route == "model_intent" else "只读规则" if routing else None, "provider_status": reason or self.state,
                "provider_note": PROVIDERS[self.name][0] + " · " + note}


def effective_provider(preference: AIModelConfig):
    override = os.environ.get("RUIYI_AI_MODEL_PROVIDER", "").strip().lower()
    name = override or preference.provider
    if name not in PROVIDERS or name == "rules":
        return ModelProvider("rules", None, "", "", bool(override),
                             "rules_only" if name == "rules" else "invalid_config")
    _, default_model, default_url = PROVIDERS[name]
    key = (stored_key(name) or os.environ.get(f"RUIYI_{name.upper()}_API_KEY", "").strip() or
           os.environ.get(f"{name.upper()}_API_KEY", "").strip())
    model = os.environ.get("RUIYI_AI_MODEL", "").strip() or default_model
    base = (os.environ.get("RUIYI_AI_BASE_URL", "").strip() or default_url).rstrip("/")
    sane_model = (re.fullmatch(r"[a-zA-Z][a-zA-Z0-9._-]{0,95}", model) and
                  not model.lower().startswith(("sk-", "sk_")) and model != key)
    try:
        url = urlsplit(base)
        valid_url = (url.scheme == "https" and url.hostname and url.username is None and url.password is None
                     and not url.query and not url.fragment and base.isascii() and all(33 <= ord(c) <= 126 for c in base)
                     and (url.port is None or url.port > 0))
    except ValueError:
        valid_url = False
    state = "invalid_config" if not (sane_model and valid_url) else "configured" if key else "missing_key"
    return ModelProvider(name, model if sane_model else None, base, key, bool(override), state)


def completion(provider, payload):
    """Read a bounded completion and return only normalized errors to callers."""
    if provider.name == "deepseek":
        payload["thinking"] = {"type": "disabled"}
    url = urlsplit(provider.base_url)
    connection = None
    try:
        connection = HTTPSConnection(url.hostname, url.port, timeout=5)
        connection.request("POST", url.path.rstrip("/") + "/chat/completions",
                           body=json.dumps(payload, ensure_ascii=False).encode(),
                           headers={"Authorization": "Bearer " + provider.key, "Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            return {401:"unauthorized", 403:"forbidden", 402:"billing_required", 404:"model_not_found",
                    429:"rate_limited"}.get(response.status, "provider_error"), None
        raw = response.read(16385)
        if len(raw) > 16384:
            return "invalid_response", None
        content = json.loads(raw)["choices"][0]["message"]["content"]
        return "connected", json.loads(content)
    except (OSError, HTTPException):
        return "connection_failed", None
    except (ValueError, TypeError, KeyError, IndexError, RecursionError):
        return "invalid_response", None
    finally:
        if connection is not None:
            connection.close()


def test_connection(provider):
    if provider.state != "configured":
        return provider.state
    payload = {"model": provider.model, "messages": [{"role": "system",
        "content": 'Return only the JSON object {"check":"ok"}.'}],
        "response_format": {"type": "json_object"}, "max_tokens": 32}
    status, result = completion(provider, payload)
    return "invalid_response" if status == "connected" and result != {"check":"ok"} else status


def request_intent(provider, query, intents):
    """Return only an exact allowlisted label. No store data or model output enters the answer."""
    if provider.state != "configured":
        return None
    instruction = ("只为经营问题选择一个只读查询，输出 JSON 对象，唯一字段 intent。无法匹配填 unknown。"
                   "可选查询：" + "；".join(f"{intent}（{'、'.join(phrases)}）" for intent, phrases in intents))
    payload = {"model": provider.model, "messages": [{"role": "system", "content": instruction},
               {"role": "user", "content": query}], "response_format": {"type": "json_object"}, "max_tokens": 96}
    status, result = completion(provider, payload)
    if (status == "connected" and isinstance(result, dict) and set(result) == {"intent"}
            and isinstance(result["intent"], str) and any(result["intent"] == intent for intent, _ in intents)):
        return result["intent"]
    return None
