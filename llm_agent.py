"""LLM Agent 层：OpenAI 兼容 Chat Completions + 工具调用（纯标准库）。

配置写在项目根目录 .env（或环境变量，环境变量优先）：
  LLM_API_KEY=...           必填，模型服务 API Key
  LLM_BASE_URL=...          默认 https://api.deepseek.com/v1（任何 OpenAI 兼容端点均可）
  LLM_MODEL=...             默认 deepseek-chat
  LLM_ENABLED=auto          设为 off/0/false 可强制关闭，只走规则路由
  LLM_TIMEOUT=60            单次模型请求超时秒数

Agent 循环：模型返回 tool_calls → 执行本地确定性工具 → 结果回填 → 模型继续，
直到给出最终文字回答。数字全部来自工具，模型只负责规划与解释。
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List
from urllib.parse import urlparse

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_MODEL = "deepseek-chat"


class LLMError(RuntimeError):
    pass


def _dotenv() -> Dict[str, str]:
    values: Dict[str, str] = {}
    env_file = BASE_DIR / ".env"
    if env_file.exists():
        try:
            for line in env_file.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                values[k.strip()] = v.strip().strip('"').strip("'")
        except OSError:
            pass
    return values


def _env(name: str, default: str = "") -> str:
    v = os.environ.get(name)
    if v is not None and str(v).strip() != "":
        return str(v).strip()
    return str(_dotenv().get(name, default)).strip()


def get_config(strong: bool = False) -> Dict[str, Any]:
    """strong=True 时，若配置了 LLM_MODEL_STRONG 则用强模型档，否则仍用默认模型。"""
    enabled_raw = _env("LLM_ENABLED", "auto").lower()
    enabled = enabled_raw not in ("0", "false", "off", "no")
    api_key = _env("LLM_API_KEY") or _env("DEEPSEEK_API_KEY") or _env("OPENAI_API_KEY")
    base_url = (_env("LLM_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    fast_model = _env("LLM_MODEL") or DEFAULT_MODEL
    strong_model = _env("LLM_MODEL_STRONG")
    use_strong = bool(strong and strong_model)
    model = strong_model if use_strong else fast_model
    try:
        timeout = int(_env("LLM_TIMEOUT") or "60")
    except ValueError:
        timeout = 60
    return {"enabled": enabled, "configured": bool(api_key) and enabled, "api_key": api_key,
            "base_url": base_url, "model": model, "tier": "strong" if use_strong else "fast",
            "fast_model": fast_model, "strong_model": strong_model, "timeout": timeout}


def is_configured() -> bool:
    return bool(get_config()["configured"])


def public_status() -> Dict[str, Any]:
    cfg = get_config()
    host = urlparse(cfg["base_url"]).netloc if cfg["configured"] else ""
    return {"configured": cfg["configured"], "enabled": cfg["enabled"], "model": cfg["model"] if cfg["configured"] else "",
            "strong_model": cfg["strong_model"] if cfg["configured"] else "", "base_host": host}


def _endpoint(base_url: str) -> str:
    base = base_url.rstrip("/")
    return base if base.endswith("/chat/completions") else base + "/chat/completions"


def chat_completion(messages: List[Dict[str, Any]], tools: List[Dict[str, Any]] | None, cfg: Dict[str, Any]) -> Dict[str, Any]:
    """单次 Chat Completions 调用，返回 assistant message（可能带 tool_calls）。429/5xx/超时自动重试 2 次。"""
    if not cfg.get("api_key"):
        raise LLMError("未配置 LLM_API_KEY")
    payload: Dict[str, Any] = {"model": cfg["model"], "messages": messages, "temperature": 0.2, "stream": False}
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    req = urllib.request.Request(
        _endpoint(cfg["base_url"]),
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {cfg['api_key']}",
                 "Accept": "application/json", "User-Agent": "ths-ai-advisor/1.0"},
    )
    body = ""
    last_exc: LLMError | None = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=cfg.get("timeout", 60)) as resp:
                body = resp.read().decode("utf-8", errors="ignore")
            last_exc = None
            break
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                raw = exc.read().decode("utf-8", errors="ignore")
                j = json.loads(raw)
                detail = (j.get("error") or {}).get("message") if isinstance(j, dict) else str(j)[:180]
            except Exception:
                detail = str(exc.reason)
            if exc.code == 429:
                last_exc = LLMError(f"模型接口限流或繁忙（HTTP 429）：{detail}")
            elif 500 <= exc.code < 600:
                last_exc = LLMError(f"模型服务暂时异常（HTTP {exc.code}）：{detail}")
            elif exc.code in (401, 403):
                raise LLMError(f"模型接口鉴权失败（HTTP {exc.code}）：{detail or '请检查 LLM_API_KEY'}") from exc
            else:
                raise LLMError(f"模型接口返回 HTTP {exc.code}：{detail}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            last_exc = LLMError(f"模型接口连接失败或超时（{urlparse(cfg['base_url']).netloc}）：{reason}")
        if attempt < 2:
            time.sleep(1.5 * (attempt + 1))
    if last_exc is not None:
        raise last_exc
    try:
        data = json.loads(body)
        choice = (data.get("choices") or [])[0]
        msg = choice.get("message") or {}
    except Exception as exc:
        snippet = body[:180].replace("\n", " ")
        raise LLMError(f"模型接口返回格式异常：{snippet}") from exc
    return msg


def run_agent(
    messages: List[Dict[str, Any]],
    tools: List[Dict[str, Any]],
    executor: Callable[[str, Dict[str, Any]], Dict[str, Any]],
    cfg: Dict[str, Any],
    max_steps: int = 6,
) -> Dict[str, Any]:
    """工具调用循环。executor(name, args) 返回 {content, cards, brief}。"""
    msgs: List[Dict[str, Any]] = list(messages)
    trace: List[Dict[str, Any]] = []
    cards: List[Dict[str, Any]] = []
    last_text = ""
    for step in range(max_steps):
        msg = chat_completion(msgs, tools, cfg)
        content = (msg.get("content") or "").strip()
        if content:
            last_text = content
        tool_calls = msg.get("tool_calls") or []
        if not tool_calls:
            return {"answer": content or last_text, "trace": trace, "cards": cards}
        msgs.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": tool_calls})
        for idx, tc in enumerate(tool_calls):
            fn = tc.get("function") or {}
            name = str(fn.get("name") or "")
            raw_args = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
                if not isinstance(args, dict):
                    args = {}
            except ValueError:
                args = {}
            ok, brief = True, ""
            try:
                out = executor(name, args) or {}
                content_out = out.get("content")
                cards.extend(out.get("cards") or [])
                brief = str(out.get("brief") or "")
            except Exception as exc:  # 工具失败要回填给模型，由其决定怎么解释
                ok = False
                content_out = {"error": str(exc)}
                brief = str(exc)[:80]
            trace.append({"step": len(trace) + 1, "tool": name, "args": args, "ok": ok, "brief": brief})
            dumped = json.dumps(content_out, ensure_ascii=False, default=str)
            if len(dumped) > 9000:
                dumped = dumped[:9000] + "…(已截断)"
            msgs.append({"role": "tool", "tool_call_id": tc.get("id") or f"call_{step}_{idx}", "content": dumped})
    return {"answer": last_text or "（工具调用步数过多，已停止；请把问题拆小一点再试。）", "trace": trace, "cards": cards}
