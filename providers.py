"""Claude 以外的翻譯服務：ChatGPT（Codex／OpenAI API）與 Gemini（Gemini CLI／Gemini API），
以及在網頁上完成「安裝命令列工具、登入帳號」所需要的背景工作。"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
HOME = Path(os.path.expanduser("~"))
IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
# Mac：npm 的全域工具裝在自己的家目錄（裝到 /usr/local 會因為沒有權限而失敗）
NPM_PREFIX = HOME / ".npm-global"

if IS_MAC:
    # 從 Finder 打開的程式只有很短的 PATH，找不到 Homebrew、Node.js、npm 裝的工具，先補上常見位置
    _extra = [str(NPM_PREFIX / "bin"), str(HOME / ".local" / "bin"), "/opt/homebrew/bin", "/usr/local/bin"]
    os.environ["PATH"] = os.pathsep.join([d for d in _extra if d not in os.environ.get("PATH", "")]
                                         + [os.environ.get("PATH", "")])

# 用訂閱帳號翻譯時，需要各家官方的命令列工具（裝在 Node.js 上）
CLIS = {
    "claude_code": {"exe": "claude", "npm": "@anthropic-ai/claude-code", "name": "Claude Code"},
    "codex": {"exe": "codex", "npm": "@openai/codex", "name": "Codex（ChatGPT 官方工具）"},
    "gemini_cli": {"exe": "gemini", "npm": "@google/gemini-cli", "name": "Gemini CLI"},
}


# ------------------------------------------------------------------ 找程式

def find_exe(name: str) -> str | None:
    """找命令列工具。剛安裝好的工具還不在這個程式的 PATH 裡，所以也直接到常見位置找。"""
    found = shutil.which(name)
    if found:
        return found
    cands = [HOME / ".local" / "bin" / f"{name}.exe", HOME / ".local" / "bin" / name]
    if IS_WIN:
        base = Path(os.environ.get("APPDATA", HOME / "AppData" / "Roaming")) / "npm"
        cands += [base / f"{name}.cmd", base / f"{name}.exe"]
    else:
        cands += [NPM_PREFIX / "bin" / name, Path("/opt/homebrew/bin") / name, Path("/usr/local/bin") / name]
    for p in cands:
        if p.exists():
            return str(p)
    return None


def find_node() -> str | None:
    found = shutil.which("node")
    if found:
        return found
    places = ((Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "nodejs" / "node.exe",
               Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "nodejs" / "node.exe") if IS_WIN else
              (Path("/opt/homebrew/bin/node"), Path("/usr/local/bin/node")))
    for p in places:
        if p.exists():
            return str(p)
    return None


def _npm_cmd() -> list[str]:
    node = find_node()
    npm = shutil.which("npm.cmd") or shutil.which("npm") or (str(Path(node).parent / "npm.cmd") if node else None)
    if not npm:
        raise RuntimeError("還沒有安裝 Node.js")
    if npm.lower().endswith((".cmd", ".bat")):
        return ["cmd", "/c", npm]
    return [npm] if IS_WIN else [npm, "--prefix", str(NPM_PREFIX)]


def _cmd(exe: str, *args: str) -> list[str]:
    return (["cmd", "/c", exe] if exe.lower().endswith((".cmd", ".bat")) else [exe]) + list(args)


def _env() -> dict:
    """讓子程式找得到剛裝好的 Node.js 與 npm 全域工具。"""
    env = dict(os.environ)
    extra = [str(d) for d in _safe_npm_dirs()]
    node = find_node()
    if node:
        extra.append(str(Path(node).parent))
    env["PATH"] = os.pathsep.join(extra + [env.get("PATH", "")])
    return env


def _safe_npm_dirs() -> list[Path]:
    if IS_WIN:
        return [Path(os.environ.get("APPDATA", HOME / "AppData" / "Roaming")) / "npm"]
    return [NPM_PREFIX / "bin"]


# ------------------------------------------------------------------ 背景工作（安裝、登入）

TASKS: dict[str, dict] = {}  # backend → {kind, running, ok, log, url}


def _run_task(backend: str, kind: str, cmd: list[str], done_msg: str, fail_msg: str,
              stdin_text: str | None = None, env: dict | None = None) -> None:
    t = TASKS[backend] = {"kind": kind, "running": True, "ok": None, "log": "", "url": ""}

    def work():
        try:
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                 encoding="utf-8", errors="replace", creationflags=NO_WINDOW, env=env or _env(),
                                 cwd=tempfile.gettempdir(),
                                 stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL)
            if stdin_text is not None:
                p.stdin.write(stdin_text)
                p.stdin.close()
            for line in p.stdout:
                t["log"] = (t["log"] + line)[-4000:]
                m = re.search(r"https?://\S+", line)
                if m and kind == "login" and not t["url"]:
                    t["url"] = m.group(0).rstrip(".,)")
            p.wait(timeout=1800)
            t["ok"] = p.returncode == 0
            t["log"] += "\n" + (done_msg if t["ok"] else f"{fail_msg}（代碼 {p.returncode}）")
        except Exception as e:
            t["ok"] = False
            t["log"] += f"\n{fail_msg}：{e}"
        t["running"] = False

    threading.Thread(target=work, daemon=True).start()


def install_node() -> None:
    """Windows：用內建的 winget 安裝 Node.js（過程中 Windows 可能會詢問是否允許變更）。
    Mac：有 Homebrew 就用 brew 安裝；沒有就下載官方安裝檔並打開，使用者依畫面完成安裝。"""
    if IS_MAC:
        brew = shutil.which("brew")
        if brew:
            _run_task("node", "install", [brew, "install", "node"],
                      "Node.js 安裝完成。", "Node.js 安裝失敗，請改到 https://nodejs.org 下載 LTS 版安裝")
        else:
            _run_task("node", "install", [sys.executable, "-c", _MAC_NODE_PKG],
                      "已打開 Node.js 安裝程式：請依畫面按「繼續」完成安裝（需要輸入這台 Mac 的密碼），裝好後回到這裡。",
                      "Node.js 安裝檔下載失敗，請改到 https://nodejs.org 下載 LTS 版安裝")
        return
    if not shutil.which("winget"):
        raise RuntimeError("這台電腦沒有 winget，請到 https://nodejs.org 下載 LTS 版安裝。")
    _run_task("node", "install", ["winget", "install", "-e", "--id", "OpenJS.NodeJS.LTS",
                                  "--accept-source-agreements", "--accept-package-agreements"],
              "Node.js 安裝完成。", "Node.js 安裝失敗，請改到 https://nodejs.org 下載 LTS 版安裝")


# Mac 沒有 Homebrew 時：下載 Node.js 官方的 LTS 安裝檔（.pkg），用系統的安裝程式打開
_MAC_NODE_PKG = r"""
import os, subprocess, tempfile, httpx
rel = next(r for r in httpx.get("https://nodejs.org/dist/index.json", timeout=30).json() if r.get("lts"))
v = rel["version"]
url = f"https://nodejs.org/dist/{v}/node-{v}.pkg"
dst = os.path.join(tempfile.gettempdir(), f"node-{v}.pkg")
print("下載", url, flush=True)
with httpx.stream("GET", url, timeout=300, follow_redirects=True) as r, open(dst, "wb") as f:
    r.raise_for_status()
    for chunk in r.iter_bytes():
        f.write(chunk)
print("下載完成，打開安裝程式", flush=True)
subprocess.run(["open", dst], check=True)
"""


def install_cli(backend: str) -> None:
    info = CLIS[backend]
    if not find_node():
        raise RuntimeError("要先安裝 Node.js（步驟 1）。")
    _run_task(backend, "install", [*_npm_cmd(), "install", "-g", f"{info['npm']}@latest"],
              f"{info['name']} 安裝完成。", f"{info['name']} 安裝失敗")


def login(backend: str) -> str:
    """開始登入。回傳給使用者看的說明。"""
    exe = find_exe(CLIS[backend]["exe"])
    if not exe:
        raise RuntimeError(f"要先安裝 {CLIS[backend]['name']}（步驟 2）。")
    if backend == "codex":
        # Codex 的登入不需要終端機：會自動打開瀏覽器，登入完就結束
        _run_task(backend, "login", _cmd(exe, "login"), "登入完成。", "登入沒有完成")
        return "已經打開瀏覽器，請用你的 ChatGPT 帳號登入。完成後回到這裡。"
    if backend == "gemini_cli":
        # 不開 Gemini CLI 的終端機畫面（新使用者會卡在它的設定畫面）：
        # 直接在背景問它一句話，並指定「用 Google 帳號登入」。還沒登入過時，它會先問
        # 「Do you want to continue? [Y/n]」，我們代答 Y，接著它會打開瀏覽器，等你登入完成。
        _run_task(backend, "login", _cmd(exe, "-p", "請只回答「OK」兩個字母。", "-o", "json", "--skip-trust"),
                  "登入完成。", "登入沒有完成", stdin_text="Y\n", env=gemini_env())
        return "已經打開瀏覽器，請用你訂閱 Google AI 的那個 Google 帳號登入並按允許，完成後回到這裡（最多等 5 分鐘）。"
    # Claude Code 只能在它自己的畫面裡登入，所以開一個視窗給使用者操作
    tip = "在剛打開的視窗裡選擇登入方式（用 Claude 帳號），瀏覽器會打開讓你登入。登入完成後關掉那個視窗即可。"
    title = "登入 " + CLIS[backend]["name"]
    if IS_MAC:
        # 用「終端機」打開 Claude Code 讓使用者登入
        tip = "在剛打開的「終端機」視窗裡選擇登入方式（用 Claude 帳號），瀏覽器會打開讓你登入。登入完成後關掉那個視窗即可。"
        path = _env()["PATH"].replace('"', '')
        script = f'export PATH="{path}"; cd ~; "{exe}"'.replace("\\", "\\\\").replace('"', '\\"')
        subprocess.Popen(["osascript", "-e", f'tell application "Terminal" to do script "{script}"',
                          "-e", 'tell application "Terminal" to activate'])
    else:
        subprocess.Popen(["cmd", "/k", f"title {title} && \"{exe}\""], creationflags=NEW_CONSOLE, env=_env(), cwd=str(HOME))
    TASKS[backend] = {"kind": "login", "running": False, "ok": None, "log": "", "url": ""}
    return tip


def gemini_env() -> dict:
    """告訴 Gemini CLI 用「Google 帳號登入」。不指定的話，背景執行時它會說沒有設定登入方式。"""
    env = _env()
    env["GOOGLE_GENAI_USE_GCA"] = "true"
    return env


def logged_in(backend: str) -> bool | None:
    """有沒有登入過（只看本機紀錄，不保證帳號有訂閱；真正能不能用，按「儲存」時會實際測試一次）。"""
    if backend == "codex":
        exe = find_exe("codex")
        if not exe:
            return None
        try:
            p = subprocess.run(_cmd(exe, "login", "status"), capture_output=True, text=True, timeout=30,
                               creationflags=NO_WINDOW, env=_env(), encoding="utf-8", errors="replace")
            return p.returncode == 0
        except Exception:
            return None
    if backend == "gemini_cli":
        return (HOME / ".gemini" / "oauth_creds.json").exists() or bool(os.environ.get("GEMINI_API_KEY"))
    if backend == "claude_code":
        return (HOME / ".claude" / ".credentials.json").exists() or None
    return None


def status(backend: str) -> dict:
    exe = find_exe(CLIS[backend]["exe"]) if backend in CLIS else None
    task = TASKS.get(backend) or {}
    node_task = TASKS.get("node") or {}
    return {
        "node": bool(find_node()),
        "cli": bool(exe),
        "logged_in": logged_in(backend) if exe else None,
        "task": task,
        "node_task": node_task,
    }


# ------------------------------------------------------------------ 共用：從文字裡取出 JSON

def _json_from_text(text: str) -> dict:
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        i, j = text.find("{"), text.rfind("}")
        if i >= 0 and j > i:
            return json.loads(text[i:j + 1])
        raise RuntimeError("回傳的內容不是正確的格式，請再試一次")


def _schema_hint(schema: dict) -> str:
    return ("\n\n只輸出一個 JSON 物件，不要加任何說明文字或 ``` 符號。JSON 必須符合這個 JSON Schema：\n"
            + json.dumps(schema, ensure_ascii=False))


# ------------------------------------------------------------------ ChatGPT 訂閱（Codex）

def codex_call(prompt: str, schema: dict, model: str, system: str, timeout: int = 1800) -> tuple[dict, tuple[int, int]]:
    exe = find_exe("codex")
    if not exe:
        raise RuntimeError("找不到 Codex。請到右上角「設定」→ ChatGPT 訂閱，依步驟安裝並登入。")
    with tempfile.TemporaryDirectory() as tmp:
        sp, op = Path(tmp) / "schema.json", Path(tmp) / "out.json"
        sp.write_text(json.dumps(schema), "utf-8")
        args = ["exec", "--skip-git-repo-check", "--ephemeral", "--color", "never",
                "--output-schema", str(sp), "-o", str(op)]
        if model:
            args += ["-m", model]
        args.append("-")
        try:
            p = subprocess.run(_cmd(exe, *args), input=f"{system}\n\n{prompt}", capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=timeout, env=_env(), cwd=tmp,
                               creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired:
            raise RuntimeError("ChatGPT（Codex）回應逾時")
        out = op.read_text("utf-8") if op.exists() else ""
        if p.returncode != 0 or not out.strip():
            raise RuntimeError(_cli_error("codex", (p.stderr or p.stdout or "")[-800:]))
    tok = re.findall(r"tokens used[:\s]*([\d,]+)", p.stderr or "", re.I)
    used = int(tok[-1].replace(",", "")) if tok else 0
    return _json_from_text(out), (used, 0)


# ------------------------------------------------------------------ Gemini 訂閱（Gemini CLI）

def gemini_cli_call(prompt: str, schema: dict, model: str, system: str, timeout: int = 1800) -> tuple[dict, tuple[int, int]]:
    exe = find_exe("gemini")
    if not exe:
        raise RuntimeError("找不到 Gemini CLI。請到右上角「設定」→ Gemini 訂閱，依步驟安裝並登入。")
    args = ["-p", "請依照上面的說明完成工作，只輸出 JSON。", "-o", "json", "--skip-trust"]
    if model:
        args += ["-m", model]
    with tempfile.TemporaryDirectory() as tmp:  # 空資料夾：不讓它讀到任何檔案
        try:
            p = subprocess.run(_cmd(exe, *args), input=f"{system}\n\n{prompt}{_schema_hint(schema)}",
                               capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=timeout, env=gemini_env(), cwd=tmp, creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired:
            raise RuntimeError("Gemini 回應逾時")
    try:
        out = _json_from_text(p.stdout)
    except Exception:
        raise RuntimeError(_cli_error("gemini", (p.stderr or p.stdout or "")[-800:]))
    if out.get("error"):
        raise RuntimeError(_cli_error("gemini", json.dumps(out["error"], ensure_ascii=False)))
    tin = tout = 0
    for m in ((out.get("stats") or {}).get("models") or {}).values():
        t = m.get("tokens") or {}
        tin += t.get("prompt") or t.get("input") or 0
        tout += t.get("candidates") or t.get("output") or 0
    return _json_from_text(out.get("response") or ""), (tin, tout)


def _cli_error(which: str, msg: str) -> str:
    low = msg.lower()
    name = {"codex": "ChatGPT（Codex）", "gemini": "Gemini"}[which]
    if which == "gemini" and any(k in low for k in ("antigravity", "not eligible", "ineligible", "not supported for", "upgrade")):
        return ("你的 Google 帳號方案不能透過 Gemini CLI 使用（Google 已把免費帳號與 Google One 方案改到 Antigravity）。"
                f"請改用「Gemini API 金鑰」，有免費額度。（{msg.strip()[-200:]}）")
    if any(k in low for k in ("not logged", "login", "authenticat", "unauthorized", "401", "credentials")):
        return f"{name} 尚未登入或登入已過期。請到右上角「設定」重新登入。"
    if any(k in low for k in ("usage limit", "rate limit", "quota", "429", "resource_exhausted", "limit reached")):
        return f"已達到 {name} 的使用上限，請稍後再試，或在設定改用其他翻譯方式。（{msg.strip()[-200:]}）"
    return f"{name} 執行失敗：{msg.strip()[-400:] or '沒有回應'}"


# ------------------------------------------------------------------ OpenAI API 金鑰

OPENAI = "https://api.openai.com/v1"


def openai_call(key: str, model: str, prompt: str, schema: dict, system: str) -> tuple[dict, tuple[int, int]]:
    body = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        "response_format": {"type": "json_schema", "json_schema": {"name": "result", "schema": schema, "strict": True}},
    }
    r = _post(f"{OPENAI}/chat/completions", body, {"Authorization": f"Bearer {key}"}, "OpenAI")
    ch = r["choices"][0]
    if ch.get("finish_reason") == "length":
        raise RuntimeError("輸出長度超過上限")
    if ch["message"].get("refusal"):
        raise RuntimeError("模型婉拒處理這段內容")
    u = r.get("usage") or {}
    return json.loads(ch["message"]["content"]), (u.get("prompt_tokens", 0), u.get("completion_tokens", 0))


def openai_models(key: str) -> list[str]:
    r = _get(f"{OPENAI}/models", {"Authorization": f"Bearer {key}"}, "OpenAI")
    skip = ("audio", "realtime", "tts", "transcribe", "image", "search", "embedding", "moderation", "instruct",
            "dall-e", "whisper", "babbage", "davinci", "codex", "computer", "oss")
    ms = [m for m in r.get("data", []) if re.match(r"^(gpt-|o\d)", m["id"]) and not any(s in m["id"] for s in skip)]
    ms.sort(key=lambda m: m.get("created", 0), reverse=True)
    return [m["id"] for m in ms]


# ------------------------------------------------------------------ Gemini API 金鑰（Google AI Studio）

GEMINI = "https://generativelanguage.googleapis.com/v1beta"


def gemini_call(key: str, model: str, prompt: str, schema: dict, system: str) -> tuple[dict, tuple[int, int]]:
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "responseJsonSchema": schema,
                             "maxOutputTokens": 32768},
    }
    try:
        r = _post(f"{GEMINI}/models/{model}:generateContent", body, {"x-goog-api-key": key}, "Gemini")
    except RuntimeError as e:
        if "responseJsonSchema" not in str(e):
            raise
        # 舊一點的模型不支援指定格式：改成在說明裡要求 JSON
        body["generationConfig"].pop("responseJsonSchema")
        body["contents"][0]["parts"][0]["text"] = prompt + _schema_hint(schema)
        r = _post(f"{GEMINI}/models/{model}:generateContent", body, {"x-goog-api-key": key}, "Gemini")
    cands = r.get("candidates") or []
    if not cands:
        raise RuntimeError("Gemini 婉拒處理這段內容：" + json.dumps(r.get("promptFeedback", {}), ensure_ascii=False)[:200])
    c = cands[0]
    if c.get("finishReason") == "MAX_TOKENS":
        raise RuntimeError("輸出長度超過上限")
    text = "".join(p.get("text", "") for p in (c.get("content") or {}).get("parts", []) if not p.get("thought"))
    u = r.get("usageMetadata") or {}
    return _json_from_text(text), (u.get("promptTokenCount", 0), u.get("candidatesTokenCount", 0))


def gemini_models(key: str) -> list[str]:
    r = _get(f"{GEMINI}/models?pageSize=200", {"x-goog-api-key": key}, "Gemini")
    out = []
    for m in r.get("models", []):
        mid = m["name"].split("/", 1)[-1]
        if ("generateContent" in m.get("supportedGenerationMethods", []) and mid.startswith("gemini")
                and not any(s in mid for s in ("embedding", "image", "tts", "audio", "live", "vision", "robotics"))):
            out.append(mid)

    def rank(mid: str):
        v = re.search(r"gemini-(\d+(?:\.\d+)?)", mid)
        return (-(float(v.group(1)) if v else 0), "preview" in mid or "exp" in mid,
                0 if "pro" in mid else 1 if "flash" in mid and "lite" not in mid else 2, mid)
    return sorted(set(out), key=rank)


# ------------------------------------------------------------------ HTTP

class ModelUnavailable(RuntimeError):
    """這個帳號（或免費額度）不能用這個模型。"""


class ModelBusy(RuntimeError):
    """模型太忙（503 使用量太大）或一直不回應。換個模型通常就能繼續。"""


class QuotaError(RuntimeError):
    """這個模型的用量上限到了。billing=True 表示是帳戶沒錢（換模型也沒用）。"""
    def __init__(self, msg: str, billing: bool = False):
        super().__init__(msg)
        self.billing = billing


def _err(r: httpx.Response, who: str) -> RuntimeError:
    try:
        msg = r.json().get("error", {})
        msg = msg.get("message", "") if isinstance(msg, dict) else str(msg)
    except Exception:
        msg = r.text[:300]
    low = msg.lower()
    # 免費額度沒有這個模型（配額是 0）、模型不存在或不支援：換模型就能解決，不是金鑰的問題
    if (r.status_code == 429 and ("limit: 0" in low or "limit:0" in low)) or             (r.status_code == 404) or (r.status_code == 400 and "not supported" in low and "model" in low) or             (r.status_code == 403 and "model" in low and ("access" in low or "permission" in low)):
        return ModelUnavailable(f"你的帳號不能使用這個模型（常見於免費額度不包含的模型），請在設定改選其他模型。（{msg[:150]}）")
    if r.status_code in (401, 403) or "api key" in low:
        return RuntimeError(f"{who} 金鑰無效或沒有權限，請到右上角「設定」確認金鑰。（{msg[:150]}）")
    if r.status_code in (500, 502, 503, 504) and ("demand" in low or "overload" in low or "unavailable" in low
                                                  or r.status_code == 503):
        return ModelBusy(f"{who} 這個模型目前使用的人太多（{r.status_code}），稍後再試或改用其他模型。（{msg[:150]}）")
    if r.status_code == 429:
        billing = "insufficient_quota" in low or "exceeded your current quota" in low or "billing" in low
        return QuotaError(f"{who} 回報用量已達上限或額度不足，請稍後再試或確認帳戶餘額。（{msg[:150]}）", billing)
    return RuntimeError(f"{who} 回應錯誤 {r.status_code}：{msg[:300]}")


WAIT = 300  # 單次最多等 5 分鐘；正常的一批翻譯或摘要 1、2 分鐘內就會回來
QUICK_WAIT = 60  # 設定畫面試用模型時：最多等 1 分鐘、不重試，有問題馬上換下一個模型
_QUICK = threading.local()


def quick_mode(on: bool) -> None:
    """試用模型時打開：不重試、不久等，讓設定畫面很快知道哪些模型能用。"""
    _QUICK.on = on


def _post(url: str, body: dict, headers: dict, who: str) -> dict:
    last = None
    timeouts = 0
    quick = getattr(_QUICK, "on", False)
    for attempt in range(4):
        try:
            r = httpx.post(url, json=body, headers=headers,
                           timeout=httpx.Timeout(QUICK_WAIT if quick else WAIT, connect=20))
        except httpx.TimeoutException:
            if quick:
                raise ModelBusy(f"{who} 超過 1 分鐘沒有回應（模型可能太忙）")
            # 模型一直不回應：再等一次，還是不回就換模型，不要一路等到 40 分鐘
            timeouts += 1
            if timeouts >= 2:
                raise ModelBusy(f"{who} 超過 {WAIT // 60} 分鐘都沒有回應（模型可能太忙），先改用其他模型。")
            continue
        except httpx.HTTPError as e:
            last = RuntimeError(f"連不上 {who}，請確認網路：{e}")
            if quick:
                raise last
            time.sleep(2 ** attempt)
            continue
        if r.status_code in (429, 500, 502, 503, 504) and attempt < 3 and not quick:
            last = _err(r, who)
            if isinstance(last, ModelUnavailable):  # 配額是 0，等再久也不會有
                raise last
            time.sleep(3 * 2 ** attempt)
            continue
        if r.status_code >= 400:
            raise _err(r, who)
        return r.json()
    raise last


def _get(url: str, headers: dict, who: str) -> dict:
    try:
        r = httpx.get(url, headers=headers, timeout=30)
    except httpx.HTTPError as e:
        raise RuntimeError(f"連不上 {who}，請確認網路：{e}")
    if r.status_code >= 400:
        raise _err(r, who)
    return r.json()
