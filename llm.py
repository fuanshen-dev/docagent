"""經 LiteLLM proxy 呼叫模型（OpenAI 相容的 /v1/chat/completions）。做法比照 AI2PPT（app.py）。

- 模型分「地端」「雲端」兩組（LITELLM_MODEL / LITELLM_MODEL_CLOUD，各可列多個），只接受設定裡列出的模型。
- 標籤與 End User 都放 request body（`tags`、`user`）：header 只能 ASCII，而且 LiteLLM 以 body 為準（LITELLM_TAGS.md）。
- 關 thinking 的欄位依 model / api_base 分辨（THINKING_OFF.md 標準版），後端拒收就拿掉重送一次（退一發）。
- 有些 vLLM 模型的非串流回覆把答案放進 reasoning_content、content 留空：這種模型改走串流自己組回。
"""
import json, logging, re, threading, time
from datetime import datetime

import httpx

import settings

log = logging.getLogger("deck.llm")

def cfg(key):
    return settings.get(key)


_client = None
_client_key = None
_client_lock = threading.Lock()
_no_thinking_fields: set[str] = set()      # 後端不收關 thinking 欄位的模型：之後直接不送
_reply_mode: dict[str, str] = {}           # model → 'stream'：非串流回覆把答案放錯欄位，改走串流


class LLMError(RuntimeError):
    pass


# ── 選模型 ──
def _list(key: str) -> list[str]:
    out = []
    for x in str(cfg(key)).split(","):
        if x.strip() and x.strip() not in out:
            out.append(x.strip())
    return out


def modes() -> dict:
    """畫面上能選的模型。地端、雲端各可列多個（逗號分隔），每組第一個是該組的預設。"""
    groups = {"local": _list("LITELLM_MODEL"), "cloud": _list("LITELLM_MODEL_CLOUD")}
    avail = [m for m in ("local", "cloud") if groups[m]]
    default = cfg("DEFAULT_RUN_MODE") if cfg("DEFAULT_RUN_MODE") in avail else (avail[0] if avail else "")
    n = sum(len(v) for v in groups.values())
    return {"default": default, "default_model": groups[default][0] if default else "",
            "switch": bool(cfg("RUN_MODE_SWITCH") and n > 1), "local": groups["local"], "cloud": groups["cloud"]}


def resolve(mode: str = "", model: str = "") -> tuple[str, str]:
    """把呼叫端要求的（組別, 模型）變成實際採用的。只接受設定裡列出的模型；
    不允許切換時一律用預設（端點是公開的，不能只靠藏按鈕）。"""
    m = modes()
    mode, model = (mode or "").strip().lower(), (model or "").strip()
    if not m["switch"] or mode not in ("local", "cloud") or not m[mode]:
        return m["default"], m["default_model"]
    return mode, model if model in m[mode] else m[mode][0]


def all_models() -> list[tuple[str, str]]:
    m = modes()
    return [(g, x) for g in ("local", "cloud") for x in m[g]]


def sees_images(model: str) -> bool:
    m = (model or "").lower()
    return not any(x in m for x in (y.strip().lower() for y in cfg("DECK_NO_VISION_MODELS").split(",")) if x)


def chat_url() -> str:
    if not cfg("LITELLM_API_BASE").rstrip("/"):
        raise LLMError("尚未設定 LITELLM_API_BASE（LiteLLM proxy 位址，例：http://<host>:30002/v1）。請填在 .env。")
    return cfg("LITELLM_API_BASE").rstrip("/") + ("/chat/completions" if cfg("LITELLM_API_BASE").rstrip("/").endswith("/v1") else "/v1/chat/completions")


def transcribe(data: bytes, name: str, tags: list[str], end_user: str = "") -> str:
    """語音辨識一小段聲音（LiteLLM 的 /audio/transcriptions）。回傳文字；失敗丟 LLMError。"""
    model = (cfg("LITELLM_MODEL_ASR") or "").strip()
    if not model:
        raise LLMError("尚未設定語音辨識模型（系統設定 → 模型 → 語音辨識模型），無法處理錄音檔。")
    url = chat_url().rsplit("/chat/completions", 1)[0] + "/audio/transcriptions"
    headers = {"Authorization": "Bearer " + cfg("LITELLM_API_KEY")} if cfg("LITELLM_API_KEY") else {}
    form = {"model": model, "metadata": json.dumps({"tags": tags}, ensure_ascii=False)}     # multipart：標籤放 metadata（LITELLM_TAGS.md）
    if end_user:
        form["user"] = end_user
    last = ""
    for i in range(3):
        try:
            r = _http().post(url, headers=headers, data=form, files={"file": (name, data)}, timeout=180)
        except Exception as e:
            last = f"{type(e).__name__}: {e}"
        else:
            if r.status_code == 200:
                try:
                    return " ".join(str(r.json().get("text") or "").split())
                except ValueError:
                    last = "語音辨識回的不是 JSON"
            else:
                last = _err_text(r.status_code, r.text)
                if r.status_code in (400, 401, 403, 404):
                    break
        time.sleep(1 + i)
    raise LLMError(f"語音辨識（{model}）失敗：{last}")


# ── 標籤（LITELLM_TAGS.md）──
def new_run_id() -> str:
    now = datetime.now()
    return now.strftime("%Y%m%d-%H%M%S-") + f"{now.microsecond // 1000:03d}"


def clean_tag(tag: str) -> str:
    return re.sub(r"[\x00-\x1f\x7f]+", " ", str(tag)).replace(",", ";").strip()[:120]


def build_tags(run: str, user: str = "", acct: str = "", ip: str = "", op: str = "agent", **extra) -> list[str]:
    """tag 0 一定是程式名；其後照 AGF 的順序。沒有值的不送、重複的去除。
    user 只放驗證過的帳號；自報的帳號放 acct（不當 End User）。extra 是自訂前綴（例如 job=…）。"""
    pairs = [("flow", cfg("LITELLM_APP_TAG")), ("run", run), ("user", user), ("acct", acct), ("ip", ip),
             ("lib", "deckagent"), ("op", op), *extra.items()]
    out = [clean_tag(cfg("LITELLM_APP_TAG"))] if cfg("LITELLM_APP_TAG") else []
    for k, v in pairs:
        if v and str(v).strip():
            t = clean_tag(f"{k}:{str(v).strip()}")
            if t not in out:
                out.append(t)
    return out


SERVER_TAGS = ("user", "lib", "op", "job", "kind", "mode", "key")     # 這些由伺服器決定，呼叫端送來的不採用


def parse_tags(value) -> list[str]:
    """呼叫端送來的標籤（LITELLM_TAGS.md 的格式）：JSON 陣列、list，或逗號分隔字串（可 percent-encode）。"""
    if not value:
        return []
    if isinstance(value, str):
        v = value.strip()
        if v.startswith("["):
            try:
                value = json.loads(v)
            except ValueError:
                value = []
        else:
            from urllib.parse import unquote
            value = [unquote(x) for x in v.split(",")]
    out = []
    for t in value if isinstance(value, (list, tuple)) else []:
        t = clean_tag(str(t)) if isinstance(t, (str, int, float)) else ""
        if t and ":" in t and not any(c in t for c in "\n\r\t") and t not in out:
            out.append(t)
    return out[:20]


def merge_caller_tags(base: list[str], caller: list[str] | None) -> list[str]:
    """把呼叫端的標籤併進來。flow／run／acct／ip 以呼叫端為準（它才知道是哪個流程、哪次執行、誰、從哪來）；
    user／lib／op／job… 是伺服器認定的，不讓呼叫端覆寫；其餘自訂標籤（env:prod…）照加。"""
    out = list(base)
    for t in caller or []:
        p = t.split(":", 1)[0]
        if p in SERVER_TAGS:
            continue
        idx = next((i for i, x in enumerate(out) if i > 0 and x.startswith(p + ":")), None) if p in ("flow", "run", "acct", "ip") else None
        if idx is not None:
            out[idx] = t
        elif t not in out:
            out.append(t)
    return out


# ── 關 thinking（THINKING_OFF.md 標準版，照抄 nodes.py:493）──
def _thinking_off_fields(model, api_base):
    """關 thinking 時要併進 OpenAI 相容 payload 的欄位。三組互斥，命中即回傳。"""
    m = (model or "").lower()
    b = (api_base or "").lower()
    if "generativelanguage" in b:
        # Google 原生端點：reasoning_effort=none + extra_body.google 雙保險
        return {"reasoning_effort": "none",
                "extra_body": {"google": {"thinking_config": {"thinking_budget": 0}}}}
    if "gemini" in m:
        # gemini 走 litellm proxy：litellm 對 Gemini 只認 disable/low/medium/high，
        # 送 none 會回 500 Invalid reasoning effort；proxy 也不認 extra_body.google。
        return {"reasoning_effort": "disable"}
    # vLLM / TGI / Ollama（Qwen3、DeepSeek-R1 等）
    return {"chat_template_kwargs": {"enable_thinking": False}}


def thinking_off(stage: str = "agent") -> bool:
    stages = cfg("THINKING_OFF_STAGES").lower()
    if stages in ("", "none", "off", "false"):
        return False
    return stages == "all" or stage in {x.strip() for x in stages.split(",") if x.strip()}


def thinking_mode(model: str) -> str:
    """給 /api/meta 與 log 顯示實際採用的方案。"""
    if not thinking_off():
        return "on"
    if model in _no_thinking_fields:
        return "off-fields-rejected(endpoint default)"
    return "off via " + "+".join(_thinking_off_fields(model, cfg("LITELLM_API_BASE").rstrip("/")).keys())


# ── 文字格式的工具呼叫 ──
# 有些地端後端（vLLM 沒開 tool-call parser）不回 tool_calls，而是把呼叫寫在 content 裡。兩種常見寫法都認：
#   <tool_call>{"name": "Read", "arguments": {...}}</tool_call>                       （Hermes / Qwen）
#   <tool_call><function=Read><parameter=file_path>a.txt</parameter></function></tool_call>   （Qwen-Coder）
_TC_BLOCK = re.compile(r"<tool_call>(.*?)(?:</tool_call>|\Z)", re.S)
_TC_FUNC = re.compile(r"<function=([\w.-]+)>(.*?)(?:</function>|\Z)", re.S)
_TC_PARAM = re.compile(r"<parameter=([\w.-]+)>\n?(.*?)\n?</parameter>", re.S)


def _coerce(value: str, typ: str):
    v = value.strip()
    if typ == "boolean":
        return v.lower() in ("true", "1", "yes")
    if typ == "integer":
        try:
            return int(float(v))
        except ValueError:
            return value
    if typ == "number":
        try:
            return float(v)
        except ValueError:
            return value
    if typ in ("object", "array"):
        try:
            return json.loads(v)
        except ValueError:
            return value
    return value


def parse_text_tool_calls(content: str, tools: list | None) -> tuple[str, list]:
    """把寫在文字裡的工具呼叫抽出來，回傳（剩下的文字, tool_calls）。沒有就原樣回傳。"""
    if not content or "<tool_call>" not in content or not tools:
        return content, []
    schema = {t["function"]["name"]: t["function"].get("parameters", {}).get("properties", {}) for t in tools}
    calls = []
    for block in _TC_BLOCK.findall(content):
        body = block.strip()
        name, args = "", None
        m = _TC_FUNC.search(body)
        if m:
            name = m.group(1)
            props = schema.get(name, {})
            args = {k: _coerce(v, props.get(k, {}).get("type", "string")) for k, v in _TC_PARAM.findall(m.group(2))}
        else:
            try:
                j = json.loads(body)
                name, args = str(j.get("name") or ""), j.get("arguments", j.get("parameters", {}))
                if isinstance(args, str):
                    args = json.loads(args)
            except (ValueError, AttributeError):
                continue
        if name in schema and isinstance(args, dict):
            calls.append({"id": f"call_{int(time.time() * 1000) % 10**9}_{len(calls)}", "type": "function",
                          "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}})
    if not calls:
        return content, []
    return content[:content.index("<tool_call>")].strip(), calls


# ── HTTP ──
def _http() -> httpx.Client:
    """共用連線。逾時或憑證驗證的設定在畫面上改過就換一個新的。"""
    global _client, _client_key
    key = (cfg("DECK_LLM_TIMEOUT") or 600, cfg("LITELLM_SSL_VERIFY"))
    with _client_lock:
        if _client is None or _client_key != key:
            _client, _client_key = httpx.Client(timeout=httpx.Timeout(key[0], connect=15), verify=key[1]), key
        return _client


def _err_text(status: int, body: str) -> str:
    try:
        j = json.loads(body)
        e = j.get("error", j) if isinstance(j, dict) else j
        return str(e.get("message") if isinstance(e, dict) and e.get("message") else e)[:600]
    except Exception:
        return (body or "")[:600]


class _Reply:
    def __init__(self, status, body="", data=None, cost=0.0):
        self.status, self.body, self.data, self.cost = status, body, data, cost


def _cost(headers) -> float:
    try:
        return float(headers.get("x-litellm-response-cost") or 0)
    except ValueError:
        return 0.0


def _send_plain(url, payload, headers) -> _Reply:
    r = _http().post(url, json=payload, headers=headers)
    if r.status_code >= 400:
        return _Reply(r.status_code, r.text)
    try:
        return _Reply(r.status_code, data=r.json(), cost=_cost(r.headers))
    except Exception:
        return _Reply(502, "回應不是 JSON：" + (r.text or "")[:300])


def _send_stream(url, payload, headers) -> _Reply:
    """用串流發同一個請求，收完後組回一般（非串流）的回覆，含 usage 與 tool_calls。"""
    payload = dict(payload, stream=True, stream_options={"include_usage": True})
    content, reasoning, calls, finish, usage = [], [], {}, "", {}
    with _http().stream("POST", url, json=payload, headers=headers) as r:
        if r.status_code >= 400:
            return _Reply(r.status_code, r.read().decode("utf-8", "replace"))
        cost = _cost(r.headers)
        for line in r.iter_lines():
            if not line.startswith("data:"):
                continue
            raw = line[5:].strip()
            if raw == "[DONE]":
                break
            try:
                chunk = json.loads(raw)
            except ValueError:
                continue
            if chunk.get("usage"):
                usage = chunk["usage"]
            for ch in chunk.get("choices") or []:
                d = ch.get("delta") or {}
                if d.get("content"):
                    content.append(d["content"])
                if d.get("reasoning_content") or d.get("reasoning"):
                    reasoning.append(d.get("reasoning_content") or d.get("reasoning"))
                for tc in d.get("tool_calls") or []:
                    slot = calls.setdefault(tc.get("index", 0), {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                    if tc.get("id"):
                        slot["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        slot["function"]["name"] += fn["name"]
                    if fn.get("arguments"):
                        slot["function"]["arguments"] += fn["arguments"]
                    for k, v in tc.items():              # 供應商附加欄位（例如 Gemini 的 thought signature）原樣保留
                        if k not in ("index", "id", "type", "function"):
                            slot[k] = v
                if ch.get("finish_reason"):
                    finish = ch["finish_reason"]
    msg = {"role": "assistant", "content": "".join(content) or None}
    if reasoning:
        msg["reasoning_content"] = "".join(reasoning)
    if calls:
        msg["tool_calls"] = [calls[i] for i in sorted(calls)]
    return _Reply(200, data={"choices": [{"message": msg, "finish_reason": finish}], "usage": usage}, cost=cost)


def _send(url, payload, headers, model, tries: int = 3) -> _Reply:
    """送出；暫時性失敗（連線中斷、429、5xx）重試。照該模型定案的走法選串流或非串流。"""
    last = ""
    for i in range(tries):
        try:
            fn = _send_stream if _reply_mode.get(model) == "stream" else _send_plain
            rep = fn(url, payload, headers)
            if rep.status not in (429, 500, 502, 503, 504) or i == tries - 1:
                return rep
            last = f"HTTP {rep.status}：{_err_text(rep.status, rep.body)}"
        except httpx.HTTPError as e:
            last = f"{type(e).__name__}: {e}"
            if i == tries - 1:
                raise LLMError(f"連不到 LiteLLM（{url}）：{last}") from e
        log.warning("[LLM] %s 呼叫失敗（第 %d 次）：%s → 重試", model, i + 1, last)
        time.sleep(2 * (i + 1) ** 2)
    raise LLMError(f"LiteLLM 呼叫失敗：{last}")


def _misplaced(data) -> bool:
    """非串流回覆是不是「content 空、沒有工具呼叫、reasoning_content 有字」。"""
    try:
        msg = data["choices"][0]["message"] or {}
    except (KeyError, IndexError, TypeError):
        return False
    if (msg.get("content") or "").strip() or msg.get("tool_calls"):
        return False
    return bool((msg.get("reasoning_content") or msg.get("reasoning") or "").strip())


def _blank(data) -> bool:
    """回覆是不是什麼都沒有：沒有文字、沒有工具呼叫，而且不是因為長度被截斷。"""
    try:
        ch = data["choices"][0]
        msg = ch.get("message") or {}
    except (KeyError, IndexError, TypeError, AttributeError):
        return False
    c = msg.get("content")
    if isinstance(c, list):
        c = "".join(p.get("text", "") for p in c if isinstance(p, dict))
    return not (c or "").strip() and not msg.get("tool_calls") and ch.get("finish_reason") != "length"


def chat(messages: list, tools: list | None, tags: list[str], end_user: str = "", model: str = "", stage: str = "agent") -> dict:
    """送一次 chat completion。回傳 {content, tool_calls, finish, usage, cost}。"""
    if not model:
        raise LLMError("尚未設定模型。請到「系統管理 → 系統設定」或 .env 設定 LITELLM_MODEL（地端）或 LITELLM_MODEL_CLOUD（雲端）。")
    url = chat_url()
    payload = {"model": model, "messages": messages, "max_tokens": max(512, cfg("DECK_MAX_TOKENS")), "tags": tags}
    if end_user:
        payload["user"] = end_user                       # End User：只放驗證過的帳號
    if tools:
        payload["tools"] = tools
    try:
        if cfg("DECK_TEMPERATURE"):
            payload["temperature"] = float(cfg("DECK_TEMPERATURE"))
    except ValueError:
        pass
    headers = {"Content-Type": "application/json"}
    if cfg("LITELLM_API_KEY"):
        headers["Authorization"] = "Bearer " + cfg("LITELLM_API_KEY")

    off = thinking_off(stage)
    thinking_keys = ()
    if off and model not in _no_thinking_fields:
        tf = _thinking_off_fields(model, cfg("LITELLM_API_BASE").rstrip("/"))
        thinking_keys = tuple(tf.keys())
        rep = _send(url, dict(payload, **tf), headers, model, tries=1)
        if rep.status >= 400:
            # 退一發：後端可能不收關 thinking 的欄位（或是只能在 thinking 模式運作的模型），拿掉重送
            log.warning("[LLM] %s 首發 HTTP %s（後端可能不收關 thinking 欄位 %s）：%s → 改不帶該欄位重試",
                        model, rep.status, list(thinking_keys), _err_text(rep.status, rep.body))
            rep = _send(url, payload, headers, model)
            if rep.status < 400:
                _no_thinking_fields.add(model)
        else:
            payload.update(tf)
    else:
        rep = _send(url, payload, headers, model)
    if rep.status >= 400:
        raise LLMError(f"LiteLLM 回 HTTP {rep.status}（model={model}）：{_err_text(rep.status, rep.body)}")

    # content 空、答案在 reasoning_content：改走串流取得答案；此模型之後一律走串流組回
    if _reply_mode.get(model) != "stream" and _misplaced(rep.data) and rep.data["choices"][0].get("finish_reason") != "length":
        try:
            fixed = _send_stream(url, payload, headers)
            m2 = (fixed.data or {}).get("choices", [{}])[0].get("message", {}) if fixed.status < 400 else {}
            if (m2.get("content") or "").strip() or m2.get("tool_calls"):
                _reply_mode[model] = "stream"
                log.warning("[LLM] %s 的非串流回覆把答案放在 reasoning_content（content 為空）→ 此模型之後一律走串流組回", model)
                fixed.cost = fixed.cost or rep.cost
                rep = fixed
        except httpx.HTTPError as e:
            log.warning("[LLM] %s 非串流回覆沒有 content，改走串流也失敗（%s）→ 沿用原回覆", model, e)

    # 走串流的模型回了一片空白（沒有文字、沒有工具呼叫、也不是被截斷）：後端的串流工具解析器偶爾會把
    # 「寫成文字的工具呼叫」（<tool_call>…）整段吞掉。改用非串流重拿一次——非串流會把那段文字原樣回來，下面的解析接得住。
    if _reply_mode.get(model) == "stream" and _blank(rep.data):
        try:
            alt = _send_plain(url, payload, headers)
            if alt.status < 400 and not _blank(alt.data):
                log.warning("[LLM] %s 的串流回覆是空的，改用非串流重拿到內容（串流解析器吞掉了工具呼叫）", model)
                alt.cost = (alt.cost or 0) + (rep.cost or 0)
                rep = alt
        except httpx.HTTPError as e:
            log.warning("[LLM] %s 串流回覆是空的，改非串流也失敗（%s）→ 沿用原回覆", model, e)

    try:
        choice = rep.data["choices"][0]
        msg = choice.get("message") or {}
    except Exception as e:
        raise LLMError(f"LiteLLM 回應格式不符：{str(rep.data)[:300]}") from e
    tool_calls = msg.get("tool_calls") or []
    content = msg.get("content")
    if isinstance(content, list):                        # 少數後端回分段內容
        content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    if not tool_calls and isinstance(content, str):
        content, tool_calls = parse_text_tool_calls(content, tools)
    if not content and not tool_calls and off:
        # 關了 thinking 時，那一欄就是答案本身；沒關時那是推理過程，不能拿來當答案
        content = msg.get("reasoning_content")
    return {"content": (content or "").strip(), "tool_calls": tool_calls,
            "finish": choice.get("finish_reason") or "", "usage": rep.data.get("usage") or {}, "cost": rep.cost}
