# 關閉 LLM Thinking（reasoning）實作說明

本文件整理本專案「關 thinking」的所有可行寫法、已知地雷與現行實作分布，供 RD 新增節點 / 函式庫時參考。

**核心結論：沒有一組欄位能通吃所有端點。** 必須依 `model` 與 `api_base` 分辨後送對應欄位，
標準實作是 `nodes.py:_thinking_off_fields(model, api_base)`，新程式一律複用此邏輯，**不要自己硬編單一欄位**。

---

## 為什麼要關

- 省 token 與延遲：OCR / 結構化擷取這類「照實抄」的工作不需要推理。
- 避免回應被吃光：thinking 會佔用 `max_tokens`。曾發生 `orient_fix._post_vl` 硬編 `max_tokens=32`
  且對 Gemini 用錯欄位（送了 Qwen 式的 `chat_template_kwargs`，對 Gemini 無效）→ 思考吃光額度 →
  `content` 回空 → 判方向失敗、圖沒轉正。
- 關了 thinking 仍要留足 `max_tokens`（**≥512**），不可為了省錢設極小值。

---

## 一、三種欄位方案

判斷順序由上而下，命中即回傳，**互斥不併送**。

| # | 判斷條件 | 送出的 payload 欄位 |
|---|----------|---------------------|
| 1 | `api_base` 含 `generativelanguage`（Google 原生 OpenAI 相容端點） | `{"reasoning_effort": "none", "extra_body": {"google": {"thinking_config": {"thinking_budget": 0}}}}` |
| 2 | `model` 含 `gemini`（走 litellm proxy 或其他 OpenAI 相容端點） | `{"reasoning_effort": "disable"}` |
| 3 | 其餘（vLLM / TGI / Ollama，如 Qwen3、DeepSeek-R1） | `{"chat_template_kwargs": {"enable_thinking": False}}` |

標準實作（`nodes.py:493`）：

```python
def _thinking_off_fields(model, api_base):
    """關閉 thinking 時要併進 OpenAI 相容 payload 的欄位，依端點/模型自動分辨。
    api_base 傳完整 url 也可（只比對是否含 generativelanguage）。"""
    m = (model or "").lower()
    b = (api_base or "").lower()
    if "generativelanguage" in b:
        # Google 原生端點：reasoning_effort=none + 頂層 extra_body.google（雙保險）
        return {"reasoning_effort": "none",
                "extra_body": {"google": {"thinking_config": {"thinking_budget": 0}}}}
    if "gemini" in m:
        # gemini 模型但走別的 OpenAI 相容端點（litellm proxy 等）：用 litellm 的 disable 值。
        # litellm proxy 不認得頂層 extra_body.google，送了會 4xx/5xx，故不送。
        return {"reasoning_effort": "disable"}
    return {"chat_template_kwargs": {"enable_thinking": False}}
```

使用方式：

```python
payload = {"model": model, "messages": msgs, "temperature": 0, "max_tokens": 4096}
if not enable_thinking:
    payload.update(_thinking_off_fields(model, api_base))
```

---

## 二、已知地雷（逐條，實測結果）

| 情境 | 現象 | 對策 |
|------|------|------|
| litellm 上的 Gemini 送 `reasoning_effort="none"` | HTTP 500 `litellm.APIConnectionError: Invalid reasoning effort: none` | 改送 `"disable"`（litellm 對 Gemini 只認 `disable/low/medium/high`） |
| litellm 上的 Gemini 送 `thinking={"type":"disabled"}` | 不生效，仍會思考、`content` 回空 | 改用 `reasoning_effort="disable"` |
| litellm proxy 收到頂層 `extra_body.google` | 4xx / 5xx | 只有 `generativelanguage` 原生端點才送這個欄位 |
| vLLM（`hosted_vllm`，如 TYS-VL1）送 `reasoning_effort="disable"` | HTTP 400 | vLLM 只吃 `none / minimal / low…`；正解是走方案 3 的 `chat_template_kwargs` |
| Gemini 對 Qwen 式 `chat_template_kwargs` | 無效（靜默不生效，不會報錯） | 依端點分辨，別通用一種寫法 |
| **thinking-only 模型**（如 `Gemini-3.1-pro-preview`）送 `reasoning_effort="disable"` | HTTP 400 `Budget 0 is invalid. This model only works in thinking mode.` | **關不掉**。節點面板把 `enable_thinking` 開著，或模型池只放可關 thinking 的 flash 系 |
| 關了 thinking 但 `max_tokens` 設太小 | 回應為空 | `max_tokens` ≥ 512 |
| 短答落在 `reasoning_content`，`content` 為 `None` | 解析拿到 `None` | 解析寫成 `msg.get("content") or msg.get("reasoning_content")` |

> Gemini 2.5 系列補充：Flash / Flash-Lite 可關；**2.5 Pro 有最低 budget，無法完全關**。

---

## 三、兩種容錯退版機制

欄位判斷再準，也擋不住後端版本差異。現行有兩套 fallback。

### 1. 退一發（`nodes.py`，OCR / LLM 節點）

首發回 ≥400 **且** 這次 payload 有加關 thinking 的欄位 → 拿掉那些 key 重送一次，並記 log 說明原因。

```python
thinking_keys = ()
if not enable_thinking:
    tf = _thinking_off_fields(model, api_base)
    payload.update(tf)
    thinking_keys = tuple(tf.keys())

r = client.post(url, json=payload, headers=headers)
if r.status_code >= 400 and thinking_keys:
    log(f"  ⚠ 首發 HTTP {r.status_code}（後端可能不收關 thinking 欄位 {list(thinking_keys)}）→ 改不帶該欄位重試")
    p2 = {k: v for k, v in payload.items() if k not in thinking_keys}
    r = client.post(url, json=p2, headers=headers)
```

實際位置：`nodes.py:1432`（LLM）、`nodes.py:1685`（OCR）。

### 2. 候選清單依序試（`flow_architect._think_variants`）

由嚴到寬四組，遇 400 且回應 body 提到 `reasoning_effort` / `chat_template_kwargs` 就換下一組：

```python
return [_thinking_fields(pf),                                 # 依端點挑的那組
        {"reasoning_effort": "none"},                          # vLLM 吃 none
        {"chat_template_kwargs": {"enable_thinking": False}},   # Qwen 式
        {}]                                                    # 完全不送，交給端點預設
```

最後一組刻意留空 —— 頂多多花點 token，不會失敗。適合「跑不完會整條流程失敗」的場景。

---

## 四、開關來源

| 層級 | 位置 | 說明 |
|------|------|------|
| 節點面板 | `enable_thinking` 屬性 | 預設 `"false"`；判定寫法 `str(props.get("enable_thinking", "false")).strip().lower() not in ("false","no","off","0")` |
| 函式庫常數 | `dwg_ocr.ENABLE_THINKING`、`pcb_layerdiff._THINKING_MODE` | lib 內部自控，走 DB 熱更新 |

節點層另有 metadata 可供前端顯示實際採用的方案：

```python
set_meta("thinking", enable_thinking)
if not enable_thinking:
    set_meta("thinking_off_via", "gemini(reasoning_effort)" if is_gemini else "vllm(chat_template_kwargs)")
```

---

## 五、現行實作分布

同一份邏輯被複製到多處。**修改時要一起改，否則行為分歧。**

### 自帶 `_thinking_off_fields`（檔案版）

| 檔案 | 與標準版一致 |
|------|--------------|
| `nodes.py:493` | ✅ 標準版（其餘應以此為準） |
| `flow_libs/doc_ocr.py:118` | ✅ |
| `flow_libs/dwg_ocr.py:157` | ✅ |
| `flow_libs/orient_fix.py:126` | ✅ |
| `flow_libs/spec_rebubble.py:124` | ✅ |
| `flow_libs/bar_count.py:585` | ⚠ 見下方不一致 1 |
| `flow_libs/d2to3.py:139` | ⚠ 見下方不一致 1 |

### 借用他人實作

- `flow_libs/spec_notes.py` → `dwg["_thinking_off_fields"](model, api)`（透過 `load_lib("dwg_ocr")`）

### DB `code_libs` 內嵌自己版本

`cut_layers`、`form3_cv`、`flow_architect`、`pcb_layerdiff`、`spec_rebubble_node` 等。
**DB 版才是實際執行的版本**（`settings.load_lib()` 讀 `code_libs` 表，不讀檔案），
檔案版與 DB 版可能不同步，排查問題時以 DB 為準。

### 已知不一致

**不一致 1 — `bar_count` / `d2to3` 的 Google 原生分支**

```python
# 這兩支的寫法（少了 reasoning_effort，且比對字串較嚴）
if "generativelanguage.googleapis.com" in b:
    return {"extra_body": {"google": {"thinking_config": {"thinking_budget": 0}}}}
```

兩個差異：
1. 少送 `reasoning_effort: "none"`，只剩 `extra_body` 單保險。
2. 比對 `generativelanguage.googleapis.com`（完整網域）而非 `generativelanguage`；
   端點若寫成子網域或經 proxy 改寫路徑，會掉進 `gemini` 或 vLLM 分支。

**不一致 2 — `flow_architect._thinking_fields` 非 Google 分支是「兩個一起送」**

```python
return {"reasoning_effort": "disable",
        "chat_template_kwargs": {"enable_thinking": False}}
```

與其他版的「互斥二選一」相反，設計上靠 `_think_variants` 的退版機制兜底。
單獨抄這段到沒有退版機制的地方會踩雷。

---

## 六、新增程式的建議做法

1. **優先複用**，不要再複製第八份：
   ```python
   import settings
   dwg = settings.load_lib("dwg_ocr")
   payload.update(dwg["_thinking_off_fields"](model, api_base))
   ```
   （`spec_notes` 就是這樣做的。走 DB 熱更新，改一處全部生效。）
2. 非得自帶時，**照抄 `nodes.py:493` 的標準版**，含判斷字串 `generativelanguage`（不要加網域尾巴）。
3. 一定要搭配「退一發」或 `_think_variants`，別讓關 thinking 的欄位成為整條流程的單點失敗。
4. `max_tokens` ≥ 512；回應解析寫 `content or reasoning_content`。
5. 模型池（`llm_profile_pool`）若混有 thinking-only 模型，關 thinking 會在抽到該模型時 400。
   要嘛池子只放可關的，要嘛把 `enable_thinking` 開著。

---

## 七、除錯 checklist

回應為空或 HTTP 4xx/5xx 時，依序確認：

1. 節點 log 的 `thinking_off_via` / `端點=` 顯示的是哪一組方案？與模型實際後端相符嗎？
2. 錯誤 body 有沒有出現 `Invalid reasoning effort` / `Budget 0 is invalid` / `reasoning_effort`？
   - `Invalid reasoning effort: none` → 該端點要 `disable`
   - `Budget 0 is invalid` → thinking-only 模型，改開 thinking
3. `max_tokens` 是不是設太小？
4. `content` 是不是 `None` 而內容在 `reasoning_content`？
5. 跑的是 DB lib 還是檔案版？`SELECT content FROM code_libs WHERE name='<lib>'` 才是實際執行的那份。
6. `:30001` 是 litellm proxy，底層模型可用 `/v1/model/info` 查（`supports_vision` 欄位對 vLLM 會是 `None`，不可信）。
