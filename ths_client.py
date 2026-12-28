"""同花顺行情数据适配层（纯标准库）。

数据源优先级（provider）：
- official：同花顺官方金融数据服务 Financial-API（https://fuyao.aicubes.cn），
  需要 API Key（环境变量 HITHINK_FINANCE_API_KEY，或项目根目录 .env /
  data/credentials.json）。接口：标的检索、A 股行情快照、A 股历史日 K。
- public：同花顺公开日 K 线接口（d.10jqka.com.cn，JSONP），免 Key。
- auto（默认）：配置了 Key 时优先官方接口，失败时自动降级到公开接口并记录原因；
  未配置 Key 时直接使用公开接口。

合规声明：仅用于个人学习与研究，控制请求频率、本地缓存，不用于自动化交易。
"""
from __future__ import annotations

import json
import os
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

BASE_DIR = Path(__file__).resolve().parent
CACHE_DIR = BASE_DIR / "data" / "cache"
OFFICIAL_BASE = "https://fuyao.aicubes.cn"
PUBLIC_BASE = "https://d.10jqka.com.cn"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Referer": "https://q.10jqka.com.cn/",
    "Accept": "*/*",
}

SOURCE_PUBLIC = "同花顺公开日K接口 (d.10jqka.com.cn)"
SOURCE_OFFICIAL = "同花顺官方 Financial-API (fuyao.aicubes.cn)"
CN_TZ = timezone(timedelta(hours=8))

# 官方接口业务错误码 → 人话提示
_OFFICIAL_CODE_HINT = {
    1001: "缺少必填参数",
    1002: "参数格式无效",
    1003: "参数超出范围",
    1004: "参数冲突",
    2001: "未认证：缺少 X-api-key",
    2003: "无权限或 API Key 无效",
    2004: "当前凭据未获该能力授权",
    3001: "标的不存在",
    3002: "数据尚未准备",
    3004: "目标类型不支持该能力",
    4001: "触发限流（秒限请退避重试，日限请明日再试）",
    5001: "服务端或上游异常",
    5002: "服务端或上游异常",
    5003: "服务端或上游异常",
}


class ThsError(RuntimeError):
    pass


def normalize_symbol(code: str) -> Dict[str, str]:
    """把 600519 / 600519.SH / sh600519 规整成统一结构。"""
    raw = str(code).strip().upper().replace(" ", "")
    if "." in raw:
        sym, exchange = raw.split(".", 1)
    elif raw[:2] in ("SH", "SZ"):  # 例如 SH600519 / SZ000858
        exchange, sym = raw[:2], raw[2:]
    else:
        sym = raw
        exchange = "SH" if sym[:1] in ("6", "9", "5") else "SZ"
    if exchange not in ("SH", "SZ") or not (sym.isdigit() and len(sym) == 6):
        raise ThsError(f"暂仅支持沪深 A 股 6 位代码：{code!r}")
    return {"symbol": sym, "exchange": exchange, "thscode": f"{sym}.{exchange}"}


# --------------------------------------------------------------------------
# 凭据与数据源选择
# --------------------------------------------------------------------------

def _read_dotenv(path: Path) -> Dict[str, str]:
    values: Dict[str, str] = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            values[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return values


def load_api_key() -> str | None:
    """按 环境变量 → 项目 .env → data/credentials.json 的顺序读取官方 API Key。"""
    key = os.environ.get("HITHINK_FINANCE_API_KEY", "").strip()
    if key:
        return key
    env_file = BASE_DIR / ".env"
    if env_file.exists():
        key = _read_dotenv(env_file).get("HITHINK_FINANCE_API_KEY", "").strip()
        if key:
            return key
    cred = BASE_DIR / "data" / "credentials.json"
    if cred.exists():
        try:
            key = str(json.loads(cred.read_text(encoding="utf-8")).get("api_key", "")).strip()
            if key:
                return key
        except (OSError, ValueError):
            pass
    return None


def provider_mode() -> str:
    mode = os.environ.get("THS_PROVIDER", "").strip().lower()
    return mode if mode in ("auto", "official", "public") else "auto"


def official_configured() -> bool:
    return bool(load_api_key())


def mask_key(key: str | None) -> str:
    if not key:
        return ""
    if len(key) <= 8:
        return "*" * len(key)
    return key[:3] + "*" * 8 + key[-3:]


# --------------------------------------------------------------------------
# 官方 Financial-API
# --------------------------------------------------------------------------

def _official_get(path: str, params: Dict[str, Any], *, retries: int = 3, timeout: int = 20) -> Dict[str, Any]:
    key = load_api_key()
    if not key:
        raise ThsError("未配置 HITHINK_FINANCE_API_KEY，无法调用官方 Financial-API")
    query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    url = f"{OFFICIAL_BASE}{path}?{query}"
    headers = {"User-Agent": HEADERS["User-Agent"], "Accept": "application/json", "X-api-key": key}
    last_err: Exception | None = None
    data: Dict[str, Any] | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="ignore")
            except Exception:
                pass
            code, message = None, exc.reason
            try:
                payload = json.loads(body)
                code, message = payload.get("code"), payload.get("message") or message
            except ValueError:
                pass
            hint = _OFFICIAL_CODE_HINT.get(code, "")
            # 限流（429）或 5xx 才重试；参数/鉴权类错误立即抛出
            if exc.code == 429 or 500 <= exc.code < 600:
                last_err = ThsError(f"官方接口 HTTP {exc.code}（code={code} {message}）：{hint}")
                time.sleep(1.0 * (attempt + 1) + random.random() * 0.4)
                continue
            raise ThsError(f"官方接口错误 HTTP {exc.code} code={code}：{hint or message}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_err = exc
            time.sleep(1.0 * (attempt + 1) + random.random() * 0.4)
            continue
    if data is None:
        raise ThsError(f"官方接口请求失败（已重试 {retries} 次）：{last_err}")

    if data.get("code") != 0:
        code = data.get("code")
        message = data.get("message")
        hint = _OFFICIAL_CODE_HINT.get(code, "")
        raise ThsError(f"官方接口返回业务错误 code={code}：{hint or message}（request_id={data.get('request_id')}）")
    return data


def official_search(keyword: str, limit: int = 10) -> List[Dict[str, str]]:
    """官方标的检索：按代码/名称搜索 A 股，返回 [{thscode, code, name}]。"""
    data = _official_get("/api/meta/tickers/search", {"q": keyword, "asset_type": "a-share", "limit": max(1, min(limit, 50))})
    items = (data.get("data") or {}).get("item") or []
    out: List[Dict[str, str]] = []
    for it in items:
        if it.get("asset_type") and it.get("asset_type") != "a-share":
            continue
        out.append({"thscode": it.get("thscode"), "code": it.get("ticker"), "name": it.get("name") or it.get("ticker")})
    return out


def official_snapshot(codes: str | List[str], api_key: str | None = None) -> Dict[str, Any]:
    """官方 A 股实时行情快照。codes 可为单只或列表，返回原始响应信封。"""
    if isinstance(codes, str):
        codes = [codes]
    thscodes = ",".join(normalize_symbol(c)["thscode"] for c in codes)
    if api_key:
        os.environ["HITHINK_FINANCE_API_KEY"] = api_key
    return _official_get("/api/a-share/prices/snapshot", {"thscodes": thscodes})


def official_snapshot_items(codes: List[str]) -> List[Dict[str, Any]]:
    data = official_snapshot(codes)
    return (data.get("data") or {}).get("item") or []


def _ms_to_date_cn(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=CN_TZ).strftime("%Y%m%d")


def map_official_bars(item: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把官方 historical 接口的 item[] 映射为内部日 K 行结构。"""
    rows: List[Dict[str, Any]] = []
    for it in item or []:
        try:
            rows.append({
                "date": _ms_to_date_cn(int(it["date_ms"])),
                "open": float(it["open_price"]),
                "high": float(it["high_price"]),
                "low": float(it["low_price"]),
                "close": float(it["close_price"]),
                "volume": float(it.get("volume") or 0.0),
                "amount": float(it.get("turnover") or 0.0),
                "turnover": None,  # 官方历史 K 线不返回换手率
            })
        except (KeyError, TypeError, ValueError):
            continue
    rows.sort(key=lambda x: x["date"])
    return rows


def _resolve_name(thscode: str, fallback: str = "") -> str:
    """官方历史接口不返回中文名：走检索接口解析，并缓存到 data/cache/names.json。"""
    if fallback:
        return fallback
    cache_file = CACHE_DIR / "names.json"
    names: Dict[str, str] = {}
    if cache_file.exists():
        try:
            names = json.loads(cache_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            names = {}
    ticker = thscode.split(".")[0]
    if names.get(thscode):
        return names[thscode]
    try:
        for it in official_search(ticker, limit=3):
            if it["thscode"] == thscode and it["name"]:
                names[thscode] = it["name"]
                CACHE_DIR.mkdir(parents=True, exist_ok=True)
                cache_file.write_text(json.dumps(names, ensure_ascii=False), encoding="utf-8")
                return it["name"]
    except ThsError:
        pass
    return ticker


def fetch_official_kline(
    code: str,
    bars: int = 1200,
    *,
    refresh: bool = False,
    use_cache: bool = True,
    name: str = "",
) -> Dict[str, Any]:
    """用官方 Financial-API 取单只 A 股历史日 K（前复权），带当日缓存。"""
    info = normalize_symbol(code)
    thscode = info["thscode"]
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    today = datetime.now().strftime("%Y%m%d")
    cache_path = CACHE_DIR / f"official_{info['exchange']}{info['symbol']}_{bars}_{today}.json"
    if use_cache and not refresh and cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            cached["cached"] = True
            return cached
        except ValueError:
            pass

    now_ms = int(time.time() * 1000)
    start_ms = int((time.time() - 6 * 365.25 * 86400) * 1000)  # 6 个自然年，满足 ≤10 年窗口
    data = _official_get("/api/a-share/prices/historical", {
        "thscode": thscode, "interval": "1d", "start": start_ms, "end": now_ms, "adjust": "forward",
    })
    payload_data = data.get("data") or {}
    rows = map_official_bars(payload_data.get("item") or [])
    if not rows:
        raise ThsError(f"官方接口未返回 {thscode} 的日 K 数据（数据可能尚未准备）")
    rows = rows[-bars:]
    payload = {
        "symbol": info["symbol"],
        "exchange": info["exchange"],
        "thscode": thscode,
        "name": _resolve_name(thscode, name),
        "fetched_at": datetime.now().isoformat(timespec="seconds"),
        "source": SOURCE_OFFICIAL,
        "provider": "official",
        "adjust": "forward",
        "bars": len(rows),
        "first_date": rows[0]["date"],
        "last_date": rows[-1]["date"],
        "rows": rows,
        "cached": False,
    }
    if use_cache:
        cache_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return payload


def fetch_official_valuation(code: str, *, refresh: bool = False) -> Dict[str, Any]:
    """官方 A 股估值快照（PE/PB/PS/PCF），按标的当日缓存。"""
    info = normalize_symbol(code)
    thscode = info["thscode"]
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    today = datetime.now().strftime("%Y%m%d")
    cache_path = CACHE_DIR / f"valuation_{info['exchange']}{info['symbol']}_{today}.json"
    if not refresh and cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            cached["cached"] = True
            return cached
        except ValueError:
            pass
    data = _official_get("/api/a-share/valuations/snapshot", {"thscodes": thscode})
    payload_data = data.get("data") or {}
    items = payload_data.get("item") or []
    it = next((x for x in items if x.get("thscode") == thscode), None)
    if not it:
        raise ThsError(f"官方估值接口未返回 {thscode} 的数据")
    out = {
        "thscode": thscode,
        "name": it.get("name"),
        "pe_ttm": it.get("pe_ttm"),
        "pe_mrq": it.get("pe_mrq"),
        "pb_mrq": it.get("pb_mrq"),
        "ps_ttm": it.get("ps_ttm"),
        "pcf_ttm": it.get("pcf_ttm"),
        "timestamp": payload_data.get("timestamp"),
        "source": "同花顺官方 Financial-API 估值快照",
        "cached": False,
    }
    cache_path.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out


INDEX_NAMES = {"000300.SH": "沪深300", "000001.SH": "上证指数", "399001.SZ": "深证成指", "399006.SZ": "创业板指"}


def fetch_official_index_kline(thscode: str = "000300.SH", bars: int = 120, *, refresh: bool = False) -> Dict[str, Any]:
    """官方指数历史日 K（近 5 个自然年窗口内取最近 bars 根），默认沪深 300。"""
    thscode = str(thscode).strip().upper()
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    today = datetime.now().strftime("%Y%m%d")
    safe = thscode.replace(".", "_")
    cache_path = CACHE_DIR / f"official_index_{safe}_{bars}_{today}.json"
    if not refresh and cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            cached["cached"] = True
            return cached
        except ValueError:
            pass
    now_ms = int(time.time() * 1000)
    start_ms = int((time.time() - 2 * 365.25 * 86400) * 1000)
    data = _official_get("/api/a-share-index/prices/historical", {"thscode": thscode, "interval": "1d", "start": start_ms, "end": now_ms})
    payload_data = data.get("data") or {}
    rows = map_official_bars(payload_data.get("item") or [])
    if not rows:
        raise ThsError(f"官方指数接口未返回 {thscode} 的日 K 数据")
    rows = rows[-bars:]
    payload = {
        "thscode": thscode,
        "name": INDEX_NAMES.get(thscode, thscode),
        "fetched_at": datetime.now().isoformat(timespec="seconds"),
        "source": "同花顺官方 Financial-API 指数日K",
        "bars": len(rows),
        "first_date": rows[0]["date"],
        "last_date": rows[-1]["date"],
        "rows": rows,
        "cached": False,
    }
    cache_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return payload


# --------------------------------------------------------------------------
# 公开日 K 接口（免 Key，兜底/对比）
# --------------------------------------------------------------------------

def _download(url: str, timeout: int = 20) -> bytes:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _parse_kline_payload(raw: str) -> Dict[str, Any]:
    m = re.match(r"^[\w_]+\((.*)\)\s*;?\s*$", raw, re.S)
    if not m:
        raise ThsError("同花顺日K接口返回格式异常（未匹配到 JSONP 包裹）")
    data = json.loads(m.group(1))
    rows: List[Dict[str, Any]] = []
    for line in data.get("data", "").split(";"):
        parts = line.split(",")
        if len(parts) < 8 or not parts[0].isdigit():
            continue
        try:
            rows.append(
                {
                    "date": parts[0],
                    "open": float(parts[1]),
                    "high": float(parts[2]),
                    "low": float(parts[3]),
                    "close": float(parts[4]),
                    "volume": float(parts[5]),      # 股，仅用于量比类相对比较
                    "amount": float(parts[6]),      # 成交额（元）
                    "turnover": float(parts[7]),    # 换手率（%）
                }
            )
        except ValueError:
            continue
    if not rows:
        raise ThsError("同花顺日K接口返回空数据")
    rows.sort(key=lambda x: x["date"])
    return {
        "name": data.get("name", "").replace(" ", ""),
        "source": SOURCE_PUBLIC,
        "total_bars": data.get("total"),
        "today": data.get("today"),
        "rows": rows,
    }


def _latest_cache(prefix: str) -> tuple[Dict[str, Any], str] | None:
    """找该标的最新一份本地缓存（用于实时取数失败时的快照兜底）。"""
    if not CACHE_DIR.exists():
        return None
    files = sorted(CACHE_DIR.glob(prefix + "*.json"))
    for path in reversed(files):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if payload.get("rows"):
            snap_date = payload.get("last_date") or path.stem.rsplit("_", 1)[-1]
            return payload, snap_date
    return None


def fetch_public_kline(
    code: str,
    bars: int = 1200,
    *,
    retries: int = 5,
    use_cache: bool = True,
    refresh: bool = False,
) -> Dict[str, Any]:
    """抓取同花顺公开日 K（默认近 1200 个交易日），带本地当日缓存、退避重试。"""
    info = normalize_symbol(code)
    sym, exchange = info["symbol"], info["exchange"]
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    today = datetime.now().strftime("%Y%m%d")
    cache_path = CACHE_DIR / f"{exchange}{sym}_{bars}_{today}.json"
    if use_cache and not refresh and cache_path.exists():
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        cached["cached"] = True
        cached.setdefault("provider", "public")
        return cached

    prefix = "hs" if exchange == "SH" else "sz"
    base_url = f"{PUBLIC_BASE}/v6/line/{prefix}_{sym}/01/last{bars}.js"
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            url = f"{base_url}?ts={int(time.time() * 1000)}"
            raw = _download(url, timeout=20).decode("utf-8", errors="ignore")
            parsed = _parse_kline_payload(raw)
            payload = {
                "symbol": sym,
                "exchange": exchange,
                "thscode": info["thscode"],
                "name": parsed["name"],
                "fetched_at": datetime.now().isoformat(timespec="seconds"),
                "source": SOURCE_PUBLIC,
                "provider": "public",
                "adjust": "public_default",
                "bars": len(parsed["rows"]),
                "first_date": parsed["rows"][0]["date"],
                "last_date": parsed["rows"][-1]["date"],
                "rows": parsed["rows"],
                "cached": False,
            }
            if use_cache:
                cache_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            return payload
        except Exception as exc:  # 网络/接口偶发 502，退避后重试
            last_err = exc
            time.sleep(0.8 * (attempt + 1) + random.random() * 0.4)
    # 实时取数全部失败（如云端 IP 被拦截）：回退到该标的最新本地缓存快照，并明确标记 stale
    snap = _latest_cache(f"{exchange}{sym}_{bars}_")
    if snap is not None:
        cached, snap_date = snap
        cached["cached"] = True
        cached["stale"] = True
        cached["stale_date"] = snap_date
        cached["stale_note"] = f"实时取数失败，已回退到 {snap_date} 的本地缓存快照（{last_err}）"
        cached.setdefault("provider", "public")
        return cached
    raise ThsError(f"{info['thscode']} 日K抓取失败（已重试 {retries} 次）：{last_err}")


# --------------------------------------------------------------------------
# 统一入口
# --------------------------------------------------------------------------

def fetch_kline(
    code: str,
    bars: int = 1200,
    *,
    refresh: bool = False,
    provider: str | None = None,
    name: str = "",
) -> Dict[str, Any]:
    """统一日 K 取数：provider = auto | official | public。

    auto：有 Key 走官方，官方失败自动降级公开接口并在 payload["fallback_reason"] 记录原因。
    """
    mode = (provider or provider_mode()).lower()
    if mode not in ("auto", "official", "public"):
        raise ThsError(f"未知数据源 provider={provider!r}，可选 auto/official/public")
    if mode == "public":
        return fetch_public_kline(code, bars, refresh=refresh)
    if mode == "official":
        return fetch_official_kline(code, bars, refresh=refresh, name=name)
    # auto
    if load_api_key():
        try:
            return fetch_official_kline(code, bars, refresh=refresh, name=name)
        except ThsError as exc:
            payload = fetch_public_kline(code, bars, refresh=refresh)
            payload["fallback_reason"] = str(exc)
            return payload
    return fetch_public_kline(code, bars, refresh=refresh)
