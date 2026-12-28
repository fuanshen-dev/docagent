# Token 身分驗證整合說明

本文件說明 Nexus 如何透過第三方 Bearer Token 驗證使用者身分，供其他系統整合時參考。

---

## 環境變數設定（.env）

| 變數 | 預設值 | 說明 |
|------|--------|------|
| `THIRD_PARTY_ME_URL` | `""` | 預設第三方身分驗證 API URL，**留空則停用** token 登入 |
| `THIRD_PARTY_ME_URL_MAP` | `""` | 多來源對照表（JSON dict），依請求來源自動選擇驗證 API，見下節 |
| `THIRD_PARTY_SSL_VERIFY` | `true` | SSL 憑證驗證；自簽憑證環境設為 `false`（目前為全域設定，對照表中所有端點共用） |

範例：
```env
THIRD_PARTY_ME_URL=https://your-domain.com/api/third_party/me
THIRD_PARTY_SSL_VERIFY=false
```

---

## 多來源自動對應（THIRD_PARTY_ME_URL_MAP）

同一個服務（pod）供多款主機／系統嵌入使用時，可依「請求從哪裡來」自動選擇對應的驗證 API。

```env
THIRD_PARTY_ME_URL_MAP={"dai111.yihshan.com": "https://dai111.yihshan.com/api/third_party/me", "daib": "https://daib.yihshan.com/api/third_party/me"}
```

- key 有兩種寫法（皆不分大小寫）：
  - **進入點網域**：比對 `X-Forwarded-Host`（優先，供反向代理／Ingress）與 `Host` header，不含 port。各來源需以不同網域連入服務才能區分；若都走同一個 `IP:port`（如 NodePort 直連），請改用 `?src=`。
  - **`src` 識別碼**：整合方開啟頁面時多帶 `?src=<識別碼>`，例如 `/?token=xxx&src=daib`。
- **決定優先序**：Host 對照 → `?src=` 對照 → 都查不到時退回 `THIRD_PARTY_ME_URL`。
- 對照表留空（預設）時行為與舊版完全相同。
- `src` 是呼叫方自報，但 token 仍必須通過「對應端點」的驗證才能取得身分，無法藉由亂填 `src` 冒用其他系統的帳號。
- 後端 log 會顯示實際採用的端點與比對依據：`third_party/me -> calling <url> (matched=host:dai111.yihshan.com)`。

---

## 使用方式

在瀏覽器開啟 Nexus 時，URL 帶入 `token` 參數：

```
http://<nexus-host>:5001/?token=<bearer-token>
```

可同時帶其他參數：

```
http://<nexus-host>:5001/?token=<bearer-token>&debug=1
```

---

## 驗證流程

```
GET /?token=<token>
        │
        ▼
後端呼叫第三方 API
GET {THIRD_PARTY_ME_URL}
Header: Authorization: Bearer <token>
        │
        ├─ HTTP 200 → 取得使用者資訊
        │       │
        │       ├─ account      → current_user（身分識別）
        │       └─ is_superuser → true  → 加入 FAQ_ADMIN_USERS（即時生效）
        │                         false → 若非 .env 設定的 admin，移除之
        │
        └─ 失敗 / 例外
                │
                ├─ URL 有 ?user= → 保持該值
                └─ 無            → current_user = "-"
```

---

## 第三方 API 規格

### Request

```
GET {THIRD_PARTY_ME_URL}
Accept: application/json
Authorization: Bearer <token>
```

### Response（HTTP 200）

```json
{
  "account": "01328",
  "username": "資訊部-沈福安",
  "is_superuser": true
}
```

| 欄位 | 型別 | 說明 |
|------|------|------|
| `account` | `string` | 使用者帳號，對應 Nexus 的 `current_user` |
| `is_superuser` | `boolean` | `true` → 授予 FAQ 管理員權限 |

> 回傳的完整 JSON 皆會傳至前端（瀏覽器 console `TOKEN_INFO.data`），可依需求擴充欄位。

---

## current_user 決定優先順序

| 條件 | current_user 來源 |
|------|------------------|
| token 驗證成功 | API 回傳 `account` |
| token 驗證失敗，URL 有 `?user=` | URL `user` 參數 |
| token 驗證失敗，無 `?user=` | `"-"` |
| 無 token，有 `?user=` | URL `user` 參數 |
| 無 token，無 `?user=` | `""` |

---

## 管理員權限來源

管理員帳號（`FAQ_ADMIN_USERS`）由以下兩者合併：

1. **`.env` 的 `FAQ_ADMIN_USERS`**（逗號分隔，重啟後永遠有效，無法透過 API 移除）
2. **`nexus_admin` 資料表**（可透過 `/admin/users` API 動態管理）
3. **`is_superuser=true`**（每次 token 驗證時即時設定，登出後依 DB 狀態決定）

### 管理員 API

```bash
# 列出所有管理員
GET /admin/users?user=<admin-account>

# 新增管理員
POST /admin/users?user=<admin-account>
Content-Type: application/json
{"account": "01328", "note": "沈福安"}

# 移除管理員（僅限 DB 中的，.env 設定不可刪）
DELETE /admin/users/01328?user=<admin-account>
```

---

## 前端 console 資訊

頁面載入後，瀏覽器 console 會顯示：

**驗證成功（綠底）：**
```
▼ 🔑 Token 驗證成功
    account:  01328
    完整資料: {account: "01328", is_superuser: true, ...}
```

**驗證失敗（紅底）：**
```
▼ 🔑 Token 驗證失敗
    current_user: -
```

---

## 後端 console 資訊

```
📌 URL 參數: {'token': '...', 'debug': '1'}
🔑 third_party/me → status=200
🔑 third_party/me → {'account': '01328', 'is_superuser': True}
👥 01328 is_superuser=True，已加入 FAQ_ADMIN_USERS
```
