"""論文翻譯整理工具：本機網頁伺服器。執行後用瀏覽器開 http://127.0.0.1:5173"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid
import webbrowser
import zipfile
from datetime import datetime
from html import unescape
from pathlib import Path
from urllib.parse import urljoin

PORT = 5173


def _single_instance() -> None:
    """同一時間只跑一份工具。在載入其他大型套件之前先檢查，第二次點開時才能馬上判斷。
    - 工具已經開著一陣子：直接在瀏覽器再開一個視窗
    - 工具剛啟動、還在準備（例如使用者連點兩下）：什麼都不做，避免一次跳出兩個視窗
    - 另一份正在關閉（例如剛關掉瀏覽器分頁）：等它關好，由這一份接手啟動，不會點了沒反應"""
    if _take_lock():
        return
    import urllib.request
    deadline = time.time() + 120
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/uptime", timeout=3) as r:
                up = json.loads(r.read()).get("uptime", 0)
            if up > 15:
                webbrowser.open(f"http://127.0.0.1:{PORT}")
            sys.exit(0)  # 還在啟動中的那份，好了之後會自己打開瀏覽器
        except (OSError, ValueError):
            pass
        time.sleep(1)
        if _take_lock():  # 原本那份已經結束了：換這一份啟動
            return
    sys.exit(0)


def _take_lock() -> bool:
    """搶「正在執行」的標記，搶到代表目前沒有別份在跑。"""
    if os.name == "nt":
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        old = globals().pop("_MUTEX", None)
        if old:
            k32.CloseHandle(old)
        globals()["_MUTEX"] = k32.CreateMutexW(None, False, "Local\\PaperTranslator" + str(PORT))
        return ctypes.get_last_error() != 183  # 183 = 已經有另一份在執行
    # Mac：用檔案鎖判斷；程式結束時系統會自動放開
    import fcntl
    d = Path(__file__).resolve().parent / "data"
    d.mkdir(exist_ok=True)
    f = open(d / "app.lock", "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()  # 已經有另一份在執行
        return False
    globals()["_LOCK"] = f
    try:
        os.setpgrp()  # 自己當一個程序群組，關閉時才能連同開出來的子程式一起結束
    except OSError:
        pass
    return True


if __name__ == "__main__":
    # 隱藏執行時（沒有黑色視窗），訊息寫進記錄檔；要在載入其他套件前打開，套件出錯時才看得到原因
    if sys.stdout is None or sys.stderr is None or "--log" in sys.argv:
        (Path(__file__).resolve().parent / "data").mkdir(exist_ok=True)
        _log = open(Path(__file__).resolve().parent / "data" / "app.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = _log
        print(f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S} 啟動 =====")
    _single_instance()

import httpx
from flask import Flask, abort, jsonify, request, send_file, send_from_directory

import pipeline
import providers
import translator as tr

BASE = Path(__file__).resolve().parent
DATA = BASE / "data"
JOBS = DATA / "jobs"
CONFIG = DATA / "config.json"
JOBS.mkdir(parents=True, exist_ok=True)
VERSION = "1.2.0"

app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024
STATUS: dict[str, dict] = {}
# 批次佇列：一次只處理一篇，避免同時呼叫太多次 Claude 撞到使用上限
QUEUE: list[str] = []
QUEUE_LOCK = threading.Condition()
STOP: set[str] = set()  # 使用者要求停止的論文


def check_stop(jid: str) -> None:
    if jid in STOP:
        raise tr.StoppedError()


# ------------------------------------------------------------------ settings

def load_config() -> dict:
    if CONFIG.exists():
        return json.loads(CONFIG.read_text("utf-8"))
    return {}


def save_config(cfg: dict) -> None:
    CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), "utf-8")


ENV_KEYS = {"api": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "gemini": "GEMINI_API_KEY"}


def key_for(b: str, cfg: dict | None = None) -> str | None:
    """某個翻譯方式的 API 金鑰（訂閱方式沒有金鑰）。"""
    if b not in tr.KEYED:
        return None
    cfg = cfg if cfg is not None else load_config()
    return cfg.get(tr.KEYED[b]) or os.environ.get(ENV_KEYS[b])


def model_for(b: str, cfg: dict | None = None) -> str:
    cfg = cfg if cfg is not None else load_config()
    if b in tr.CLAUDE:
        return cfg.get("model", tr.DEFAULT_MODEL)
    return (cfg.get("models") or {}).get(b, "")


def fallback_chain(b: str, model: str, cfg: dict | None = None) -> list[str]:
    """額度用完時依序改用的模型（由強到弱，排在目前模型後面的）。
    訂閱的 ChatGPT（Codex）、Gemini CLI 由官方工具自己決定模型，不在這裡換。"""
    cfg = cfg if cfg is not None else load_config()
    if not cfg.get("auto_fallback", True):
        return []
    if b in tr.CLAUDE:
        ids = list(tr.MODELS)
    elif b in ("openai", "gemini"):
        key = key_for(b, cfg)
        try:
            ids = [m["id"] for m in models_of(b, key)]
        except Exception:
            return []
        bad = BAD_MODELS.get((b, key or ""), {})
        ids = [m for m in ids if m not in bad]
    else:
        return []
    after = ids[ids.index(model) + 1:] if model in ids else ids
    return [m for m in after if m and m != model][:4]


def api_key() -> str | None:
    return key_for(backend())


def backend() -> str:
    b = load_config().get("backend", "claude_code")
    return b if b in tr.BACKENDS else "claude_code"


def ready() -> tuple[bool, str]:
    b = backend()
    name = tr.BACKENDS[b]
    if b in tr.KEYED and not api_key():
        return False, f"還沒設定「{name}」，請先到右上角「設定」填入金鑰。"
    if b in tr.KEYED and b not in tr.CLAUDE and not model_for(b):
        return False, f"還沒選擇「{name}」要用的模型，請到右上角「設定」選擇。"
    if b in tr.SUBSCRIPTION and not providers.find_exe(providers.CLIS[b]["exe"]):
        return False, f"「{name}」還沒安裝好，請到右上角「設定」依步驟安裝並登入。"
    return True, ""


@app.get("/")
def index():
    resp = send_from_directory(BASE / "static", "index.html")
    resp.headers["Cache-Control"] = "no-store"  # 更新後一定載入新版介面
    return resp


@app.get("/favicon.ico")
@app.get("/icon-32.png")
@app.get("/icon-48.png")
@app.get("/icon-96.png")
@app.get("/icon-192.png")
@app.get("/icon-512.png")
def app_icon():
    """視窗與工具列上的圖示（藍底「譯」字）。"""
    return send_from_directory(BASE / "static", request.path.lstrip("/"))


@app.get("/manifest.json")
def manifest():
    return jsonify(
        name="論文翻譯整理工具", short_name="論文翻譯",
        start_url="/", display="standalone", theme_color="#2f5d8a", background_color="#f7f6f3",
        # 每個尺寸都有各自畫好的圖，系統不用自己縮放，工作列上的圖示才不會糊
        icons=[{"src": f"/icon-{n}.png", "sizes": f"{n}x{n}", "type": "image/png"} for n in (32, 48, 96, 192, 512)],
    )


_MODEL_CACHE: dict[tuple, tuple[float, list]] = {}


def models_of(b: str, key: str | None) -> list[dict]:
    """模型清單。OpenAI、Gemini 的清單要用金鑰去查，查一次記 10 分鐘。"""
    ck = (b, key or "")
    hit = _MODEL_CACHE.get(ck)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    ms = tr.list_models(b, key)
    _MODEL_CACHE[ck] = (time.time(), ms)
    return ms


def key_info(b: str, cfg: dict) -> dict:
    k = key_for(b, cfg)
    return {"has_key": bool(k), "key_hint": (k[:7] + "…" + k[-4:]) if k else ""}


@app.get("/api/settings")
def get_settings():
    cfg = load_config()
    b = backend()
    ok, why = ready()
    try:
        models = models_of(b, key_for(b, cfg))
    except Exception:
        models = []
    model = model_for(b, cfg)
    if model and not any(m["id"] == model for m in models):
        models = [{"id": model, "name": model}] + models
    return jsonify(
        version=VERSION,
        backend=b,
        backends=[{"id": x, "name": n, "kind": "sub" if x in tr.SUBSCRIPTION else "key",
                   "model": model_for(x, cfg), **key_info(x, cfg)} for x, n in tr.BACKENDS.items()],
        ready=ok, not_ready_reason=why,
        **key_info(b, cfg),
        model=model,
        models=models,
        auto_fallback=cfg.get("auto_fallback", True),
    )


BAD_MODELS: dict[tuple, dict[str, str]] = {}  # (方式, 金鑰) → {模型: 不能用的原因}


@app.post("/api/models/<b>/test")
def test_models(b):
    """試用模型。給 model 就只試那一個；沒給就從建議的開始往下試，找到第一個能用的為止。
    Google AI Studio 的清單會列出帳號（尤其免費額度）實際不能用的模型，用這個排除。"""
    if b not in tr.KEYED or b in tr.CLAUDE:
        abort(404)
    body = request.get_json(force=True) or {}
    key = (body.get("key") or "").strip() or key_for(b)
    if not key:
        return jsonify(message="請先填入 API 金鑰"), 400
    bad = BAD_MODELS.setdefault((b, key), {})
    if body.get("model"):
        cands = [body["model"]]
    else:
        try:
            cands = [m["id"] for m in models_of(b, key) if m["id"] not in bad][:12]
        except Exception as e:
            return jsonify(message=str(e)), 400
    tried = []
    for m in cands:
        e = tr.probe_model(b, key, m)
        if e is None:
            bad.pop(m, None)
            return jsonify(ok=True, model=m, tried=tried, bad=list(bad))
        msg = str(e)
        if isinstance(e, providers.ModelUnavailable):
            # 這個帳號（常見是免費額度）不能用這個模型：記下來，清單上標示
            bad[m] = msg
            tried.append({"model": m, "message": msg, "kind": "bad"})
        elif isinstance(e, providers.ModelBusy) or (isinstance(e, providers.QuotaError) and not e.billing):
            # 模型太忙、或這個模型今天的額度用完：只是暫時的，換下一個試
            tried.append({"model": m, "message": msg, "kind": "busy"})
        else:
            # 金鑰無效、帳戶沒錢、網路等問題，換模型也沒用
            return jsonify(ok=False, message=msg, tried=tried, bad=list(bad)), 400
    return jsonify(ok=False, message=(tried[-1]["message"] if tried else "沒有可以用的模型"),
                   tried=tried, bad=list(bad)), 400


@app.get("/api/models/<b>")
def get_models(b):
    """設定畫面切換翻譯方式、或貼上新金鑰時，查詢可用的模型。"""
    if b not in tr.BACKENDS:
        abort(404)
    key = (request.args.get("key") or "").strip() or key_for(b)
    try:
        bad = BAD_MODELS.get((b, key or ""), {})
        ms = [{**m, "name": m["name"].replace("（建議）", "") + "（你的帳號不能用）"} if m["id"] in bad else m for m in models_of(b, key)]
        return jsonify(models=ms, model=model_for(b), bad=list(bad))
    except Exception as e:
        return jsonify(message=str(e), models=[]), 400


@app.get("/api/providers/<b>")
def provider_status(b):
    if b not in providers.CLIS:
        abort(404)
    return jsonify(providers.status(b))


@app.post("/api/providers/<b>/<action>")
def provider_action(b, action):
    """在網頁上一鍵安裝 Node.js、命令列工具，或開始登入。"""
    try:
        if b == "node" and action == "install":
            providers.install_node()
            return jsonify(ok=True, message="開始安裝 Node.js")
        if b not in providers.CLIS:
            abort(404)
        if action == "install":
            providers.install_cli(b)
            return jsonify(ok=True, message="開始安裝")
        if action == "login":
            return jsonify(ok=True, message=providers.login(b))
    except RuntimeError as e:
        return jsonify(ok=False, message=str(e)), 400
    abort(404)


@app.post("/api/settings")
def set_settings():
    body = request.get_json(force=True)
    cfg = load_config()
    b = body.get("backend") if body.get("backend") in tr.BACKENDS else backend()
    new_key = (body.get("api_key") or "").strip()
    key = new_key or key_for(b, cfg)
    model = body.get("model")
    if b in tr.CLAUDE:
        model = model if model in tr.MODELS else model_for(b, cfg)
    else:
        model = (model or "").strip()
    # 實際試一次，確定這個方式真的能用才儲存
    ok, msg = tr.check_backend(b, key, model)
    if not ok:
        return jsonify(ok=False, message=msg), 400
    cfg["backend"] = b
    if "auto_fallback" in body:
        cfg["auto_fallback"] = bool(body["auto_fallback"])
    if new_key and b in tr.KEYED:
        cfg[tr.KEYED[b]] = new_key
    if b in tr.CLAUDE:
        cfg["model"] = model
    else:
        cfg.setdefault("models", {})[b] = model
    save_config(cfg)
    return jsonify(ok=True, message="已儲存")


# ------------------------------------------------------------------ jobs

def save_meta(path: Path, meta: dict) -> None:
    """寫回 meta.json。處理或重翻需要一段時間，期間使用者可能把論文移到別的資料夾，
    所以資料夾一律以硬碟上最新的為準，不被舊的內容蓋掉。"""
    try:
        disk = json.loads(path.read_text("utf-8"))
        if disk.get("folder"):
            meta["folder"] = disk["folder"]
        else:
            meta.pop("folder", None)
    except Exception:
        pass
    path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), "utf-8")
    bump(path.parent.name)


# ------------------------------------------------------------------ 讓畫面主動更新
# 每次論文的狀態、進度、資料夾有變化就把計數加一；網頁定時問 /api/pulse，
# 數字變了才去重新抓清單或這篇論文，不用使用者自己按重新整理。
REV = {"n": 0}
JOB_REV: dict[str, int] = {}
REV_LOCK = threading.Lock()


def bump(jid: str | None = None) -> None:
    with REV_LOCK:
        REV["n"] += 1
        if jid:
            JOB_REV[jid] = REV["n"]


def job_dir(jid: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{12}", jid):
        abort(404)
    return JOBS / jid


def set_status(jid, stage, pct, **extra):
    st = STATUS.setdefault(jid, {})
    if st.get("stage") != stage:  # 記下這一步從什麼時候開始，畫面才能顯示已經等了多久
        st["since"] = time.time()
    st.update(stage=stage, percent=pct, **extra)
    bump(jid)


PDF_TIP = "建議：用瀏覽器打開這個連結，手動下載 PDF 後，再把 PDF 檔拖進工具處理，這是最穩定的方式。"

HTTP_REASON = {
    401: "需要登入才能存取",
    403: "網站拒絕存取",
    404: "找不到這個網址",
    429: "短時間內連線太多次，被網站暫時擋下",
}


def download_error(url: str, e: Exception) -> str:
    """把下載失敗的原因寫成看得懂的中文，列出可能的狀況和建議做法。"""
    if isinstance(e, httpx.HTTPStatusError):
        code = e.response.status_code
        reason = HTTP_REASON.get(code) or ("網站伺服器暫時出錯" if code >= 500 else "網站回應錯誤")
        head = f"無法從這個連結下載論文：{reason}（HTTP {code} {e.response.reason_phrase}）。"
    elif isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)):
        head = "連不上這個網站，請確認網路是否正常，或網址是否正確。"
    elif isinstance(e, httpx.TimeoutException):
        head = "下載逾時：網站回應太慢或網路不穩定。"
    else:
        head = f"無法從這個連結下載論文：{e}"
    return (f"{head}\n網址：{url}\n\n可能的原因：\n"
            "• 出版社網站（例如 Taylor & Francis、Elsevier、Wiley、Springer、SAGE）會擋下自動下載的程式\n"
            "• 這篇論文需要登入、學校網路（VPN）或訂閱才能閱讀\n"
            "• 這個連結是論文介紹頁或 DOI 頁面，不是 PDF 檔本身\n"
            "• 網站要求人機驗證（例如「我不是機器人」），或暫時故障\n"
            "• 網路連線不穩定\n\n" + PDF_TIP)


def download_pdf(url: str, dest: Path) -> None:
    try:
        _download_pdf(url, dest)
    except RuntimeError:
        raise
    except Exception as e:
        raise RuntimeError(download_error(url.strip(), e)) from e


def _download_pdf(url: str, dest: Path) -> None:
    url = url.strip()
    m = re.match(r"https?://(www\.)?arxiv\.org/(abs|pdf)/([^?#]+?)(\.pdf)?$", url)
    if m:
        url = f"https://arxiv.org/pdf/{m.group(3)}"
    m = re.match(r"https?://openreview\.net/forum\?id=(.+)", url)
    if m:
        url = f"https://openreview.net/pdf?id={m.group(1)}"
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) PaperTranslator/1.0"}
    with httpx.Client(follow_redirects=True, timeout=60, headers=headers) as c:
        r = c.get(url)
        r.raise_for_status()
        if not r.content.startswith(b"%PDF"):
            html = r.text
            pdf = None
            mm = re.search(r'<meta[^>]+name=["\']citation_pdf_url["\'][^>]+content=["\']([^"\']+)', html, re.I) \
                or re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']citation_pdf_url', html, re.I)
            if mm:
                pdf = unescape(mm.group(1))
            else:
                mm = re.search(r'href=["\']([^"\']+\.pdf(\?[^"\']*)?)["\']', html, re.I)
                if mm:
                    pdf = unescape(mm.group(1))
            if not pdf:
                raise RuntimeError("這個網址不是 PDF，頁面裡也找不到 PDF 連結。\n網址：" + url + "\n\n" + PDF_TIP)
            r = c.get(urljoin(str(r.url), pdf))
            r.raise_for_status()
            if not r.content.startswith(b"%PDF"):
                raise RuntimeError("找到的連結不是 PDF，這篇論文可能需要登入或訂閱才能下載。\n網址：" + url + "\n\n" + PDF_TIP)
        dest.write_bytes(r.content)


def run_job(jid: str, opts: dict) -> None:
    d = JOBS / jid
    meta_path = d / "meta.json"
    meta = json.loads(meta_path.read_text("utf-8"))
    meta["status"] = "running"
    save_meta(meta_path, meta)
    try:
        src = d / "original.pdf"
        if opts.get("url") and not src.exists():  # 重新翻譯時不用再下載一次
            set_status(jid, "下載論文中", 3)
            download_pdf(opts["url"], src)

        check_stop(jid)
        set_status(jid, "讀取論文文字與版面", 8)
        paper = pipeline.extract(src)
        if not any(b.translate for b in paper.blocks):
            raise RuntimeError("這份 PDF 讀不到文字，可能是掃描檔（圖片型 PDF），目前版本還不支援。")
        meta["title"] = paper.title
        meta["pages"] = paper.page_count

        shutil.rmtree(d / "figures", ignore_errors=True)  # 舊版擷取的圖表圖片（已改存在 images）
        check_stop(jid)
        set_status(jid, "存下論文裡的圖片", 12)
        shutil.rmtree(d / "images", ignore_errors=True)
        job_images(d)

        need_ai = opts["summary"] or opts["translate"]
        b = opts.get("backend", "api")
        def switched(old, new):
            note = f"「{old}」額度用完或目前太忙，已自動改用「{new}」繼續。"
            STATUS.setdefault(jid, {})["note"] = note
            print(f"[{jid}] {note}")
        t = tr.Translator(key_for(b), opts["model"], b, fallback_chain(b, opts["model"]), switched) if need_ai else None
        summary = None
        if opts["summary"]:
            check_stop(jid)
            set_status(jid, "整理重點與專有名詞（約 1 到 2 分鐘）", 20)
            full = "\n\n".join(b.text for b in paper.blocks if b.kind != "ref")  # 表格數字也要給摘要用
            summary = t.summarize(full)
            meta["title_zh"] = summary.get("title_zh", "")

        if opts["translate"]:
            todo, joined = join_page_breaks(paper.blocks)
            check_stop(jid)
            set_status(jid, f"翻譯中（共 {len(todo)} 段）", 30)

            def prog(done, total):
                set_status(jid, f"翻譯中（{done}/{total} 批完成）", 30 + int(55 * done / total))

            zh = t.translate_blocks(todo, (summary or {}).get("glossary"), progress=prog,
                                    should_stop=lambda: jid in STOP)
            split_page_breaks(zh, joined)
            for b in paper.blocks:
                b.zh = zh.get(b.id, "")
            missing = sum(1 for b in paper.blocks if b.translate and not b.zh)
            meta["missing_blocks"] = missing

            if opts["layout_pdf"]:
                check_stop(jid)
                set_status(jid, "產生保留版面的中文 PDF", 88)
                pipeline.build_translated_pdf(paper, d / "translated.pdf")
                pipeline.build_side_by_side_pdf(src, d / "translated.pdf", d / "side_by_side.pdf")

        set_status(jid, "整理筆記", 95)
        result = {
            "title": paper.title,
            "summary": summary,
            "pages": [[block_json(b) for b in paper.blocks if b.page == p] for p in range(paper.page_count)],
        }
        (d / "result.json").write_text(json.dumps(result, ensure_ascii=False), "utf-8")
        (d / "notes.md").write_text(build_markdown(meta, result), "utf-8")
        if t:
            meta["usage"] = t.usage
            c = t.cost_usd()
            meta["cost_usd"] = round(c, 3) if c is not None else None
            meta["backend"] = t.backend
            if t.switches:
                meta["model_switches"] = t.switches
        meta["status"] = "done"
        meta["finished"] = datetime.now().isoformat(timespec="seconds")
        save_meta(meta_path, meta)
        set_status(jid, "完成", 100, done=True)
    except tr.StoppedError:
        STOP.discard(jid)
        meta["status"] = "stopped"
        meta["error"] = None
        save_meta(meta_path, meta)
        set_status(jid, "已停止", 0, done=True)
    except Exception as e:
        traceback.print_exc()
        msg = str(e)
        if opts.get("backend") == "api" and ("authentication" in msg.lower() or "x-api-key" in msg.lower()):
            msg = "API 金鑰無效或未設定，請到右上角「設定」填入金鑰。"
        meta["status"] = "error"
        meta["error"] = msg
        save_meta(meta_path, meta)
        set_status(jid, "發生錯誤", 100, error=msg, done=True)
    finally:
        STOP.discard(jid)


CUT = "⟦接續⟧"


def join_page_breaks(blocks) -> tuple[list[dict], dict[str, str]]:
    """跨頁被切斷的段落（下一頁開頭是小寫、上一頁最後一段沒有句號）合在一起翻譯，中間放分隔記號。
    分開送的話，AI 常會把後半句併進前一段，後面每一段的譯文都跟著錯位。
    回傳 (要翻譯的段落, {前段 id: 後段 id})。"""
    tr_blocks = [b for b in blocks if b.translate]
    # 每頁最後一段內文、下一頁第一段內文（中間的頁首頁尾、頁碼不算）
    body = {}
    for b in tr_blocks:
        if b.kind == "body":
            body.setdefault(b.page, []).append(b)
    joined: dict[str, str] = {}
    for pno, items in body.items():
        nxt = body.get(pno + 1)
        if not nxt:
            continue
        a, b = items[-1], nxt[0]
        if (b.text[:1].islower() and not a.text.rstrip().endswith((".", "!", "?", ":", "”", '"', ")"))
                and a.id not in joined.values()):
            joined[a.id] = b.id
    todo = []
    for b in tr_blocks:
        if b.id in joined.values():
            continue
        text = b.text
        if b.id in joined:
            nxt = next(x for x in tr_blocks if x.id == joined[b.id])
            text = f"{b.text} {CUT} {nxt.text}"
        todo.append({"id": b.id, "text": text, "kind": b.kind})
    return todo, joined


def split_page_breaks(zh: dict[str, str], joined: dict[str, str]) -> None:
    """把合在一起翻譯的段落，從分隔記號的位置切回兩段。記號不見時整段留給前段。"""
    for a, b in joined.items():
        t = zh.get(a, "")
        if CUT in t:
            left, right = t.split(CUT, 1)
            zh[a], zh[b] = left.strip(), right.strip()


def build_markdown(meta: dict, res: dict) -> str:
    s = res.get("summary") or {}
    out = [f"# {s.get('title_zh') or res['title']}", ""]
    if s.get("title_zh"):
        out += [f"> 原標題：{res['title']}", ""]
    if meta.get("source"):
        out += [f"- 來源：{meta['source']}"]
    out += [f"- 整理日期：{meta['created'][:10]}", ""]
    if s:
        out += ["## 一句話總結", s["one_liner"], "", "## 研究問題", s["research_question"], "",
                "## 方法", s["method"], "", "## 主要發現"] + [f"- {x}" for x in s["findings"]]
        out += ["", "## 貢獻"] + [f"- {x}" for x in s["contributions"]]
        out += ["", "## 限制"] + [f"- {x}" for x in s["limitations"]]
        out += ["", "## 關鍵字", "、".join(s["keywords"]), "", "## 名詞對照表", "",
                "| 英文 | 中文 | 說明 |", "|---|---|---|"]
        out += [f"| {g['en']} | {g['zh']} | {g['note']} |" for g in s["glossary"]]
        out.append("")
    if any(b["zh"] for p in res["pages"] for b in p):
        out += ["## 全文翻譯", ""]
        for i, page in enumerate(res["pages"]):
            out += [f"<!-- 第 {i + 1} 頁 -->"]
            for b in page:
                if not b["zh"]:
                    continue
                out += [f"### {b['zh']}" if b["kind"] == "heading" else b["zh"], ""]
    return "\n".join(out)


def block_json(b: pipeline.Block) -> dict:
    # 版面資訊（位置、字級）也存起來，之後單段重翻時才能重建中文 PDF
    out = {"id": b.id, "kind": b.kind, "text": b.text, "zh": b.zh, "translate": b.translate,
           "bbox": [round(x, 2) for x in b.bbox], "size": round(b.size, 2), "bold": b.bold, "color": b.color}
    if b.kind == "cell":  # 表格的一格：網頁上依列、欄排回表格
        out.update(table=b.table, row=b.row, col=b.col)
    return out


# ------------------------------------------------------------------ 圖片
IMG_VERSION = 1  # 找圖的規則改了就加 1，舊論文下次打開時會重新找
IMG_LOCK = threading.Lock()


def job_images(d: Path) -> list[dict]:
    """論文裡的圖片、圖表（存成 PNG 放在 images/）。舊論文第一次打開時才找，不用重新翻譯。"""
    idx = d / "images" / "index.json"
    with IMG_LOCK:
        try:
            j = json.loads(idx.read_text("utf-8"))
            if j.get("v") == IMG_VERSION:
                return j["images"]
        except Exception:
            pass
        src = d / "original.pdf"
        if not src.exists():
            return []
        shutil.rmtree(d / "images", ignore_errors=True)
        try:
            imgs = pipeline.extract_images(src, d / "images")
        except Exception as e:
            print(f"  找圖片失敗 {d.name}：{e}")
            imgs = []
        idx.parent.mkdir(exist_ok=True)
        idx.write_text(json.dumps({"v": IMG_VERSION, "images": imgs}, ensure_ascii=False), "utf-8")
        return imgs


@app.get("/api/jobs/<jid>/images")
def api_images(jid):
    d = job_dir(jid)
    if not (d / "meta.json").exists():
        abort(404)
    return jsonify(images=job_images(d))


@app.get("/api/jobs/<jid>/images.zip")
def images_zip(jid):
    d = job_dir(jid)
    meta = json.loads((d / "meta.json").read_text("utf-8"))
    imgs = job_images(d)
    if not imgs:
        return jsonify(message="這篇論文沒有找到圖片"), 404
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for im in imgs:
            z.write(d / "images" / im["file"], im["file"])
    buf.seek(0)
    return send_file(buf, mimetype="application/zip", as_attachment=True,
                     download_name=f"{base_of(meta)}_圖片.zip")


# 同一篇論文同時只能有一個重翻在寫檔
EDIT_LOCKS: dict[str, threading.Lock] = {}


def rebuild_outputs(d: Path, meta: dict, result: dict, changed: dict[str, str]) -> str | None:
    """依 result.json 的譯文更新中文 PDF、對照 PDF。changed = {段落 id: 舊譯文}。
    回傳警告訊息（沒有問題則為 None）。"""
    if not meta["options"].get("layout_pdf") or not (d / "translated.pdf").exists() or not changed:
        return None
    src = d / "original.pdf"
    tmp = d / "translated.tmp.pdf"
    blocks = [b for p in result["pages"] for b in p]
    if any("bbox" not in b for b in blocks):
        # 舊版結果沒有存位置：重新分析版面找回這幾段的位置，直接在現有的中文 PDF 上改這幾段
        fresh = pipeline.extract(src).blocks
        by_id = {b.id: b for b in fresh}
        page_blocks: dict[int, list] = {}
        for f in fresh:
            page_blocks.setdefault(f.page, []).append(f)
        page_of = {b["id"]: pno for pno, p in enumerate(result["pages"]) for b in p}
        changes, lost = [], 0
        for b in blocks:
            if b["id"] not in changed:
                continue
            f = by_id.get(b["id"])
            if not f or f.text != b["text"]:
                f = next((x for x in page_blocks.get(page_of[b["id"]], []) if x.text == b["text"]), None)
            if not f:
                lost += 1
                continue
            blk = pipeline.Block(id=b["id"], page=f.page, bbox=f.bbox, text=b["text"], size=f.size, bold=f.bold,
                                 kind=b["kind"], zh=b["zh"], color=f.color)
            changes.append((blk, changed[b["id"]]))
        if changes:
            pipeline.patch_translated_pdf(d / "translated.pdf", tmp, changes, page_blocks)
            tmp.replace(d / "translated.pdf")
        warn = None
        if lost:
            warn = (f"網頁上的譯文已更新，但有 {lost} 段在中文 PDF 裡找不到原本的位置（這篇是舊版程式分析的），"
                    "PDF 裡那幾段沒有更新。想讓 PDF 完全一致，請用「整篇重新翻譯」。")
        if not changes:
            return warn
    else:
        paper = pipeline.Paper(path=src, page_count=len(result["pages"]))
        for pno, page in enumerate(result["pages"]):
            for b in page:
                paper.blocks.append(pipeline.Block(
                    id=b["id"], page=pno, bbox=tuple(b["bbox"]), text=b["text"], size=b["size"], bold=b["bold"],
                    kind=b["kind"], translate=bool(b.get("translate") or b.get("zh")), zh=b.get("zh", ""),
                    color=b.get("color", 0)))
        pipeline.build_translated_pdf(paper, tmp)
        tmp.replace(d / "translated.pdf")
        warn = None
    if (d / "side_by_side.pdf").exists():
        tmp = d / "side_by_side.tmp.pdf"
        pipeline.build_side_by_side_pdf(src, d / "translated.pdf", tmp)
        tmp.replace(d / "side_by_side.pdf")
    return warn


# 正在重翻段落的論文：{jid: {token, state(running/done/error), kind, ids, total, chunks, done_chunks,
#                            stage, started, finished, result, error}}
# 重翻可能要好幾分鐘，所以在背景做；網頁從 /api/jobs/<jid> 的 edit 看進度，做完後套用 result。
EDITS: dict[str, dict] = {}


def edit_view(jid: str) -> dict | None:
    e = EDITS.get(jid)
    if not e:
        return None
    out = {k: v for k, v in e.items() if k != "ids"}
    out["waited"] = int((e.get("finished") or time.time()) - e["started"])
    return out


def edit_running(jid: str) -> bool:
    return (EDITS.get(jid) or {}).get("state") == "running"


@app.post("/api/jobs/<jid>/retranslate_blocks")
def retranslate_blocks(jid):
    """重新翻譯指定的幾段（或所有沒翻到的段落），可以附上補充要求。
    收到要求後馬上回應，實際翻譯在背景進行，進度放在 EDITS。"""
    d = job_dir(jid)
    body = request.get_json(force=True)
    with QUEUE_LOCK:
        if jid in QUEUE:
            return jsonify(message="這篇正在處理或排隊中，請等它完成後再重翻段落"), 400
    meta = json.loads((d / "meta.json").read_text("utf-8"))
    if meta.get("status") != "done":
        return jsonify(message="這篇還沒處理完成"), 400
    ok, why = ready()
    if not ok:
        return jsonify(message=why), 400
    lock = EDIT_LOCKS.setdefault(jid, threading.Lock())
    if not lock.acquire(blocking=False):
        return jsonify(message="這篇有其他段落正在重翻，等它完成後再試"), 409
    try:
        result = json.loads((d / "result.json").read_text("utf-8"))
        flat = [b for p in result["pages"] for b in p]
        by_id = {b["id"]: b for b in flat}
        if body.get("missing"):
            ids = [b["id"] for b in flat if b.get("translate", b["kind"] not in ("skip", "ref")) and not b.get("zh")]
        else:
            ids = [i for i in body.get("ids") or [] if i in by_id]
        if not ids:
            lock.release()
            return jsonify(message="沒有需要重新翻譯的段落"), 400
        if len(ids) > 400:
            lock.release()
            return jsonify(message="一次最多重翻 400 段，請改用「重新翻譯整篇」"), 400
        note = (body.get("note") or "").strip()[:1000]
        # 附上前後段當上下文，讓被切開的句子也能翻得通順
        idx = {b["id"]: i for i, b in enumerate(flat)}
        todo = []
        for i in ids:
            k = idx[i]
            todo.append({"id": i, "text": by_id[i]["text"], "kind": by_id[i]["kind"], "old": by_id[i].get("zh", ""),
                         "before": flat[k - 1]["text"][-300:] if k > 0 else "",
                         "after": flat[k + 1]["text"][:300] if k + 1 < len(flat) else ""})
        cfg = load_config()
        m = model_for(backend(), cfg)
        t = tr.Translator(api_key(), m, backend(), fallback_chain(backend(), m, cfg))
    except Exception:
        lock.release()
        raise
    chunks = -(-len(todo) // tr.RETRANSLATE_CHUNK)
    token = uuid.uuid4().hex[:8]
    EDITS[jid] = {"token": token, "state": "running", "kind": "missing" if body.get("missing") else "blocks",
                  "ids": ids, "busy": ids, "total": len(ids), "chunks": chunks, "done_chunks": 0,
                  "stage": "翻譯中", "started": time.time(), "finished": None, "result": None, "error": None}
    bump(jid)
    threading.Thread(target=_run_edit, args=(jid, d, result, flat, by_id, ids, todo, note, t, lock),
                     daemon=True).start()
    return jsonify(ok=True, started=True, token=token, total=len(ids), chunks=chunks)


def _run_edit(jid, d, result, flat, by_id, ids, todo, note, t, lock) -> None:
    e = EDITS[jid]

    def prog(done, total):
        e["done_chunks"] = done
        bump(jid)

    try:
        glossary = (result.get("summary") or {}).get("glossary")
        zh = t.retranslate(todo, glossary, note, progress=prog)
        old = {i: by_id[i].get("zh", "") for i in ids}
        zh = {i: v for i, v in zh.items() if i in old and v.strip()}  # 只收這次要求重翻的段落
        for i, text in zh.items():
            by_id[i]["zh"] = text.strip()
            by_id[i]["translate"] = True
        changed = {i: old[i] for i in zh}
        meta = json.loads((d / "meta.json").read_text("utf-8"))  # 重讀一次：翻譯期間可能有其他變動
        e["stage"] = "更新中文 PDF 與筆記"
        bump(jid)
        try:
            warn = rebuild_outputs(d, meta, result, changed)
        except Exception as ex:  # PDF 更新失敗不影響網頁上的譯文
            traceback.print_exc()
            warn = f"網頁上的譯文已更新，但中文 PDF 更新失敗：{ex}"

        (d / "result.json").write_text(json.dumps(result, ensure_ascii=False), "utf-8")
        (d / "notes.md").write_text(build_markdown(meta, result), "utf-8")
        meta["missing_blocks"] = sum(1 for b in flat if b.get("translate", b["kind"] not in ("skip", "ref"))
                                     and not b.get("zh"))
        c = t.cost_usd()
        if c is not None:
            meta["cost_usd"] = round((meta.get("cost_usd") or 0) + c, 3)
        meta["edited"] = datetime.now().isoformat(timespec="seconds")
        if t.switches:
            meta["model_switches"] = meta.get("model_switches", []) + t.switches
        switched = (f"「{t.switches[0]['from']}」額度用完或目前太忙，這次改用「{t.model}」重翻。") if t.switches else ""
        e["result"] = dict(switched=switched, updated={i: by_id[i]["zh"] for i in zh},
                           failed=[i for i in ids if i not in zh], warning=warn,
                           missing_blocks=meta["missing_blocks"])
        save_meta(d / "meta.json", meta)
        e["state"] = "done"
    except Exception as ex:
        traceback.print_exc()
        e["state"] = "error"
        e["error"] = f"重新翻譯失敗：{ex}"
    finally:
        e["finished"] = time.time()
        e["busy"] = []
        lock.release()
        bump(jid)


def enqueue(jid: str) -> None:
    with QUEUE_LOCK:
        if jid not in QUEUE:
            QUEUE.append(jid)
        set_status(jid, "排隊中", 0, queued=True)
        QUEUE_LOCK.notify()


def worker() -> None:
    while True:
        with QUEUE_LOCK:
            while not QUEUE:
                QUEUE_LOCK.wait()
            jid = QUEUE[0]
        d = JOBS / jid
        if (d / "meta.json").exists():
            meta = json.loads((d / "meta.json").read_text("utf-8"))
            STATUS[jid] = {"stage": "準備中", "percent": 1}
            run_job(jid, meta["options"])
        with QUEUE_LOCK:
            if QUEUE and QUEUE[0] == jid:
                QUEUE.pop(0)
        bump(jid)


def requeue_unfinished() -> None:
    """程式重開時，把上次還沒處理完的論文重新排進佇列。"""
    metas = []
    for p in JOBS.glob("*/meta.json"):
        try:
            m = json.loads(p.read_text("utf-8"))
        except Exception:
            continue
        if m.get("status") in ("queued", "running"):
            metas.append(m)
    for m in sorted(metas, key=lambda m: m["created"]):
        m["status"] = "queued"
        (JOBS / m["id"] / "meta.json").write_text(json.dumps(m, ensure_ascii=False, indent=2), "utf-8")
        enqueue(m["id"])


# 下載時的檔名：原檔名 + _ + 類型；原文 PDF 就用原本的檔名
SUFFIX = {
    "original.pdf": "",
    "translated.pdf": "_中文.pdf",
    "side_by_side.pdf": "_中英對照.pdf",
    "notes.md": "_筆記.md",
}


def clean_name(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", name).strip(" ._")
    return name[:80] or "paper"


def base_name_for(kind: str, item) -> str:
    if kind == "file":
        return clean_name(Path(item.filename).stem)
    url = item.split("#")[0].rstrip("/")
    m = re.search(r"arxiv\.org/(?:abs|pdf)/([^?]+?)(?:\.pdf)?$", url)
    if m:
        return clean_name("arXiv_" + m.group(1))
    m = re.search(r"[?&]id=([^&]+)", url)
    if m:
        return clean_name(m.group(1))
    return clean_name(Path(url.split("?")[0]).stem)


def base_of(meta: dict) -> str:
    return meta.get("base_name") or clean_name(Path(meta.get("source") or meta["id"]).stem)


def download_name(meta: dict, rel: str) -> str:
    rel = rel.replace("\\", "/")
    if rel == "original.pdf":
        return f"{base_of(meta)}.pdf"
    if rel in SUFFIX:
        return f"{base_of(meta)}{SUFFIX[rel]}"
    return f"{base_of(meta)}_{Path(rel).name}"


# ------------------------------------------------------------------ folders

FOLDERS = DATA / "folders.json"
FOLDER_LOCK = threading.Lock()


def load_folders() -> list[dict]:
    if FOLDERS.exists():
        try:
            return json.loads(FOLDERS.read_text("utf-8"))
        except Exception:
            pass
    return []


def save_folders(items: list[dict]) -> None:
    FOLDERS.write_text(json.dumps(items, ensure_ascii=False, indent=2), "utf-8")
    bump()


def clean_folder_name(name) -> str:
    return re.sub(r"\s+", " ", str(name or "")).strip()[:60]


@app.get("/api/folders")
def list_folders():
    return jsonify(load_folders())


@app.post("/api/folders")
def create_folder():
    name = clean_folder_name((request.get_json(force=True) or {}).get("name"))
    if not name:
        return jsonify(message="請輸入分類資料夾名稱"), 400
    with FOLDER_LOCK:
        items = load_folders()
        if any(f["name"] == name for f in items):
            return jsonify(message="已經有同名的分類資料夾"), 400
        f = {"id": uuid.uuid4().hex[:8], "name": name, "created": datetime.now().isoformat(timespec="seconds")}
        items.append(f)
        save_folders(items)
    return jsonify(f)


@app.patch("/api/folders/<fid>")
def rename_folder(fid):
    name = clean_folder_name((request.get_json(force=True) or {}).get("name"))
    if not name:
        return jsonify(message="請輸入分類資料夾名稱"), 400
    with FOLDER_LOCK:
        items = load_folders()
        f = next((x for x in items if x["id"] == fid), None)
        if not f:
            abort(404)
        if any(x["name"] == name and x["id"] != fid for x in items):
            return jsonify(message="已經有同名的分類資料夾"), 400
        f["name"] = name
        save_folders(items)
    return jsonify(f)


def _set_folder(jid: str, fid: str | None, pos: int | None = None) -> None:
    """pos：在資料夾裡的排列位置（使用者拖曳排序）；換資料夾時沒給就清掉，排在最上面。"""
    p = JOBS / jid / "meta.json"
    m = json.loads(p.read_text("utf-8"))
    if pos is not None:
        m["pos"] = pos
    elif m.get("folder") != fid:
        m.pop("pos", None)
    if fid:
        m["folder"] = fid
    else:
        m.pop("folder", None)
        m.pop("pos", None)
    p.write_text(json.dumps(m, ensure_ascii=False, indent=2), "utf-8")
    bump(jid)


@app.delete("/api/folders/<fid>")
def delete_folder(fid):
    """只刪資料夾，裡面的論文移回「未分類」，不會被刪掉。"""
    with FOLDER_LOCK:
        items = load_folders()
        if not any(x["id"] == fid for x in items):
            abort(404)
        save_folders([x for x in items if x["id"] != fid])
        for p in JOBS.glob("*/meta.json"):
            try:
                if json.loads(p.read_text("utf-8")).get("folder") == fid:
                    _set_folder(p.parent.name, None)
            except Exception:
                continue
    return jsonify(ok=True)


@app.post("/api/jobs/move")
def move_jobs():
    """把幾篇論文移到資料夾；folder 為空表示移回未分類。"""
    body = request.get_json(force=True) or {}
    fid = body.get("folder") or None
    if fid and not any(x["id"] == fid for x in load_folders()):
        return jsonify(message="找不到這個分類資料夾"), 400
    ok_id = lambda i: isinstance(i, str) and re.fullmatch(r"[0-9a-f]{12}", i)
    ids = [i for i in body.get("ids") or [] if ok_id(i)]
    # order：拖到資料夾裡某個位置時，資料夾內全部論文的新順序
    order = [i for i in body.get("order") or [] if ok_id(i)] if fid else []
    moved = 0
    with FOLDER_LOCK:
        for jid in ids:
            if (JOBS / jid / "meta.json").exists() and jid not in order:
                _set_folder(jid, fid)
                moved += 1
        for n, jid in enumerate(order):
            if (JOBS / jid / "meta.json").exists():
                _set_folder(jid, fid, n)
                moved += jid in ids
    return jsonify(ok=True, moved=moved)


@app.post("/api/folders/order")
def order_folders():
    """拖曳調整資料夾的上下順序。"""
    ids = (request.get_json(force=True) or {}).get("ids") or []
    with FOLDER_LOCK:
        items = load_folders()
        rank = {fid: n for n, fid in enumerate(ids)}
        items.sort(key=lambda f: rank.get(f["id"], len(rank)))
        for n, f in enumerate(items):
            f["pos"] = n
        save_folders(items)
    return jsonify(ok=True)


@app.post("/api/jobs")
def create_job():
    cfg = load_config()
    urls = [u.strip() for u in re.split(r"[\s]+", request.form.get("urls") or request.form.get("url") or "")
            if u.strip().lower().startswith(("http://", "https://"))]
    files = [f for f in request.files.getlist("file") if f and f.filename]
    if not urls and not files:
        return jsonify(message="請上傳 PDF 或貼上論文連結（一行一個）"), 400
    base_opts = {
        "translate": request.form.get("translate") == "1",
        "layout_pdf": request.form.get("layout_pdf") == "1",
        "summary": request.form.get("summary") == "1",
        "model": request.form.get("model") if request.form.get("model") is not None else model_for(backend(), cfg),
        "backend": backend(),
    }
    ok, why = ready()
    if (base_opts["translate"] or base_opts["summary"]) and not ok:
        return jsonify(message=why), 400
    batch = uuid.uuid4().hex[:8]
    folder = request.form.get("folder") or None
    if folder and not any(x["id"] == folder for x in load_folders()):
        folder = None
    ids, skipped = [], []
    items = [("file", f) for f in files] + [("url", u) for u in urls]
    for i, (kind, item) in enumerate(items):
        jid = uuid.uuid4().hex[:12]
        d = JOBS / jid
        d.mkdir(parents=True)
        if kind == "file":
            item.save(d / "original.pdf")
            if (d / "original.pdf").read_bytes()[:4] != b"%PDF":
                shutil.rmtree(d)
                skipped.append(item.filename)
                continue
        name = item.filename if kind == "file" else item
        opts = dict(base_opts, url=item if kind == "url" else "")
        meta = {"id": jid, "batch": batch, "source": name, "status": "queued", "options": opts, "title": name,
                **({"folder": folder} if folder else {}),
                "base_name": base_name_for(kind, item),
                # 同一批用微秒排序，確保清單順序和加入順序一致
                "created": datetime.now().isoformat(timespec="microseconds")}
        save_meta(d / "meta.json", meta)
        enqueue(jid)
        ids.append(jid)
    if not ids:
        return jsonify(message="上傳的檔案都不是 PDF"), 400
    return jsonify(ids=ids, id=ids[0], batch=batch, skipped=skipped)


@app.post("/api/jobs/<jid>/retry")
def retry_job(jid):
    d = job_dir(jid)
    meta = json.loads((d / "meta.json").read_text("utf-8"))
    if meta["status"] in ("queued", "running"):
        return jsonify(ok=True)
    if edit_running(jid):
        return jsonify(message="這篇正在重翻段落，請等它完成後再整篇重新翻譯"), 400
    if not meta["options"].get("url") and not (d / "original.pdf").exists():
        return jsonify(message="找不到原始 PDF，請重新上傳"), 400
    body = request.get_json(silent=True) or {}
    if meta["status"] == "done" or body.get("current"):
        # 重新翻譯，或出錯後「換模型重新處理」：改用目前設定的翻譯方式與模型，版面會用最新的程式重新分析
        cfg = load_config()
        meta["options"]["backend"] = backend()
        meta["options"]["model"] = model_for(backend(), cfg)
        if meta["status"] == "done":
            meta["retranslated"] = meta.get("retranslated", 0) + 1
        ok, why = ready()
        if not ok:
            return jsonify(message=why), 400
    for k in ("missing_blocks", "usage", "cost_usd", "finished", "model_switches"):
        meta.pop(k, None)
    meta.update(status="queued", error=None)
    save_meta(d / "meta.json", meta)
    STATUS.pop(jid, None)
    enqueue(jid)
    return jsonify(ok=True)


@app.post("/api/jobs/<jid>/stop")
def stop_job(jid):
    d = job_dir(jid)
    with QUEUE_LOCK:
        if jid not in QUEUE:
            return jsonify(ok=True)
        if QUEUE[0] == jid:  # 正在處理：做完目前這一小段後停下來
            STOP.add(jid)
            set_status(jid, "正在停止…（等目前這一小段完成）", (STATUS.get(jid) or {}).get("percent", 0))
            return jsonify(ok=True, stopping=True)
        QUEUE.remove(jid)
    meta = json.loads((d / "meta.json").read_text("utf-8"))
    meta["status"] = "stopped"
    save_meta(d / "meta.json", meta)
    STATUS.pop(jid, None)
    return jsonify(ok=True)


@app.get("/api/pulse")
def api_pulse():
    """網頁每 1 到 3 秒問一次：有沒有東西變了（rev），哪幾篇變了（jobs），現在有沒有工作在跑（busy）。
    boot 是這次啟動的時間，工具重開過的話網頁會整個重新抓一次。"""
    with REV_LOCK:
        return jsonify(boot=STARTED, rev=REV["n"], jobs=JOB_REV,
                       busy=bool(QUEUE) or any(e["state"] == "running" for e in EDITS.values()))


@app.get("/api/queue")
def queue_info():
    with QUEUE_LOCK:
        return jsonify(queue=list(QUEUE))


@app.get("/api/jobs")
def list_jobs():
    items = []
    for p in JOBS.glob("*/meta.json"):
        try:
            m = json.loads(p.read_text("utf-8"))
        except Exception:
            continue
        if m["id"] in QUEUE:
            m["queue_pos"] = QUEUE.index(m["id"])  # 0 = 正在處理
            if m["queue_pos"] == 0:
                st = STATUS.get(m["id"]) or {}
                m["progress"] = st.get("percent", 0)
                m["stage"] = st.get("stage", "")
                m["stopping"] = m["id"] in STOP
        elif m.get("status") in ("queued", "running"):
            m["status"] = "stopped"  # 程式被關掉而中斷
        e = EDITS.get(m["id"])
        if e and e["state"] == "running":
            m["editing"] = {"total": e["total"], "chunks": e["chunks"], "done_chunks": e["done_chunks"]}
        items.append(m)
    items.sort(key=lambda m: m["created"], reverse=True)
    return jsonify(items)


@app.get("/api/jobs/<jid>")
def get_job(jid):
    d = job_dir(jid)
    if not d.exists():
        abort(404)
    meta = json.loads((d / "meta.json").read_text("utf-8"))
    if meta.get("status") in ("queued", "running") and jid not in QUEUE:
        meta["status"] = "stopped"
    st = STATUS.get(jid)
    if st and st.get("since"):
        st = {**st, "waited": int(time.time() - st["since"])}
    out = {"meta": meta, "status": st, "stopping": jid in STOP,
           "queue_pos": QUEUE.index(jid) if jid in QUEUE else None, "edit": edit_view(jid)}
    if meta["status"] == "done":
        out["result"] = json.loads((d / "result.json").read_text("utf-8"))
        out["files"] = {k: (d / k).exists() for k in
                        ("original.pdf", "translated.pdf", "side_by_side.pdf", "notes.md")}
    return jsonify(out)


@app.delete("/api/jobs/<jid>")
def delete_job(jid):
    d = job_dir(jid)
    with QUEUE_LOCK:
        if jid in QUEUE and QUEUE[0] != jid:  # 正在處理的那篇不能中途刪
            QUEUE.remove(jid)
        elif jid in QUEUE:
            return jsonify(message="這篇正在處理中，請等它完成後再刪除"), 400
    if jid in EDITS and EDITS[jid]["state"] == "running":
        return jsonify(message="這篇正在重翻段落，請等它完成後再刪除"), 400
    if d.exists():
        shutil.rmtree(d)
    STATUS.pop(jid, None)
    EDITS.pop(jid, None)
    bump(jid)
    return jsonify(ok=True)


@app.get("/files/<jid>/<path:name>")
def job_file(jid, name):
    d = job_dir(jid)
    if request.args.get("dl") == "1":
        meta = json.loads((d / "meta.json").read_text("utf-8"))
        return send_from_directory(d, name, as_attachment=True, download_name=download_name(meta, name))
    return send_from_directory(d, name)


@app.get("/api/jobs/<jid>/zip")
def job_zip(jid):
    d = job_dir(jid)
    meta = json.loads((d / "meta.json").read_text("utf-8"))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        add_job_to_zip(z, d, meta, "")
    buf.seek(0)
    return send_file(buf, mimetype="application/zip", as_attachment=True,
                     download_name=f"{base_of(meta)}_全部.zip")


def add_job_to_zip(z, d: Path, meta: dict, prefix: str) -> None:
    for p in d.rglob("*"):
        if not p.is_file() or p.name in ("meta.json", "result.json"):
            continue
        rel = p.relative_to(d).as_posix()
        if rel.startswith("figures/") or rel == "images/index.json":  # 舊版的圖表資料夾、圖片清單不打包
            continue
        if rel.startswith("images/"):
            z.write(p, prefix + "圖片/" + p.name)
            continue
        # 主要檔案改成「原檔名_類型」，原文 PDF 用原本的檔名
        arc = download_name(meta, rel) if rel in SUFFIX else rel
        z.write(p, prefix + arc)


@app.get("/api/batches/<bid>/zip")
def batch_zip(bid):
    if not re.fullmatch(r"[0-9a-f]{8}", bid):
        abort(404)
    buf = io.BytesIO()
    n = 0
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for mp in sorted(JOBS.glob("*/meta.json")):
            meta = json.loads(mp.read_text("utf-8"))
            if meta.get("batch") != bid or meta.get("status") != "done":
                continue
            n += 1
            add_job_to_zip(z, mp.parent, meta, f"{n:02d}_{base_of(meta)}/")
    if not n:
        return jsonify(message="這批還沒有處理完成的論文"), 400
    buf.seek(0)
    return send_file(buf, mimetype="application/zip", as_attachment=True,
                     download_name=f"論文批次_{datetime.now():%Y%m%d}_{n}篇.zip")


def shrink_old_pdfs() -> None:
    """舊版產生的中文 PDF 會重複嵌入整套中文字型（可達數百 MB），啟動時在背景幫忙縮小。
    每個檔案只檢查一次（記在 data/shrunk.json）：原文本來就很大的論文縮不小，不用每次開啟都重做。
    等工具開好、畫面出來之後才開始，避免拖慢開啟速度。"""
    time.sleep(30)
    import pymupdf
    done_path = DATA / "shrunk.json"
    try:
        done = json.loads(done_path.read_text("utf-8"))
    except Exception:
        done = {}
    for d in JOBS.iterdir():
        for name in ("translated.pdf", "side_by_side.pdf"):
            f = d / name
            try:
                if not f.exists() or f.stat().st_size < 20 * 1024 * 1024:
                    continue
                key = f"{d.name}/{name}"
                if done.get(key) == [f.stat().st_size, int(f.stat().st_mtime)]:
                    continue
                if d.name in QUEUE or d.name in EDITS:  # 正在處理的論文，下次開啟再說
                    continue
                tmp = f.with_suffix(".tmp.pdf")
                doc = pymupdf.open(f)
                doc.subset_fonts()
                doc.save(tmp, garbage=4, deflate=True)
                doc.close()
                old = f.stat().st_size
                if tmp.stat().st_size < old * 0.9:
                    tmp.replace(f)
                    print(f"  已縮小 {key}：{old // 1048576} MB → {f.stat().st_size // 1048576} MB")
                else:
                    tmp.unlink()
                done[key] = [f.stat().st_size, int(f.stat().st_mtime)]
                done_path.write_text(json.dumps(done, ensure_ascii=False, indent=1), "utf-8")
            except Exception as e:
                print(f"  縮小 {f} 失敗：{e}")


def port_in_use(port: int) -> bool:
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        return sock.connect_ex(("127.0.0.1", port)) == 0


# ------------------------------------------------------------------ 視窗關閉就自動結束
# 沒有黑色視窗之後，改由網頁定時回報「我還開著」；所有視窗都關掉一段時間就結束程式。
CLIENTS: dict[str, float] = {}
CLIENTS_LOCK = threading.Lock()
STARTED = time.time()
EMPTY_SINCE: float | None = None
STALE = 180      # 背景分頁的計時器會被瀏覽器放慢到約 1 分鐘一次，所以給寬一點
GRACE = 12       # 重新整理頁面時會先離開再回來，等一下再判定


@app.get("/api/uptime")
def api_uptime():
    """第二次點開工具時用來判斷：這份工具已經開了多久。"""
    return jsonify(uptime=time.time() - STARTED)


@app.post("/api/alive")
def api_alive():
    cid = (request.get_json(silent=True) or {}).get("id") or request.remote_addr
    with CLIENTS_LOCK:
        CLIENTS[cid] = time.time()
    return jsonify(ok=True)


NET = {"t": 0.0, "ok": True}


@app.get("/api/net")
def api_net():
    """右上角的燈號用：確認這台電腦連得到目前選用的 AI 服務。結果快取 20 秒，避免一直連線。"""
    import socket
    now = time.time()
    if now - NET["t"] > 20:
        host = {"api": "api.anthropic.com", "codex": "chatgpt.com", "openai": "api.openai.com",
                "gemini_cli": "cloudcode-pa.googleapis.com", "gemini": "generativelanguage.googleapis.com"
                }.get(backend(), "claude.ai")
        try:
            socket.create_connection((host, 443), timeout=4).close()
            NET["ok"] = True
        except OSError:
            NET["ok"] = False
        NET["t"] = now
    return jsonify(online=NET["ok"])


@app.post("/api/bye")
def api_bye():
    try:
        cid = json.loads(request.get_data(as_text=True) or "{}").get("id")
    except Exception:
        cid = None
    with CLIENTS_LOCK:
        CLIENTS.pop(cid, None)
    return jsonify(ok=True)


def watchdog() -> None:
    global EMPTY_SINCE
    while True:
        time.sleep(3)
        now = time.time()
        with CLIENTS_LOCK:
            for k, t in list(CLIENTS.items()):
                if now - t > STALE:
                    CLIENTS.pop(k, None)
            empty = not CLIENTS
        # 介面全部關掉就結束，正在翻譯的論文也一起中斷（下次開啟時會從頭重新處理）
        if not empty:
            EMPTY_SINCE = None
            continue
        if now - STARTED < 90:  # 剛啟動，視窗可能還沒打開
            continue
        EMPTY_SINCE = EMPTY_SINCE or now
        if now - EMPTY_SINCE > GRACE:
            print("  所有視窗都已關閉，中斷所有工作並結束程式。")
            shutdown()


def shutdown() -> None:
    """結束程式，連同正在跑的 Claude Code、Codex、Gemini CLI 一起結束，不讓它們在背景繼續用額度。"""
    try:
        sys.stdout.flush()
    except Exception:
        pass
    if os.name == "nt":
        # /T：連同這個程式開出來的所有子程式一起結束
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(os.getpid())],
                       capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    elif os.getpgid(0) == os.getpid():
        # Mac：結束整個程序群組（這個程式和它開出來的子程式）
        import signal
        os.killpg(os.getpid(), signal.SIGKILL)
    os._exit(0)


def open_window(url: str) -> None:
    """用電腦的預設瀏覽器開啟。"""
    webbrowser.open(url)


if __name__ == "__main__":
    url = f"http://127.0.0.1:{PORT}"
    if port_in_use(PORT):
        print("  工具已經在執行中，直接在瀏覽器打開。")
        open_window(url)
        sys.exit(0)
    threading.Thread(target=shrink_old_pdfs, daemon=True).start()  # 30 秒後才開始
    threading.Thread(target=worker, daemon=True).start()
    requeue_unfinished()
    print(f"\n  論文翻譯整理工具 v{VERSION} 已啟動：{url}\n  關閉瀏覽器分頁後會自動停止，正在翻譯的論文也會中斷，下次開啟時重新處理。\n")
    if "--no-browser" not in sys.argv:
        threading.Timer(1.0, lambda: open_window(url)).start()
    if "--keep-alive" not in sys.argv:
        threading.Thread(target=watchdog, daemon=True).start()
    app.run(host="127.0.0.1", port=PORT, debug=False, threaded=True)
