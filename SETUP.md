# AI Workspace Agent Suite — 安裝與設定指南

本指南帶你把兩個 agent（退款郵件 / 行事曆）從零跑起來。
你已經有 **OpenAI API key**，所以重點放在 **環境安裝** 與 **Google Cloud OAuth**。

> 起始假設：乾淨環境（系統 Python 3.10、尚未裝 uv / workspace-cli / langchain）。
> 全程用 **uv** 管理 Python 版本、虛擬環境與套件（不用系統 pip / apt）。
> 若你的環境已裝好其中幾項，對應步驟可略過。

---

## 0. 安裝 uv

全程用 uv 管理 Python 版本、虛擬環境與套件，不用系統 pip / apt。

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
source ~/.bashrc          # 或重開終端機，讓 uv 進 PATH
uv --version
```

---

## 1. 用 uv 升級 Python + 建立虛擬環境

需求建議 Python 3.11+。直接用 uv 裝（不動系統 Python，也不需要 apt）：

```bash
cd ~/project2
uv python install 3.11          # uv 自帶下載並管理這個版本
uv venv --python 3.11           # 在 ./.venv 建立 3.11 虛擬環境
uv run python --version         # 應顯示 3.11.x
```

之後跑 Python 一律用 `uv run python ...`（會自動套用 `.venv`，不必先 activate）；
裝套件用 `uv pip ...`。

---

## 2. 安裝 workspace-mcp + workspace-cli

```bash
# 2a. clone MCP repo 並用 uv 安裝全域 CLI
cd ~/project2
git clone https://github.com/taylorwilsdon/google_workspace_mcp
cd google_workspace_mcp
uv tool install .               # 安裝全域指令 workspace-cli
workspace-cli --help            # 確認 CLI 裝好了
cd ~/project2

# 2b. 在 venv 裝 MCP server 套件
uv pip install workspace-mcp
```

---

## 3. 安裝 Python 套件

```bash
cd ~/project2
uv pip install -r requirements.txt
```

---

## 4. Google Cloud OAuth 設定（你目前缺這塊）

到 <https://console.cloud.google.com>，依序操作：

### 4-1 建立專案
- 左上角專案下拉 → **新增專案** → 取個名字（例如 `workspace-agent`）→ 建立。
- 記下 **Project ID**。

### 4-2 啟用 API
- 「API 和服務」→「程式庫」，分別搜尋並啟用：
  - **Gmail API**
  - **Google Calendar API**

### 4-3 設定 OAuth 同意畫面
- 「API 和服務」→「OAuth 同意畫面」
- User Type 選 **External（外部）** → 建立
- 填必填欄位（App 名稱、支援信箱、開發者信箱）
- **Test users（測試使用者）** → 加入你自己的 Google 帳號信箱
  （重要：未發布的 app 只有 test user 能授權）

### 4-4 設定 Scopes（權限範圍）
在同意畫面的 Scopes 步驟加入：
```
https://www.googleapis.com/auth/gmail.modify
https://www.googleapis.com/auth/gmail.send
https://www.googleapis.com/auth/calendar
https://www.googleapis.com/auth/calendar.events
```

### 4-5 建立 OAuth 憑證
- 「API 和服務」→「憑證」→「建立憑證」→ **OAuth 用戶端 ID**
- 應用程式類型選 **桌面應用程式（Desktop app）**
- 建立後複製 **Client ID** 與 **Client Secret**

---

## 5. 設定環境變數

複製範本並填入真實值：

```bash
cp .env.example .env
# 編輯 .env，填入 OPENAI_API_KEY / GOOGLE_OAUTH_CLIENT_ID / GOOGLE_OAUTH_CLIENT_SECRET
source .env
```

`.env` 內容（`.env.example` 已備好範本）：
```bash
export OPENAI_API_KEY=sk-...
export GOOGLE_OAUTH_CLIENT_ID=<your-client-id>.apps.googleusercontent.com
export GOOGLE_OAUTH_CLIENT_SECRET=<your-client-secret>
export GOOGLE_USER_EMAIL=<你的測試帳號>@gmail.com   # 見下方說明
export OAUTHLIB_INSECURE_TRANSPORT=1   # 僅限本機開發
```

> 📌 **`GOOGLE_USER_EMAIL` 很重要**：實測 workspace-mcp v1.21 的**每一個工具**都強制要
> `user_google_email` 參數，agent 與 CLI 都靠這個環境變數提供。請填你實際**完成瀏覽器
> 授權的那個 Google 帳號**。建議用**個人 @gmail.com 測試帳號**——學校 Workspace 帳號
> （如 `@mail.ntust.edu.tw`）常被管理員擋掉未驗證的第三方 app，授權會卡關。

> ⚠️ 絕不要把真實金鑰寫進程式碼或 commit 進 git。把 `.env` 加進 `.gitignore`。

---

## 6. 啟動 MCP server（workspace-cli 的前提）

> ⚠️ **重點**：`workspace-cli` 只是 HTTP 客戶端（預設連 `localhost:8000`，本專案在
> `.env` 用 `WORKSPACE_MCP_URL` 改成 **`localhost:48000`**）。它**不會自己啟動 server**，
> 你必須先把 server 用 HTTP 模式跑起來，否則會出現
> `Error: failed to list tools (RuntimeError)`。
>
> 📌 server 的埠由 `.env` 的 `WORKSPACE_MCP_PORT=48000` 決定（避開 8000 的衝突）。
> `source .env` 後，server 與 CLI 會自動都用 48000，無需額外參數。

**終端機 A**（保持開著，讓 server 一直跑）：
```bash
source .env
uvx workspace-mcp --single-user --transport streamable-http --tool-tier core --permissions gmail:send calendar:full
```

說明：
- OAuth 2.1 需要 HTTP transport，所以不能用 stdio。server 會聽 **48000** 埠
  （由 `.env` 的 `WORKSPACE_MCP_PORT` 決定）。
- `--permissions gmail:send calendar:full` 讓它**只請求 gmail + calendar 兩種 scope**
  （正好對應你在 4-2 啟用的兩個 API），避免去要 drive/docs 等你沒開的權限。
- 這個 server 身兼兩職：① 待會一次完成 Google 授權的入口；② 行事曆 agent
  CLI 工具的後端（`workspace-cli call` 連的就是它）。

---

## 7. 完成 Google 授權 + 驗證（跑 agent 前的關鍵步驟）

> 🔑 **必須先完成這一次授權，兩個 agent 才跑得動。** agent 自己 spawn 的 stdio server
> 一碰到未授權帳號就會報錯退出、來不及授權，所以**改用終端機 A 這個長駐 server 授權一次**，
> 憑證會快取在 `~/.google_workspace_mcp/credentials/`，之後兩個 agent 直接共用。

**終端機 B**（終端機 A 的 server 跑著的同時，另開一個）：

先載入環境變數，並列出工具（這步不需授權）：
```bash
source .env
workspace-cli list
```

觸發 Google 授權（`call` 用 `key=value`，且**每個工具都要帶 `user_google_email`**）：
```bash
workspace-cli call list_calendars user_google_email=$GOOGLE_USER_EMAIL
```

第一次執行會印出一長串 **`https://accounts.google.com/o/oauth2/auth?...`** 授權 URL
（redirect 指向 `localhost:48000`）。接著：

1. **複製整段 URL**（很長，從 `https://` 到結尾的 `login_hint=...` 全選）。
2. **在你筆電的瀏覽器打開它。** 你是 VSCode Remote-SSH，localhost 埠會自動轉發；
   不確定的話看 VSCode 下方 **「連接埠 / PORTS」** 分頁，確認有 `48000`，沒有就
   **Forward a Port → 48000**。
3. 用 **`$GOOGLE_USER_EMAIL` 那個帳號**登入 → 遇到「未驗證的應用程式」點
   **進階 → 繼續前往** → **所有權限全部保持勾選**後同意。
4. 瀏覽器跳轉到 `http://localhost:48000/oauth2callback...` 顯示成功 = 憑證已快取。
5. **回終端機 B 再跑一次同一行**，這次應回傳行事曆清單的 JSON（而不是又給 URL）：
   ```bash
   workspace-cli call list_calendars user_google_email=$GOOGLE_USER_EMAIL
   ```

成功回傳清單 = OAuth、Gmail/Calendar API、MCP 連線全通，可以跑 agent 了。

> ⚠️ 若出現 **`access_denied`**：你的帳號沒被加進 OAuth 同意畫面的 **Test users**（見 4-3）。
> 補加後重試。
>
> 📂 兩個快取別搞混：`~/.workspace-mcp/` 是 **workspace-cli ↔ server 的 MCP 層** token；
> agent 真正要的 **Google 憑證**在 `~/.google_workspace_mcp/credentials/`，就是這一步產生的。

---

## 8. 執行 Agent

> ✅ **前提：第 7 節的授權已完成**（`workspace-cli call list_calendars ...` 能回傳清單）。
> 沒先授權的話，agent 一碰工具就會報 `ACTION REQUIRED: Google Authentication Needed` 並退出。

關於要不要開著終端機 A：
- **退款 agent**：透過 stdio 自己 spawn server，**不需要**終端機 A，但仍要先完成第 7 節授權
  （它讀的是同一份 `~/.google_workspace_mcp/credentials/`）。
- **行事曆 agent**：CLI 快速工具（`workspace-cli call`）會連 `localhost:48000`，
  所以跑它時**請讓終端機 A 的 server 保持開著**。

> 用 `uv run python` 執行：它會自動套用專案的 `.venv`，不必先 `source` 啟動。

退款郵件 agent（不需要 HTTP server）：
```bash
uv run python refund_agent.py --dry-run
```
（`--dry-run` 只預覽不寄信，建議第一次先這樣跑；確認沒問題再拿掉旗標真寄。
`uv run python refund_agent.py --chat` 則進互動模式。）

行事曆 agent（CLI 工具需要終端機 A 的 server 跑著）：
```bash
uv run python calendar_agent.py --demo
```
（`uv run python calendar_agent.py` 不帶旗標則進互動模式，輸入 `demo` 也能跑示範。）

---

## ⚠️ 安全建議（強烈建議測試階段遵守）

1. **用測試用 Google 帳號**，不要接你的正式信箱 / 行事曆。
2. **退款 agent 第一次測試請用 `--dry-run`**：core tier 沒有草稿工具，所以安全閥做成
   `uv run python refund_agent.py --dry-run` ——它只會印出「準備寄出的回信」讓你檢查，
   完全不呼叫 `send_gmail_message`。確認內容正確後再拿掉 `--dry-run` 真寄。
3. 行事曆 agent 的刪除 / 修改已內建「需先確認」規則，但仍建議在測試帳號操作。
4. `OAUTHLIB_INSECURE_TRANSPORT=1` 只能用於本機開發，正式環境勿用。

---

## 疑難排解

| 症狀 | 可能原因 / 解法 |
|---|---|
| `workspace-cli: command not found` | uv tool 的 bin 不在 PATH；重開終端或 `source ~/.bashrc` |
| `Error: failed to list tools (RuntimeError)` | localhost:48000 沒有 server 在跑。先依第 6 節啟動 server，且確認 `.env` 已 `source`（含 `WORKSPACE_MCP_URL`）|
| 授權頁顯示「未驗證的應用程式」 | 正常，因為是 External 未發布；用 test user 帳號點「繼續」 |
| `403 access_denied` | 該 Google 帳號沒被加進 Test users（見 4-3） |
| `invalid_scope` | 同意畫面的 scopes 沒設齊（見 4-4） |
| `Missing required argument: user_google_email` | `call` 沒帶 `user_google_email=...`；每個工具都必須帶 |
| `ACTION REQUIRED: Google Authentication Needed` | 該帳號還沒完成第 7 節授權；照第 7 節在瀏覽器授權一次 |
| 授權後瀏覽器一直轉圈 / callback 連不上 | VSCode 沒轉發 48000；在 PORTS 分頁手動 Forward a Port → 48000 |
| `openai ... 429 insufficient_quota` | OpenAI 帳號沒額度；到 platform.openai.com/account/billing 加值，確認 key 屬於有額度的帳號 |
| agent 找不到工具 / build_agent 報 No tools matched | MCP server 的 `--tool-tier core` 沒載到該工具，或權限 scope 不符 |
| OpenAI 401 | `OPENAI_API_KEY` 沒 source 進來 |
