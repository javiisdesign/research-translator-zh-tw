"""呼叫 AI（Claude、ChatGPT 或 Gemini）：論文摘要整理 + 分段翻譯成繁體中文。"""
from __future__ import annotations

import json
import re
import os
import shutil
import subprocess
import tempfile
import threading
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

import providers


RETRANSLATE_CHUNK = 12  # 重翻段落時，一次請 AI 翻幾段


class _LazyAnthropic:
    """anthropic 套件有上千個小檔案，剛開機時光載入就要 5 到 40 秒，拖慢工具開啟。
    只有「Claude API 金鑰」這個翻譯方式會用到，所以等真的用到時才載入。"""

    def __getattr__(self, name):
        import anthropic as real
        globals()["anthropic"] = real
        return getattr(real, name)


anthropic = _LazyAnthropic()

MODELS = {
    "claude-opus-5-5": {"name": "Claude Opus 5.5（品質最好，預設）", "in": 4.0, "out": 20.0},
    "claude-sonnet-5-5": {"name": "Claude Sonnet 5.5（較便宜）", "in": 2.0, "out": 10.0},
    "claude-haiku-5-5": {"name": "Claude Haiku 5.5（最便宜、最快）", "in": 0.10, "out": 0.50},
}
DEFAULT_MODEL = "claude-opus-5-5"

SYSTEM = (
    "你是專業的學術論文譯者與研究助理，讀者是使用繁體中文（台灣）的研究者。"
    "翻譯時忠於原意、用語符合台灣學術慣例，句子要通順自然，不要逐字硬譯。"
    "數學符號、公式、變數名稱、引用標記（如 [12]、(Smith et al., 2020)）、程式碼與網址保持原樣。"
    "常見專有名詞第一次出現時可在中文後以括號附上英文原文，例如「注意力機制（attention）」。"
)

SUMMARY_SCHEMA = {
    "type": "object",
    "properties": {
        "title_zh": {"type": "string", "description": "論文標題的繁中翻譯"},
        "one_liner": {"type": "string", "description": "一句話說明這篇論文做了什麼"},
        "research_question": {"type": "string"},
        "method": {"type": "string", "description": "方法重點，可用多句"},
        "findings": {"type": "array", "items": {"type": "string"}, "description": "主要結果，每點一句"},
        "contributions": {"type": "array", "items": {"type": "string"}},
        "limitations": {"type": "array", "items": {"type": "string"}},
        "keywords": {"type": "array", "items": {"type": "string"}},
        "glossary": {
            "type": "array",
            "description": "這篇論文的關鍵專有名詞與建議譯名，約 10 到 25 個",
            "items": {
                "type": "object",
                "properties": {
                    "en": {"type": "string"},
                    "zh": {"type": "string"},
                    "note": {"type": "string", "description": "一句話解釋"},
                },
                "required": ["en", "zh", "note"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["title_zh", "one_liner", "research_question", "method", "findings",
                 "contributions", "limitations", "keywords", "glossary"],
    "additionalProperties": False,
}

TRANSLATE_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "string"}, "zh": {"type": "string"}},
                "required": ["id", "zh"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["items"],
    "additionalProperties": False,
}


BACKENDS = {
    "claude_code": "Claude 訂閱（Pro / Max）",
    "api": "Claude API 金鑰",
    "codex": "ChatGPT 訂閱（Plus / Pro 等）",
    "openai": "OpenAI API 金鑰",
    "gemini_cli": "Gemini 訂閱（Google AI Pro / Ultra）",
    "gemini": "Gemini API 金鑰（有免費額度）",
}
SUBSCRIPTION = {"claude_code", "codex", "gemini_cli"}   # 用訂閱帳號，透過官方命令列工具
KEYED = {"api": "api_key", "openai": "openai_key", "gemini": "gemini_key"}  # 用 API 金鑰，存在設定裡的欄位
CLAUDE = {"claude_code", "api"}


class StoppedError(Exception):
    """使用者按了停止。"""


class Translator:
    def __init__(self, api_key: str | None, model: str = DEFAULT_MODEL, backend: str = "api",
                 fallbacks: list[str] | None = None, on_switch=None):
        self.backend = backend if backend in BACKENDS else "api"
        self.key = api_key
        self.client = anthropic.Anthropic(api_key=api_key or None, max_retries=4) if self.backend == "api" else None
        # Claude 的模型固定三種；ChatGPT、Gemini 的模型名稱由使用者在設定裡選（空白＝用該工具的預設模型）
        self.model = (model if model in MODELS else DEFAULT_MODEL) if self.backend in CLAUDE else (model or "")
        self.usage = {"input": 0, "output": 0}
        self._lock = threading.Lock()
        # 額度用完時依序改用的次一級模型；換過的紀錄給使用者看
        self.fallbacks = [m for m in (fallbacks or []) if m != self.model]
        self.switches: list[dict] = []
        self._by_model: dict[str, list[int]] = {}
        self.on_switch = on_switch

    # ---------------------------------------------------------- core call
    def _call(self, prompt: str, schema: dict, max_tokens: int = 32000, effort: str = "medium") -> dict:
        while True:
            model = self.model
            try:
                return self._call_once(prompt, schema, max_tokens, effort, model)
            except Exception as e:
                if not self._switch(model, e):
                    raise

    def _switch(self, failed: str, e: Exception) -> bool:
        """額度用完（或模型不能用）時改用下一個模型。回傳 True 表示可以重試。"""
        if not quota_exhausted(e):
            return False
        with self._lock:
            if self.model != failed:  # 其他段落已經換過了，直接用新的重試
                return True
            if not self.fallbacks:
                return False
            new = self.fallbacks.pop(0)
            self.switches.append({"from": failed, "to": new, "reason": str(e)[:200]})
            self.model = new
        if self.on_switch:
            try:
                self.on_switch(failed, new)
            except Exception:
                pass
        return True

    def _call_once(self, prompt: str, schema: dict, max_tokens: int, effort: str, model: str) -> dict:
        if self.backend == "claude_code":
            data, usage = claude_code_call(prompt, schema, model, effort)
        elif self.backend == "codex":
            data, usage = providers.codex_call(prompt, schema, model, SYSTEM)
        elif self.backend == "gemini_cli":
            data, usage = providers.gemini_cli_call(prompt, schema, model, SYSTEM)
        elif self.backend == "openai":
            data, usage = providers.openai_call(self.key, model, prompt, schema, SYSTEM)
        elif self.backend == "gemini":
            data, usage = providers.gemini_call(self.key, model, prompt, schema, SYSTEM)
        if self.backend != "api":
            with self._lock:
                self.usage["input"] += usage[0]
                self.usage["output"] += usage[1]
            return data
        kwargs = dict(
            model=model,
            max_tokens=max_tokens,
            system=SYSTEM,
            messages=[{"role": "user", "content": prompt}],
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        )
        if model != "claude-haiku-5-5":
            # 若主要模型婉拒（安全分類器誤判），由伺服器自動改用備援模型完成
            kwargs.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        with self.client.beta.messages.stream(**kwargs) as stream:
            msg = stream.get_final_message()
        with self._lock:
            self.usage["input"] += msg.usage.input_tokens or 0
            self.usage["output"] += msg.usage.output_tokens or 0
            u = self._by_model.setdefault(model, [0, 0])
            u[0] += msg.usage.input_tokens or 0
            u[1] += msg.usage.output_tokens or 0
        if msg.stop_reason == "refusal":
            raise RuntimeError("模型婉拒處理這段內容")
        if msg.stop_reason == "max_tokens":
            raise RuntimeError("輸出長度超過上限")
        text = next(b.text for b in msg.content if b.type == "text")
        return json.loads(text)

    def cost_usd(self) -> float | None:
        if self.backend != "api":
            return None  # 訂閱額度不另外計費；OpenAI、Gemini 的價格常變動，改到它們的後台看
        # 中途換過模型的話，各模型的用量分開計價
        return sum(i / 1e6 * MODELS[m]["in"] + o / 1e6 * MODELS[m]["out"]
                   for m, (i, o) in self._by_model.items() if m in MODELS)

    # ---------------------------------------------------------- summary
    def summarize(self, full_text: str) -> dict:
        prompt = (
            "以下是一篇學術論文從 PDF 擷取出的全文（可能有斷行或公式亂碼）。"
            "請用繁體中文整理成結構化筆記，幫助讀者在幾分鐘內掌握重點，"
            "並列出關鍵專有名詞的建議譯名，之後的全文翻譯會依照這份詞彙表。\n\n"
            f"<paper>\n{full_text}\n</paper>"
        )
        return self._call(prompt, SUMMARY_SCHEMA, max_tokens=16000)

    # ---------------------------------------------------------- translation
    def translate_blocks(self, blocks: list[dict], glossary: list[dict] | None = None,
                         progress=None, workers: int = 4, chunk_chars: int = 6000,
                         should_stop=None) -> dict[str, str]:
        """blocks: [{id, text, kind}] → {id: 中文}"""
        chunks, cur, size = [], [], 0
        for b in blocks:
            if cur and size + len(b["text"]) > chunk_chars:
                chunks.append(cur)
                cur, size = [], 0
            cur.append(b)
            size += len(b["text"])
        if cur:
            chunks.append(cur)

        gloss = ""
        if glossary:
            gloss = "請統一使用以下譯名：\n" + "\n".join(f"- {g['en']} → {g['zh']}" for g in glossary) + "\n\n"

        result: dict[str, str] = {}
        done = 0

        def work(chunk):
            payload = [{"id": b["id"], "type": b.get("kind", "body"), "text": b["text"]} for b in chunk]
            prompt = (
                gloss
                + "把下列論文段落逐一翻譯成繁體中文。每個 id 都要回傳一筆，id 原樣保留，不要合併或拆分段落。"
                "每一筆只翻譯它自己的 text，不要把前後段的內容移進來或移出去；被切斷的半句話就只翻那半句。"
                "text 裡如果有「⟦接續⟧」記號，代表段落在那裡跨頁，譯文要在對應的位置原樣保留這個記號。"
                "type 為 heading 的是標題，譯得簡短；caption 是圖表說明，保留開頭的「Figure 1」這類編號並譯為「圖 1」「表 1」；"
                "cell 是表格裡的一格，譯得精簡（中文不要比原文長），數字、符號、統計量照抄。"
                "如果段落只是作者姓名、單位、Email 或無意義的碎片，照抄原文。\n\n"
                + json.dumps(payload, ensure_ascii=False)
            )
            data = self._call(prompt, TRANSLATE_SCHEMA, effort="low")  # 翻譯不需要深度推理，省時省錢
            return {it["id"]: clean_zh(it["zh"]) for it in data["items"]}

        errors = []
        ex = ThreadPoolExecutor(max_workers=workers)
        try:
            futs = {ex.submit(work, c): c for c in chunks}
            for f in as_completed(futs):
                try:
                    result.update(f.result())
                except Exception as e:  # 一段失敗不影響其他段
                    errors.append(str(e))
                done += 1
                if progress:
                    progress(done, len(chunks))
                if should_stop and should_stop():
                    raise StoppedError()
        finally:
            # 停止時取消還沒開始的段落，不再繼續用額度
            ex.shutdown(wait=False, cancel_futures=True)
        # 有些批次失敗（例如逾時、格式錯誤）：把沒翻到的段落拆小一點再試一次
        left = [b for b in blocks if b["id"] not in result]
        if left and not (should_stop and should_stop()):
            for i in range(0, len(left), 8):
                try:
                    result.update(work(left[i:i + 8]))
                except Exception as e:
                    errors.append(str(e))
        if errors and not result:
            raise RuntimeError(errors[0])
        return result


    def retranslate(self, blocks: list[dict], glossary: list[dict] | None = None, note: str = "",
                    chunk: int = 0, progress=None) -> dict[str, str]:
        """使用者覺得翻得不好的段落重翻一次。
        blocks: [{id, text, kind, old(上一版譯文), before, after(前後文)}] → {id: 中文}"""
        gloss = ""
        if glossary:
            gloss = "請統一使用以下譯名：\n" + "\n".join(f"- {g['en']} → {g['zh']}" for g in glossary) + "\n\n"
        extra = f"讀者對這次重翻的補充要求（優先遵守）：{note}\n\n" if note else ""
        chunk = chunk or RETRANSLATE_CHUNK
        result: dict[str, str] = {}
        errors = []
        total = -(-len(blocks) // chunk)
        for i in range(0, len(blocks), chunk):
            part = blocks[i:i + chunk]
            payload = [{"id": b["id"], "type": b.get("kind", "body"), "text": b["text"],
                        "previous_translation": b.get("old", ""),
                        "context_before": b.get("before", ""), "context_after": b.get("after", "")} for b in part]
            prompt = (
                gloss + extra
                + "讀者覺得下列段落的上一版翻譯有問題（可能漏譯、誤譯、不通順、句子被 PDF 切斷，或根本沒翻到），"
                "請重新仔細翻譯成繁體中文。每個 id 回傳一筆，id 原樣保留，只翻譯 text 的內容。"
                "context_before / context_after 是 PDF 中前後相鄰的原文，只用來理解被切斷的句子，不要翻譯進去。"
                "previous_translation 是上一版譯文，請找出問題並改善，不要照抄。"
                "type 為 heading 的是標題，譯得簡短；caption 是圖表說明，「Figure 1」「Table 1」譯為「圖 1」「表 1」；"
                "cell 是表格裡的一格，譯得精簡。"
                "表格或圖裡的數字、符號、變數名稱保持原樣。\n\n"
                + json.dumps(payload, ensure_ascii=False)
            )
            try:
                data = self._call(prompt, TRANSLATE_SCHEMA, effort="medium")  # 重翻要比較仔細
                result.update({it["id"]: clean_zh(it["zh"]) for it in data["items"]})
            except Exception as e:
                errors.append(str(e))
            if progress:
                progress(i // chunk + 1, total)
        if errors and not result:
            raise RuntimeError(errors[0])
        return result


_CJK = "\u3000-\u303f\u3400-\u9fff\uff00-\uffef"
_CJK_GAP_RE = re.compile(f"(?<=[{_CJK}])[ \t]+(?=[{_CJK}])")


def clean_zh(t: str) -> str:
    """譯文整理：拿掉中文字之間多餘的空格（複製出來才不會斷斷續續），連續空白縮成一個。"""
    t = re.sub("[\ufeff\u200b\u00ad]", "", t or "")
    t = _CJK_GAP_RE.sub("", t)
    return re.sub(r"[ \t]{2,}", " ", t).strip()


def quota_exhausted(e: Exception) -> bool:
    """是不是「額度用完、模型太忙或不回應」這類換模型就可能解決的錯誤。帳戶沒錢、金鑰錯誤不算。"""
    if isinstance(e, providers.QuotaError):
        return not e.billing
    if isinstance(e, (providers.ModelUnavailable, providers.ModelBusy)):
        return True
    if "anthropic" in sys.modules and isinstance(e, sys.modules["anthropic"].RateLimitError):
        return True
    msg = str(e)
    return "使用上限" in msg and "已達到" in msg


def check_backend(backend: str, key: str | None, model: str) -> tuple[bool, str]:
    """儲存設定時實際試一次，確定真的能用。"""
    if backend == "api":
        return check_key(key)
    if backend == "claude_code":
        return check_claude_code()
    if backend in KEYED and not key:
        return False, "請先填入 API 金鑰"
    if backend in KEYED and not model:
        return False, "請選擇模型"
    e = probe_model(backend, key, model)
    return (True, "連線成功") if e is None else (False, str(e))


def probe_model(backend: str, key: str | None, model: str) -> Exception | None:
    """用很短的一句話試用一個模型：能用回傳 None，不能用回傳錯誤。
    不重試、最多等 1 分鐘，也不自動換模型，才能正確判斷「這一個」模型能不能用。"""
    providers.quick_mode(True)
    try:
        Translator(key, model, backend)._call_once('回傳 {"ok": "好"}', {
            "type": "object", "properties": {"ok": {"type": "string"}},
            "required": ["ok"], "additionalProperties": False}, 1024, "low", model)
        return None
    except Exception as e:
        return e
    finally:
        providers.quick_mode(False)


def list_models(backend: str, key: str | None) -> list[dict]:
    """設定畫面的模型選單。"""
    if backend in CLAUDE:
        return [{"id": m, "name": v["name"]} for m, v in MODELS.items()]
    if backend in SUBSCRIPTION:
        return [{"id": "", "name": "用工具的預設模型（建議）"}]
    if not key:
        return []
    ids = providers.openai_models(key) if backend == "openai" else providers.gemini_models(key)
    return [{"id": m, "name": m + ("（建議）" if i == 0 else "")} for i, m in enumerate(ids)]


def check_key(api_key: str | None) -> tuple[bool, str]:
    try:
        anthropic.Anthropic(api_key=api_key or None).models.retrieve(DEFAULT_MODEL)
        return True, "金鑰有效"
    except anthropic.AuthenticationError:
        return False, "金鑰無效，請確認是否複製完整"
    except anthropic.PermissionDeniedError:
        return False, "金鑰沒有使用權限"
    except anthropic.APIConnectionError:
        return False, "連不上 Anthropic，請確認網路"
    except Exception as e:
        return False, f"無法確認：{e}"


# ------------------------------------------------------------------ Claude Code（訂閱）

def find_claude_cli() -> str | None:
    found = shutil.which("claude")
    if found:
        return found
    home = os.path.expanduser("~")
    for p in (os.path.join(home, ".local", "bin", "claude.exe"),
              os.path.join(home, ".local", "bin", "claude"),
              os.path.join(home, "AppData", "Roaming", "npm", "claude.cmd"),
              os.path.join(home, ".npm-global", "bin", "claude"),  # Mac：在工具裡一鍵安裝的位置
              "/opt/homebrew/bin/claude", "/usr/local/bin/claude"):
        if os.path.exists(p):
            return p
    return None


def claude_code_call(prompt: str, schema: dict, model: str, effort: str = "medium",
                     timeout: int = 1800) -> tuple[dict, tuple[int, int]]:
    cli = find_claude_cli()
    if not cli:
        raise RuntimeError("找不到 Claude Code。請依照 README.md 的說明安裝 Claude Code 並登入後再試。")
    cmd = [cli, "-p", "--output-format", "json", "--json-schema", json.dumps(schema, ensure_ascii=True),
           "--tools", "", "--no-session-persistence", "--strict-mcp-config",
           "--model", model, "--effort", effort, "--system-prompt", SYSTEM]
    if cli.lower().endswith((".cmd", ".bat")):
        cmd = ["cmd", "/c"] + cmd
    env = dict(os.environ)
    # 確保用的是訂閱登入，而不是環境變數裡的 API 金鑰
    env.pop("ANTHROPIC_API_KEY", None)
    env.pop("ANTHROPIC_AUTH_TOKEN", None)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with tempfile.TemporaryDirectory() as tmp:  # 在空資料夾執行，避免讀到其他專案設定
        try:
            p = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=timeout, env=env, cwd=tmp, creationflags=flags)
        except subprocess.TimeoutExpired:
            raise RuntimeError("Claude Code 回應逾時")
    try:
        out = json.loads(p.stdout)
    except json.JSONDecodeError:
        msg = (p.stderr or p.stdout or "").strip()[-500:]
        raise RuntimeError(_cc_error(msg) or f"Claude Code 執行失敗：{msg}")
    if out.get("is_error") or out.get("subtype") != "success":
        msg = str(out.get("result") or out.get("subtype"))
        raise RuntimeError(_cc_error(msg) or f"Claude Code 錯誤：{msg}")
    data = out.get("structured_output")
    if data is None:
        data = json.loads(out.get("result") or "{}")
    u = out.get("usage") or {}
    tokens_in = (u.get("input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0)
    return data, (tokens_in, u.get("output_tokens") or 0)


def _cc_error(msg: str) -> str | None:
    low = msg.lower()
    if "login" in low or "not logged" in low or "authenticat" in low or "oauth" in low:
        return "Claude Code 尚未登入。請打開終端機輸入 claude，依畫面指示登入你的 Claude 帳號後再試。"
    if "limit" in low and ("usage" in low or "rate" in low or "reached" in low):
        return f"已達到 Claude 訂閱的使用上限，請稍後再試，或在設定改用其他模型。（{msg[:200]}）"
    return None


def check_claude_code() -> tuple[bool, str]:
    if not find_claude_cli():
        return False, "找不到 Claude Code，請先依 README.md 的說明安裝。"
    try:
        data, _ = claude_code_call('回傳 {"ok": "好"}', {
            "type": "object", "properties": {"ok": {"type": "string"}},
            "required": ["ok"], "additionalProperties": False}, "claude-haiku-5-5", "low", timeout=180)
        return True, "已連上你的 Claude 訂閱"
    except Exception as e:
        return False, str(e)


def env_key() -> str | None:
    return os.environ.get("ANTHROPIC_API_KEY")
