# LiteLLM 標籤格式規格

> 整理日期:2026-11-06。規則來源:`flow_libs/llm_tags.py`、`main.py` `new_run_id()`。
> 尚未對 `192.168.2.196:30002` 實測,導入前請先送一筆,再查 SpendLogs 確認。

每次 LLM 呼叫送一組 `前綴:值` 字串到 LiteLLM,其他系統照此格式送,用量就能和 AGF 用同一套方式歸戶。

位址:`http://192.168.2.196:30002/v1/chat/completions`

## 傳送方式

| 資料 | 位置 | 格式 |
|---|---|---|
| 標籤(建議) | body `metadata.tags` | JSON 字串陣列,可放 UTF-8 原文 |
| 標籤(替代) | header `x-litellm-tags` | 逗號分隔,只能 ASCII,中文要 percent-encode |
| 執行人 | header `x-litellm-end-user-id` | 工號,ASCII |

標籤只選一個位置送。依 2026-09-29 的實測,兩邊都送會存成兩份。

## 標籤清單

格式是 `前綴:值`,順序不影響。下表是 AGF 的組裝順序,沒有值的標籤直接省略:

| 標籤 | 意義 | 值的範例 |
|---|---|---|
| `flow:` | 流程名稱 | `flow:00_fai_出貨FAI審查` |
| `run:` | 單次執行 ID,用量對帳靠它 | `run:20261106-143012-057` |
| `user:` | 認證身分,由伺服器解出 | `user:01395`、`user:schedule`、`user:watcher` |
| `acct:` | 呼叫端自報的帳號 | `acct:01395` |
| `ip:` | 呼叫端來源 IP,排程和監看沒有 | `ip:10.0.0.1` |
| `node:` | 流程內的節點 ID | `node:4` |
| `lib:` | 發出呼叫的函式庫 | `lib:dwg_ocr` |
| `op:` | 操作類型 | `op:ocr` |

- `run:` 格式為 `YYYYMMDD-HHMMSS-mmm`(毫秒)。
- 自訂標籤可以另外加,例如 `env:prod`,程式不限制前綴。

## 字元規則

| 規則 | 處理方式 |
|---|---|
| 逗號 | 值裡的 `,` 換成 `;` |
| 前後空白 | 去除 |
| 長度 | 原文最多 120 字元 |
| 非 ASCII | 編碼後最多 360 字元,約等於 40 個中文字 |
| header 編碼 | Python `quote(s, safe=":;_-./*()[]")` |
| 重複標籤 | 去除,保留第一次出現的順序 |
| 控制字元 | AGF 的組標籤程式沒有過濾,其他系統不要放換行或 tab |

AGF 的中文標籤是從 header 字串解碼後再放進 body,所以 40 字的上限在 body 也存在。其他系統直接送 body 時不受這個限制,但建議比照,方便統一查詢。

## 完整範例

```bash
curl -X POST "http://192.168.2.196:30002/v1/chat/completions" \
  -H "Authorization: Bearer $LITELLM_KEY" \
  -H "x-litellm-end-user-id: 01395" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "<模型名稱>",
    "messages": [{"role": "user", "content": "..."}],
    "metadata": {"tags": ["flow:00_fai_出貨FAI審查", "run:20261106-143012-057",
                          "user:01395", "lib:my_lib", "op:call"]}
  }'
```

## 查詢

```sql
-- 查某次執行的用量;一定要帶 startTime,request_tags 沒有索引
SELECT end_user, model, total_tokens, spend
FROM "LiteLLM_SpendLogs"
WHERE "startTime" >= now() - interval '7 days'
  AND request_tags @> '["run:20261106-143012-057"]'::jsonb;
```

End User 欄位、外部呼叫 AGF 的方式與中文標籤解碼,見 [LITELLM_END_USER.md](LITELLM_END_USER.md)。
