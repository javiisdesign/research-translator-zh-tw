# 論文翻譯整理工具

**把英文論文丟進來，幾分鐘後得到：重點摘要、中英對照閱讀、保留原本版面的中文 PDF。**

[![下載 Windows 版](https://img.shields.io/badge/%E4%B8%8B%E8%BC%89-Windows%20%E7%89%88-0078D4?style=for-the-badge&logo=windows&logoColor=white)](https://github.com/javiisdesign/research-translator-zh-tw/releases/download/v0.13.0/research-translator-zh-tw_v0.13.0_windows.zip)
[![下載 Mac 版](https://img.shields.io/badge/%E4%B8%8B%E8%BC%89-Mac%20%E7%89%88%EF%BC%88%E6%B8%AC%E8%A9%A6%E4%B8%AD%EF%BC%89-111111?style=for-the-badge&logo=apple&logoColor=white)](https://github.com/javiisdesign/research-translator-zh-tw/releases/download/v0.13.0/research-translator-zh-tw_v0.13.0_mac.zip)

支援 Windows 10 / 11、macOS 12 以上 ・ 需要 Python 3.11 以上 ・ [所有版本](../../releases) ・ author: Javiis & claude code

---

## ✨ 亮點

- **保留版面的中文 PDF**：譯文放回原本的位置，圖、公式、表格都不動；另附「左原文、右中文」對照 PDF
- **中英對照閱讀**：逐段左英右中，表格排成真正的表格，每一段、每一格都能單獨重翻
- **重點摘要＋名詞對照**：研究問題、方法、發現一頁看完；全文術語統一翻譯
- **圖片自動存下**：Figure 放回對照閱讀的原位，也能一次打包下載
- **用你已有的訂閱翻譯**：支援 Claude、ChatGPT、Gemini，不一定要另外付 API 費用
- **資料都在自己電腦**：論文、筆記存在本機，可匯出 Markdown 筆記到 Obsidian、Notion、Heptabase

---

## 🚀 三步驟開始使用

**1. 安裝 Python 3.11 以上**（已經有就跳過）

- Windows：到 [python.org](https://www.python.org/downloads/) 下載，安裝第一個畫面**勾選「Add python.exe to PATH」**
- Mac：到 [python.org](https://www.python.org/downloads/macos/) 下載「macOS 64-bit universal2 installer」（Mac 內建的 Python 太舊）

**2. 下載上面的 ZIP，解壓縮後雙擊安裝檔**

- Windows：雙擊 **`啟動.bat`**
- Mac：雙擊 **`啟動.command`**

會自動安裝需要的套件（約 1 到 5 分鐘），完成後會打開資料夾，並選取藍底「譯」字的「開啟論文翻譯工具」。

> **Mac 出現「無法打開」或「Apple 無法驗證」**：到「系統設定 → 隱私權與安全性」，拉到下面按「**強制打開**」。只需要做一次。

**3. 雙擊「開啟論文翻譯工具」**

工具會用瀏覽器打開。以後都直接雙擊它（Mac 可以拖到 Dock），不用再執行安裝檔。

> 關掉工具的瀏覽器分頁，程式就會結束，正在翻譯的論文也會中斷，下次開啟時會自動重新處理。

---

## 🔑 串接帳號：選擇翻譯方式

打開工具後，按右上角「**⚙ 設定**」，選一種翻譯方式。安裝、登入都在設定畫面上照步驟按按鈕完成，不用打指令。

### 建議的選擇

| 你的情況 | 建議 |
|---|---|
| 有 **Claude Pro / Max**、**ChatGPT Plus 以上**或 **Google AI Pro / Ultra** 訂閱 | 👉 **用訂閱翻譯**：用訂閱額度，不另外收費 |
| 沒有任何訂閱 | 👉 **Gemini API 金鑰**：到 [Google AI Studio](https://aistudio.google.com/apikey) 免費建立，有每日免費額度 |
| 想要穩定、不受訂閱額度限制 | Claude 或 OpenAI 的 API 金鑰，依用量付費（一篇約 US$0.02 到 1） |

### 怎麼串接

- **訂閱**：設定畫面會列出三個步驟，依序按按鈕
  1. 安裝 Node.js
  2. 一鍵安裝官方工具（Claude Code、Codex 或 Gemini CLI）
  3. 登入：瀏覽器會打開，用你的訂閱帳號登入
- **API 金鑰**：貼上金鑰，按「查詢模型」，工具會自動試出你的帳號能用哪些模型

### ⚠️ 記得確認模型

儲存前，請看一下設定裡選的**模型**是否適合你：

- **Claude 預設是品質最好的 Opus**，額度消耗最快；ChatGPT、Gemini 訂閱沒選的話由官方工具決定。常撞到使用上限時，改成小一級的模型（例如 Claude 的 Sonnet、Gemini 的 Flash）
- **金鑰方式只選標示可用的模型**：有些模型雖然列出來，免費額度卻不能用
- 各家的模型名稱、免費額度、訂閱方案經常調整，**換方案或隔一段時間再用時，請回設定確認一次**
- 按「儲存」時工具會實際試翻一小段，確定能用才會儲存；額度用完時預設會自動改用次一級模型繼續

> Gemini 訂閱只支援 Google AI Pro / Ultra；免費帳號、Google One、AI Plus 請改用 Gemini API 金鑰。免費額度的內容可能被 Google 用來改進服務，未公開的論文請留意。

---

## 📖 使用說明

### 加入論文

把 PDF 拖進虛線框，或貼上連結（arXiv、OpenReview 等能直接下載 PDF 的網址），按「開始處理」。一篇 20 頁的論文約 2 到 8 分鐘。

- 可以一次拖進多個 PDF，會一篇接一篇處理；處理中也能繼續加入
- 出版社網站（Elsevier、Wiley、Taylor & Francis 等）常擋自動下載，**請先用瀏覽器下載 PDF 再拖進來**

### 燈號

- **左側清單**：🟢 完成、🔵 處理中、🟡 有問題或有幾段沒翻到、🔴 已停止、⚪ 排隊中
- **右上角**：綠＝可以使用、黃＝還沒設定好、紅＝斷線

處理中或排隊中的論文可以按「■ 停止」。

### 整理論文

- 左側清單可以建立**分類資料夾**，把論文拖進去整理；刪除資料夾不會刪掉論文
- 沒分類的論文依加入日期分組；清單可以切換顯示「檔名／中文標題」、可以搜尋，也可以收合
- 點左上角「譯」回到首頁

### 重新翻譯

論文頁面右上角「↻ 重新翻譯 ▾」：

- **重翻某幾段**：在「對照閱讀」把滑鼠移到那一段，按右邊的 ↻，可以寫補充要求（例如「術語用『後設認知』」）
- **只重翻沒翻到的段落**：黃燈「有 N 段沒翻到」時用
- **整篇重新翻譯**：想換模型或版面很奇怪時用，會取代原本的結果

### 下載

右上角的下載選單可以下載中文版面 PDF、左右對照 PDF、Markdown 筆記、圖片，或全部打包成 ZIP。檔名會沿用原檔名，例如 `Smith2024_中文版面.pdf`。同一批的論文也能一次打包。

### 介面配色

右上角可以選淺色／深色／跟著系統，以及 8 種主要色彩。

---

## 目前的限制

- Linux 不支援；**Mac 版還在測試中**，遇到問題歡迎回報
- 掃描的圖片型 PDF 讀不到文字
- 中文 PDF 是「盡量接近」原版面：中文較長時字會縮小一些；行內公式會被換成譯文裡的文字
- 參考文獻不翻譯，節省額度
- 需要登入才能下載的論文，連結抓不到，請手動下載 PDF

## 常見問題

- **雙擊 `啟動.bat` 一閃就關掉**：沒裝 Python 或安裝時沒勾 PATH，重新安裝並勾選
- **顯示「還沒安裝好」或「尚未登入」**：到「設定」依步驟按「一鍵安裝」或「登入」
- **一鍵安裝 Node.js 失敗**：到 [nodejs.org](https://nodejs.org) 下載 LTS 版手動安裝，再重新打開設定
- **顯示「已達到使用上限」**：工具會先自動換小一級的模型；都用完就等幾小時，或換其他翻譯方式。OpenAI 顯示「帳戶餘額不足」要先儲值
- **顯示「API 金鑰無效」**：重新貼一次金鑰，注意前後不要有空白
- **換電腦或備份**：整個資料夾複製過去即可，論文都在 `data/` 裡

## 檔案說明

| 檔案 | 用途 |
|---|---|
| `啟動.bat`／`啟動.command` | Windows／Mac 第一次使用時雙擊，安裝執行環境 |
| `開啟論文翻譯工具` | 安裝完成後產生，之後雙擊它開啟工具 |
| `app.py`、`pipeline.py`、`translator.py`、`providers.py` | 程式本體 |
| `static/` | 網頁介面 |
| `tools/` | 安裝、打包用的小程式 |
| `data/` | 你的設定、金鑰與所有論文（自動建立，只存在你的電腦） |

## 版本說明

**v0.13（2026-12-02）**

- 新增 Mac 版（測試中）
- 下載檔分成 Windows 版、Mac 版

**v0.12（2026-12-02）：第一個上架版本**

- 支援 Windows 10 / 11
- 重點摘要、名詞對照、中英對照閱讀、保留版面的中文 PDF、圖片存檔
- 支援 Claude、ChatGPT、Gemini 的訂閱或 API 金鑰，額度用完自動換模型
- 分類資料夾、逐段重翻、批次處理、介面配色

## 授權與聲明

- 本專案以 **GNU AGPL-3.0** 授權釋出，見 [`LICENSE`](LICENSE)。使用的 PDF 套件 PyMuPDF 同樣是 AGPL-3.0
- 翻譯時，論文內容會傳送到你選擇的 AI 服務（Anthropic、OpenAI 或 Google），適用該服務的條款與隱私政策。未公開的論文請自行斟酌
- 請只翻譯你有權使用的論文，結果僅供個人學習與研究；轉載前請確認原文的著作權
- AI 翻譯可能有錯誤或遺漏，引用前請對照原文
