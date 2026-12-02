"""PDF 解析、圖表擷取、版面保留翻譯 PDF 輸出。"""
from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

CAPTION_RE = re.compile(
    r"^\s*(Figure|FIGURE|Fig\.?|FIG\.?|Table|Tab\.?|Algorithm)\s*([0-9]+|[IVX]+)\s*(?:[:.|]|$|(?=[A-Z]{2,})|(?<=\s)(?=[A-Z][a-z]))"
    r"|^\s*(TABLE)\s+([IVX]+|[0-9]+)\b")
REFERENCES_RE = re.compile(
    r"^\s*([0-9IVX]+\.?\s*\|?\s*)?(references?( list| cited)?|bibliography|works cited|literature cited|sources)"
    r"(\s*(and|&)\s*(notes?|(suggested |further |recommended )?readings?|further reading|bibliography))?\s*:?\s*$", re.I)
# 參考文獻後面接的附錄要恢復翻譯
APPENDIX_RE = re.compile(r"^\s*(([A-Z]|\d+)\.?\s*\|?\s*)?(appendix|appendices|supplementa(ry|l) (materials?|information|results))\b", re.I)
# 有些期刊把圖說標題排成字距拉開的「FIGUR E 2」「T ABLE 1」，先把字母接回來才認得出是圖說
_SPACED_CAP_RE = re.compile(r"^\s*((?:[A-Za-z]\s?){3,6}?)\s*(?=(?:\d|[IVX]+\b))")


def normalize_caption(t: str) -> str:
    m = _SPACED_CAP_RE.match(t)
    if m and " " in m.group(1).strip():
        word = m.group(1).replace(" ", "")
        if word.upper() in ("FIGURE", "TABLE", "FIG", "TAB"):
            return word + " " + t[m.end():]
    return t


def caption_match(t: str):
    return CAPTION_RE.match(normalize_caption(t))


@dataclass
class Block:
    id: str
    page: int
    bbox: tuple
    text: str
    size: float
    bold: bool
    kind: str = "body"  # body / heading / caption / cell（表格內的一格）/ skip / ref
    translate: bool = True
    zh: str = ""
    color: int = 0  # 原文的文字顏色（sRGB 整數），譯文沿用
    table: str = ""  # 表格的一格：屬於哪個表格（「頁-第幾個表格」），網頁上依 row、col 排回表格
    row: int = -1
    col: int = -1


@dataclass
class Paper:
    path: Path
    title: str = ""
    blocks: list[Block] = field(default_factory=list)
    page_count: int = 0


# ---------------------------------------------------------------- text blocks

# 看不見的字元（BOM、零寬空白、軟連字號）會讓複製出來的文字多出怪字或空格
_INVISIBLE_RE = re.compile("[﻿​‌‍⁠­]")


def clean_text(t: str) -> str:
    t = _INVISIBLE_RE.sub("", t).replace(" ", " ")
    return re.sub(r"[ \t]{2,}", " ", t)


def _is_bold(s) -> bool:
    return bool(s["flags"] & 16) or "Bold" in s["font"]


def _line_text(line) -> str:
    return clean_text("".join(s["text"] for s in line["spans"])).strip()


def _line_bold(line) -> bool:
    """整行都是粗體（短標題）；內文裡夾幾個粗體字不算。"""
    spans = [s for s in line["spans"] if s["text"].strip()]
    return bool(spans) and all(_is_bold(s) for s in spans)


def _raw_block(lines: list) -> dict | None:
    """把 PyMuPDF 的幾行文字整理成一個區塊：文字、字級、粗體比例、顏色、最後一行的位置。"""
    texts, sizes, bold_chars, chars = [], [], 0, 0
    colors: dict[int, int] = {}
    for line in lines:
        for s in line["spans"]:
            n = len(s["text"].strip())
            sizes.extend([s["size"]] * max(n, 1))
            chars += n
            colors[s.get("color", 0)] = colors.get(s.get("color", 0), 0) + n
            if _is_bold(s):
                bold_chars += n
        t = _line_text(line)
        if t:
            texts.append(t)
    if not texts:
        return None
    text = ""
    for t in texts:
        text = _join(text, t)
    last = [ln for ln in lines if _line_text(ln)][-1]
    bbox = pymupdf.Rect()
    for ln in lines:
        bbox |= pymupdf.Rect(ln["bbox"])
    return {"bbox": tuple(bbox), "text": text.strip(), "size": statistics.median(sizes) if sizes else 10,
            "bold": chars > 0 and bold_chars / chars > 0.6, "bold_chars": bold_chars, "chars": chars,
            "color": max(colors, key=colors.get) if colors else 0,
            "lines": len(lines), "last_x0": last["bbox"][0], "last_x1": last["bbox"][2]}


def _split_block(b) -> list[dict]:
    """PyMuPDF 偶爾把不同性質的文字放進同一個區塊，在這些地方切開：
    - 表格最後一格和下面的「TABLE 1 …」標題：在圖說開頭處切開
    - 粗體小標題和下面的內文（例如 Science Advances 的「RESULTS」「Baseline versus…」）"""
    groups, cur = [], []
    for ln in b["lines"]:
        if not _line_text(ln):
            continue
        if cur:
            prev_bold, bold = _line_bold(cur[-1]), _line_bold(ln)
            size_jump = abs(ln["spans"][0]["size"] - cur[-1]["spans"][0]["size"]) > 0.4
            color_jump = ln["spans"][0].get("color") != cur[-1]["spans"][-1].get("color")
            below = ln["bbox"][1] >= cur[-1]["bbox"][3] - 1  # 同一行的片段（例如「3.2」和標題）不切開
            if caption_match(_line_text(ln)) or (below and (
                    (prev_bold != bold and (prev_bold or size_jump))
                    or (prev_bold and bold and (size_jump or color_jump)))):
                groups.append(cur)
                cur = []
        cur.append(ln)
    if cur:
        groups.append(cur)
    return [r for r in (_raw_block(g) for g in groups) if r]


def _join(a: str, b: str) -> str:
    if a.endswith("-") and b[:1].islower():
        return a[:-1] + b
    return f"{a} {b}" if a else b


def _merge_lines(raw: list[dict]) -> list[dict]:
    """有些 PDF（例如 Wiley 期刊）把每一行存成獨立的區塊，要先接回完整段落，
    否則會一行一行翻譯：句子被切斷、譯文品質差，版面也會亂掉。"""
    out: list[dict] = []
    for b in raw:
        prev = out[-1] if out else None
        if prev is not None:
            px0, py0, px1, py1 = prev["bbox"]
            x0, y0, x1, y1 = b["bbox"]
            size = max(prev["size"], b["size"])
            gap = y0 - py1
            same_col = abs(x0 - prev["last_x0"]) < 3.5 or (prev["lines"] > 1 and abs(x0 - px0) < 3.5)
            if prev["lines"] == 1 and 0 < px0 - x0 < 20:
                same_col = True  # 段落首行縮排、或項目符號的第一行比後面的行更靠右
            if prev["text"].lstrip().startswith(("•", "●", "▪")) and abs(x0 - px0) < 20:
                same_col = True  # 項目符號的第二行通常會縮排對齊文字
            prev_full = prev["last_x1"] >= max(px1, x1) - size * 2.5  # 上一行寫到行尾，句子還沒結束
            # 內文裡夾著粗體字（例如 RQ1、專有名詞）時，那一行會被判成「粗體」。
            # 只要上下兩塊都是寫滿整行的內文，就不因為粗細不同而切開段落；
            # 真正的粗體小標題通常很短、寫不到行尾，仍然會分開。
            col_w = max(px1, x1) - min(px0, x0)
            wide = (b["lines"] > 1 or b["last_x1"] - x0 > col_w * 0.75) and (prev["lines"] > 1 or px1 - px0 > col_w * 0.75)
            # 小寫開頭的一定是上一句的延續，不會是標題
            bold_ok = prev["bold"] == b["bold"] or wide or b["text"][:1].islower()
            # 單獨一行的粗體字接著一般內文：那一行是小標題（例如「Lesson 2: …」），不能接進段落
            if prev["lines"] == 1 and prev["bold"] and not b["bold"]:
                bold_ok = False
            # 顏色不同（彩色的標題、一般黑色內文）也不接在一起
            if prev.get("color", 0) != b.get("color", 0):
                bold_ok = False
            if (same_col and prev_full and -2 <= gap < size * 0.9
                    and abs(prev["size"] - b["size"]) < 0.6 and bold_ok
                    and not b["text"].lstrip().startswith(("•", "●", "▪", "–", "- "))
                    and not caption_match(b["text"]) and not REFERENCES_RE.match(b["text"])
                    and not REFERENCES_RE.match(prev["text"])):
                prev["text"] = _join(prev["text"], b["text"])
                prev["bbox"] = (min(px0, x0), py0, max(px1, x1), max(py1, y1))
                prev["lines"] += b["lines"]
                prev["last_x0"], prev["last_x1"] = b["last_x0"], b["last_x1"]
                prev["bold_chars"] += b["bold_chars"]
                prev["chars"] += b["chars"]
                prev["bold"] = prev["chars"] > 0 and prev["bold_chars"] / prev["chars"] > 0.6
                continue
        out.append(dict(b))
    return out


def _is_prose(text: str, words: list[str]) -> bool:
    """像一般文章的段落（不是圖表裡的數字、標籤、程式碼）。"""
    if len(words) < 25 or _alpha_ratio(text) < 0.78:
        return False
    if sum(c in "{}[]=<>\"_|" for c in text) > len(text) * 0.02:  # JSON、程式碼
        return False
    return sum(len(w) for w in words) / len(words) >= 3.5


def _alpha_ratio(t: str) -> float:
    s = t.replace(" ", "")
    return sum(c.isalpha() for c in s) / len(s) if s else 0


def _rect_inside(inner, outer, tol=0.6) -> bool:
    r = pymupdf.Rect(inner) & pymupdf.Rect(outer)
    a = pymupdf.Rect(inner).get_area()
    return a > 0 and not r.is_empty and r.get_area() / a >= tol


# ---------------------------------------------------------------- tables
# 表格要一格一格處理：如果把相鄰的格子接成同一段，譯文會蓋到旁邊的格子和表格線上。

def _find_tables(page, lines: list) -> list[tuple[pymupdf.Rect, list[float]]]:
    """找出這一頁的表格：回傳 [(表格範圍, 每一欄的左邊界)]。
    只收附近有「Table N」標題的，避免把圖表的格線或外框誤認成表格。"""
    caps = []
    for ln in lines:
        m = caption_match(_line_text(ln))
        if m and (m.group(1) or m.group(3) or "").lower().startswith("tab"):
            caps.append(pymupdf.Rect(ln["bbox"]))
    if not caps:
        return []
    try:
        found = page.find_tables().tables
    except Exception:
        return []
    out = []
    for t in found:
        r = pymupdf.Rect(t.bbox)
        if t.row_count < 2 or t.col_count < 2 or r.get_area() > page.rect.get_area() * 0.85:
            continue
        if not any(c.y1 > r.y0 - 160 and c.y0 < r.y1 + 160 for c in caps):
            continue
        xs: list[float] = []
        for c in sorted(x[0] for x in t.cells if x):
            if not xs or c - xs[-1] > 3:
                xs.append(c)
        out.append((r, xs))
    return out


# 項目符號；最後兩個是 Symbol／Wingdings 字型裡的圓點
BULLETS = {"•", "●", "▪", "■", "◦", "·", "∙", ".", "-", "–", "—", "*", "\uf0b7", "\uf0a7"}


def _column_starts(r: pymupdf.Rect, spans: list[dict], xs: list[float]) -> list[float]:
    """依文字之間的「空白直條」找出每一欄的起點。
    表格偵測給的欄位有時不準（例如把第一欄第二行的縮排當成新的一欄、或把兩欄當成一欄），
    直接看哪些 x 位置幾乎沒有文字經過比較可靠。跨欄的標題只有一兩行，容許少量文字經過。"""
    boxes = [pymupdf.Rect(s["bbox"]) for s in spans]
    if len(boxes) < 4:
        return xs or [r.x0]
    x0, x1 = int(min(b.x0 for b in boxes)), int(max(b.x1 for b in boxes)) + 1
    cov = [0] * (x1 - x0 + 1)
    for b in boxes:
        for x in range(int(b.x0) - x0 + 1, int(b.x1) - x0):
            cov[x] += 1
    allow = max(1, int(len(boxes) * 0.03))
    size = statistics.median(s["size"] for s in spans)
    starts, run = [float(x0)], 0
    for i, c in enumerate(cov):
        if c <= allow:
            run += 1
        else:
            if run >= size * 0.6 and i - run > 0:  # 夠寬的空白直條，而且左右兩邊都有文字
                starts.append(float(x0 + i))
            run = 0
    return starts if len(starts) > 1 else (xs or [r.x0])


def _table_blocks(tables, lines: list, rules: list[pymupdf.Rect]) -> list[dict]:
    """把表格裡的文字依欄位切開，同一格裡換行的文字再接回一段。"""
    out = []
    for ti, (r, xs) in enumerate(tables):
        cols: dict[int, list[dict]] = {}
        tspans = [s for ln in lines if pymupdf.Rect(ln["bbox"]).intersects(r) for s in ln["spans"] if s["text"].strip()]
        xs = _column_starts(r, tspans, xs)
        # 條列項目前面的「•」：同一格裡的每個項目要各自成段，不能接在一起
        marks = [pymupdf.Rect(s["bbox"]) for ln in lines if pymupdf.Rect(ln["bbox"]).intersects(r)
                 for s in ln["spans"] if s["text"].strip() and s["text"].strip() in BULLETS
                 and s["bbox"][2] - s["bbox"][0] < s["size"]]
        for ln in lines:
            if not pymupdf.Rect(ln["bbox"]).intersects(r):
                continue
            for s in ln["spans"]:
                if not s["text"].strip():
                    continue
                sb = pymupdf.Rect(s["bbox"])
                ci = max([i for i, x in enumerate(xs) if x <= (sb.x0 + sb.x1) / 2 + 1] or [0])
                col = cols.setdefault(ci, [])
                # 同一行、同一欄的文字片段接在一起（上下有一半以上重疊就算同一行，小數點常常位置略高）
                prev = pymupdf.Rect(col[-1]["bbox"]) if col else None
                if prev is not None and min(prev.y1, sb.y1) - max(prev.y0, sb.y0) > min(prev.height, sb.height) * 0.5:
                    # 有些 PDF 每個字是一個片段、字之間沒有空白字元，要依間距補回空格
                    if sb.x0 - prev.x1 > s["size"] * 0.15 and not col[-1]["spans"][-1]["text"].endswith(" "):
                        s = {**s, "text": " " + s["text"]}
                    col[-1]["spans"].append(s)
                    col[-1]["bbox"] = tuple(prev | sb)
                else:
                    col.append({"bbox": tuple(sb), "spans": [s]})
        col_groups: dict[int, list[list[dict]]] = {}
        for ci, plines in sorted(cols.items()):
            plines.sort(key=lambda p: (p["bbox"][1], p["bbox"][0]))
            widest = max(p["bbox"][2] - p["bbox"][0] for p in plines)

            def marked(p) -> bool:
                """這一行前面緊貼著一個項目符號（只看左邊很近的，別欄同一高度的符號不算）。"""
                size, py = p["spans"][0]["size"], (p["bbox"][1] + p["bbox"][3]) / 2
                return any(abs((m.y0 + m.y1) / 2 - py) < size * 0.6
                           and p["bbox"][0] - size * 2.5 <= m.x1 <= p["bbox"][0] + 1 for m in marks)

            # 這一欄是條列式的：以項目符號分段，同一個項目換行的文字全部接回去
            listed = sum(marked(p) for p in plines) >= 2
            # 先看上下間距：同一格裡換行的行距很小，不同格之間通常空得比較多。
            # 間距有明顯大小兩種時，小的就是同一格（窄欄裡被換行的文字也會接回去）；
            # 間距都一樣時（例如一行一個變項名稱的欄位）才改用「上一行有沒有寫滿」判斷。
            gaps = [b["bbox"][1] - a["bbox"][3] for a, b in zip(plines, plines[1:])]
            fsize = statistics.median(p["spans"][0]["size"] for p in plines)
            spaced = bool(gaps) and max(gaps) - min(gaps) > fsize * 0.5
            line_gap = min(gaps) if gaps else 0
            groups: list[list[dict]] = []
            for p in plines:
                if groups:
                    q = groups[-1][-1]
                    size = p["spans"][0]["size"]
                    gap = p["bbox"][1] - q["bbox"][3]
                    # 上一行寫滿，代表這格的文字換行了；但很短的標籤（例如一欄變項名稱）是各自獨立的格子
                    qt = _line_text(q)
                    if spaced:
                        full = gap <= line_gap + fsize * 0.35
                    else:
                        full = listed or (q["bbox"][2] - q["bbox"][0] >= widest * 0.6
                                          and (len(qt.split()) >= 5 or _line_text(p)[:1].islower()
                                               or qt.endswith(("-", ",", "(", "/"))))
                    ruled = any(q["bbox"][3] - 1 <= ru.y0 <= p["bbox"][1] + 1
                                and ru.x0 < p["bbox"][2] and ru.x1 > p["bbox"][0] for ru in rules)
                    bullet = _line_text(p).startswith(("•", "●", "▪", "-", "–")) or marked(p)
                    if -2 <= gap < size * 0.8 and full and not ruled and not bullet:
                        groups[-1].append(p)
                        continue
                groups.append([p])
            col_groups[ci] = groups
        # 列的起點：最左邊一欄（通常是每一列的標題）每一格開始的高度。
        # 其他欄遇到這些高度也要切開，否則上下兩列貼得很近時會被接成同一格。
        if col_groups:
            first = col_groups[min(col_groups)]
            anchors = [g[0]["bbox"][1] for g in first[1:]]
            for ci, groups in col_groups.items():
                if ci == min(col_groups):
                    continue
                split: list[list[dict]] = []
                for g in groups:
                    cur = [g[0]]
                    for p in g[1:]:
                        tol = p["spans"][0]["size"] * 0.5
                        if any(abs(p["bbox"][1] - y) < tol for y in anchors):
                            split.append(cur)
                            cur = []
                        cur.append(p)
                    split.append(cur)
                col_groups[ci] = split
            # 反過來：最左欄一格裡的某一行，如果右邊有兩欄以上剛好從這一行開始新的一格，
            # 代表那是新的一列（例如分類標題下面的第一個項目），最左欄也要從這裡切開
            others = [ci for ci in col_groups if ci != min(col_groups)]
            if len(others) >= 2:
                starts = [[g[0]["bbox"][1] for g in col_groups[ci]] for ci in others]
                split = []
                for g in first:
                    cur = [g[0]]
                    for p in g[1:]:
                        tol = p["spans"][0]["size"] * 0.5
                        # 句子還沒寫完（下一行小寫開頭、上一行以逗號等結尾）是同一段換行，不切
                        cont = _line_text(p)[:1].islower() or _line_text(cur[-1]).endswith((",", ":", "-", "(", "/", "and", "or", "of"))
                        if not cont and sum(any(abs(y - p["bbox"][1]) < tol for y in st) for st in starts) >= 2:
                            split.append(cur)
                            cur = []
                        cur.append(p)
                    split.append(cur)
                col_groups[min(col_groups)] = split
        for ci, groups in sorted(col_groups.items()):
            for g in groups:
                rb = _raw_block(g)
                if rb:
                    out.append({**rb, "cell": True, "table": ti, "col": ci})
    _assign_rows(out)
    return out


def _assign_rows(cells: list[dict]) -> None:
    """每個表格的格子依開始的高度分列：起點差不到半個字高的算同一列。"""
    for ti in {c["table"] for c in cells}:
        mine = sorted((c for c in cells if c["table"] == ti), key=lambda c: c["bbox"][1])
        row, start = -1, None
        for c in mine:
            if start is None or c["bbox"][1] - start > c["size"] * 0.6:
                row, start = row + 1, c["bbox"][1]
            c["row"] = row


def _place_cells(merged: list[dict], cells: list[dict], tables) -> list[dict]:
    """表格的格子插在表格上方那段文字後面，網頁上的對照閱讀才會照著版面順序。
    格子本身依「先列後欄」排列。"""
    out = list(merged)
    for ti, (r, _) in reversed(list(enumerate(tables))):
        mine = sorted((c for c in cells if c["table"] == ti), key=lambda c: (round(c["bbox"][1] / 3), c["bbox"][0]))
        if not mine:
            continue
        pos = 0
        for i, b in enumerate(out):
            if b.get("cell"):
                continue
            x0, y0, x1, y1 = b["bbox"]
            if y1 <= r.y0 + 2 and x1 > r.x0 and x0 < r.x1:
                pos = i + 1
        out[pos:pos] = mine
    return out


def _rules(page) -> list[pymupdf.Rect]:
    """表格裡的橫線。"""
    try:
        return [pymupdf.Rect(d["rect"]) for d in page.get_drawings() if d["rect"].height < 2.5 and d["rect"].width > 10]
    except Exception:
        return []


def extract(pdf_path: Path) -> Paper:
    doc = pymupdf.open(pdf_path)
    paper = Paper(path=pdf_path, page_count=doc.page_count)
    in_refs = False
    for pno, page in enumerate(doc):
        graphics = _graphic_regions(page)
        d = page.get_text("dict", sort=False)
        lines = [ln for b in d["blocks"] if b["type"] == 0 for ln in b["lines"]]
        tables = _find_tables(page, lines)
        in_table = lambda ln: any(pymupdf.Rect(ln["bbox"]).intersects(t) and not caption_match(_line_text(ln))
                                  for t, _ in tables)
        raw = []
        for b in d["blocks"]:
            if b["type"] == 0:
                rest = [ln for ln in b["lines"] if not in_table(ln)]
                if rest:
                    raw.extend(_split_block({**b, "lines": rest}))
        cells = _table_blocks(tables, [ln for ln in lines if in_table(ln)], _rules(page)) if tables else []
        merged = _merge_lines(raw)
        for i, b in enumerate(_place_cells(merged, cells, tables)):
            text, size, bold = b["text"], b["size"], b["bold"]
            if caption_match(text):
                text = normalize_caption(text)
            blk = Block(id=f"p{pno}b{i}", page=pno, bbox=b["bbox"], text=text, size=size, bold=bold,
                        color=b.get("color", 0))
            words = re.findall(r"[A-Za-z]{2,}", text)
            if b.get("cell"):
                # 表格的一格：有文字的格子要翻；數字、符號、統計量照原樣
                blk.kind = "cell"
                blk.table, blk.row, blk.col = f"{pno}-{b['table']}", b.get("row", -1), b.get("col", -1)
                blk.translate = (not in_refs and _alpha_ratio(text) >= 0.6
                                 and any(len(w) >= 3 for w in words))
                paper.blocks.append(blk)
                continue
            if REFERENCES_RE.match(text):
                in_refs = True
                blk.kind = "heading"
            elif in_refs and APPENDIX_RE.match(text) and len(text) < 80:
                in_refs = False
                blk.kind = "heading"
            elif caption_match(text):
                blk.kind = "caption"
            elif in_refs:
                blk.kind = "ref"
                blk.translate = False
            elif not _is_prose(text, words) and any(_rect_inside(blk.bbox, g) for g in graphics):
                # 圖內標籤、表格內容不翻；但有底色框的摘要、重點框是一整段文章，要翻
                blk.kind = "skip"
                blk.translate = False
            elif len(words) < 1 or _alpha_ratio(text) < 0.5 or len(text) < 4:
                blk.kind = "skip"
                blk.translate = False
            elif len(words) <= 12 and (bold or len(text) < 90 and not text.rstrip().endswith(".")):
                blk.kind = "heading"
            paper.blocks.append(blk)
    body_sizes = [b.size for b in paper.blocks if b.kind == "body"]
    if paper.blocks:
        first = [b for b in paper.blocks if b.page == 0 and b.translate]
        if first:
            paper.title = max(first, key=lambda b: b.size).text[:200]
    # 很小字的頁首頁尾（如 arXiv 浮水印）不翻
    if body_sizes:
        med = statistics.median(body_sizes)
        for b in paper.blocks:
            if b.kind == "heading" and b.size < med * 0.75:
                b.kind, b.translate = "skip", False
    doc.close()
    return paper


# ---------------------------------------------------------------- 圖形區域
# 讀版面時用來找出圖片、圖表的範圍：圖裡的標籤文字不當成段落翻譯

def _union(a, b) -> pymupdf.Rect:
    return pymupdf.Rect(min(a.x0, b.x0), min(a.y0, b.y0), max(a.x1, b.x1), max(a.y1, b.y1))


def _merge(rects: list[pymupdf.Rect], gap=8) -> list[pymupdf.Rect]:
    rects = [pymupdf.Rect(r) for r in rects]
    changed = True
    while changed:
        changed = False
        out: list[pymupdf.Rect] = []
        for r in rects:
            for i, o in enumerate(out):
                if o.x0 - gap <= r.x1 and r.x0 <= o.x1 + gap and o.y0 - gap <= r.y1 and r.y0 <= o.y1 + gap:
                    out[i] = _union(o, r)
                    changed = True
                    break
            else:
                out.append(r)
        rects = out
    return rects


def extract_images(pdf_path: Path, out_dir: Path, dpi: int = 170) -> list[dict]:
    """把論文裡的圖片、圖表存成 PNG（表格不算：表格在網頁上用文字排成表格）。
    回傳每張圖的檔名、頁碼、位置、圖說。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open(pdf_path)
    found = []
    for pno, page in enumerate(doc):
        pr = page.rect
        d = page.get_text("dict", sort=False)
        lines = [ln for b in d["blocks"] if b["type"] == 0 for ln in b["lines"]]
        tables = [t for t, _ in _find_tables(page, lines)]
        imgs = [pymupdf.Rect(i["bbox"]) & pr for i in page.get_image_info()]
        imgs = [i for i in imgs if i.width > 40 and i.height > 40]
        try:
            drawings = [pymupdf.Rect(dr["rect"]) for dr in page.get_drawings()]
        except Exception:
            drawings = []
        texts = [(pymupdf.Rect(b[:4]), b[4].strip()) for b in page.get_text("blocks") if b[6] == 0]
        k = 0
        cands: list[list] = []
        queue = sorted(_graphic_regions(page), key=lambda r: (r.y0, r.x0))
        while queue:
            r = queue.pop(0)
            if r.width < 80 or r.height < 60 or r.get_area() > pr.get_area() * 0.8:
                continue
            if any((r & t).get_area() > min(r.get_area(), t.get_area()) * 0.3 for t in tables):
                continue  # 表格
            # 兩張圖上下排在一起、中間夾著圖說：從圖說切成兩張
            mid = next((tr for tr, t in texts if caption_match(t) and tr.intersects(r)
                        and tr.y0 > r.y0 + 60 and tr.y1 < r.y1 - 60), None)
            if mid:
                queue[:0] = [pymupdf.Rect(r.x0, r.y0, r.x1, mid.y1 + 1), pymupdf.Rect(r.x0, mid.y1 + 2, r.x1, r.y1)]
                continue
            # 圖說、內文被一起框進來時切掉：從上下左右四個方向中，選切掉後留下最多的那個
            for tr, t in sorted(texts, key=lambda x: x[0].y0):
                if not (tr & r).get_area() > 0 or not (caption_match(t) or len(t) > 120):
                    continue
                cuts = [pymupdf.Rect(r.x0, r.y0, r.x1, tr.y0 - 2), pymupdf.Rect(r.x0, tr.y1 + 2, r.x1, r.y1),
                        pymupdf.Rect(r.x0, r.y0, tr.x0 - 2, r.y1), pymupdf.Rect(tr.x1 + 2, r.y0, r.x1, r.y1)]
                r = max(cuts, key=lambda c: c.get_area() if c.width > 0 and c.height > 0 else 0)
            if r.width < 80 or r.height < 60:
                continue
            has_img = any((r & i).get_area() > i.get_area() * 0.5 for i in imgs)
            if not has_img:
                inside = [dr for dr in drawings if dr.intersects(r)]
                # 只有橫線、直線（三線表、文字框的框線），沒有真正的圖形：不是圖
                if all(dr.height < 2.5 or dr.width < 2.5 for dr in inside):
                    continue
                words = sum(len(t) for tr, t in texts if _rect_inside(tuple(tr), tuple(r)))
                if words > 700:  # 有底色的文字框（摘要、重點框）
                    continue
            # 圖說：先找圖的正下方，沒有才找正上方
            cap = ""
            for below in (True, False):
                for tr, t in texts:
                    near = r.y1 - 6 <= tr.y0 <= r.y1 + 60 if below else r.y0 - 60 <= tr.y1 <= r.y0 + 6
                    if near and caption_match(t) and tr.x1 > r.x0 and tr.x0 < r.x1:
                        cap = " ".join(clean_text(normalize_caption(t)).split())[:300]
                        break
                if cap:
                    break
            if cap and re.match(r"\s*tab", cap, re.I):
                continue  # 圖說寫的是 Table：這是表格
            # 同一張圖分成好幾塊（例如左右兩個子圖）：圖說相同的合成一張
            same = next((c for c in cands if cap and c[1] == cap), None)
            if same:
                same[0] = _union(same[0], r)
            else:
                cands.append([r, cap])
        for r, cap in cands:
            k += 1
            name = f"p{pno + 1:02d}_{k}.png"
            clip = pymupdf.Rect(r.x0 - 3, r.y0 - 3, r.x1 + 3, r.y1 + 3) & pr
            page.get_pixmap(clip=clip, dpi=dpi).save(out_dir / name)
            found.append({"file": name, "page": pno, "bbox": [round(x, 1) for x in r], "caption": cap})
    doc.close()
    return found


def _graphic_regions(page) -> list[pymupdf.Rect]:
    pr = page.rect
    rects = []
    for info in page.get_image_info():
        r = pymupdf.Rect(info["bbox"]) & pr
        if r.width > 30 and r.height > 30:
            rects.append(r)
    try:
        for r in page.cluster_drawings():
            r = pymupdf.Rect(r) & pr
            if r.width > 40 and r.height > 25 and r.get_area() < pr.get_area() * 0.9:
                rects.append(r)
    except Exception:
        pass
    # 三線表：只有幾條水平線的表格，把位置對齊、距離不遠的橫線合成一個區域
    rules = sorted((pymupdf.Rect(d["rect"]) for d in page.get_drawings()
                    if d["rect"].height < 2.5 and d["rect"].width > 80), key=lambda r: r.y0)
    groups: list[list[pymupdf.Rect]] = []
    for r in rules:
        for g in groups:
            last = g[-1]
            if abs(last.x0 - r.x0) < 6 and abs(last.x1 - r.x1) < 6 and 0 <= r.y0 - last.y1 < 90:
                g.append(r)
                break
        else:
            groups.append([r])
    for g in groups:
        if len(g) >= 2:  # 橫線高度為 0，不能用 Rect 聯集（空矩形會被忽略），手動算範圍
            rects.append(pymupdf.Rect(min(r.x0 for r in g), g[0].y0 - 1,
                                      max(r.x1 for r in g), g[-1].y1 + 1))
    regions = _merge(rects)
    # 把貼在圖形旁的短文字（座標軸、圖例、表格內容）也算進區域
    blocks = [b for b in page.get_text("blocks") if b[6] == 0]
    for _ in range(2):
        for i, reg in enumerate(regions):
            for b in blocks:
                br = pymupdf.Rect(b[:4])
                if len(b[4].strip()) > 80 or br.width > reg.width * 1.1:
                    continue
                if pymupdf.Rect(reg.x0 - 14, reg.y0 - 14, reg.x1 + 14, reg.y1 + 14).intersects(br) \
                        and not caption_match(b[4].strip()):
                    reg = _union(reg, br)
                    regions[i] = reg
    return _merge(regions)


def _esc(t: str) -> str:
    return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def body_size(blocks) -> float:
    """內文的代表字級（中位數），用來決定標題、圖表文字的大小層級。"""
    sizes = [b.size for b in blocks if b.kind == "body" and b.translate]
    return statistics.median(sizes) if sizes else 0


def build_translated_pdf(paper: Paper, out_path: Path) -> None:
    """把譯文放回原本段落的位置，其餘（圖、公式、表格線）保持不動。"""
    doc = pymupdf.open(paper.path)
    med = body_size(paper.blocks)
    by_page: dict[int, list[Block]] = {}
    for b in paper.blocks:
        # 譯文和原文一樣（作者姓名、單位等）就保留原本的字型，不重排
        if b.zh and b.translate and b.zh.strip() != b.text.strip():
            by_page.setdefault(b.page, []).append(b)
    others: dict[int, list[pymupdf.Rect]] = {}
    for b in paper.blocks:
        others.setdefault(b.page, []).append(pymupdf.Rect(b.bbox))
    for pno, blocks in by_page.items():
        page = doc[pno]
        for b in blocks:
            # 不塗白底：有底色的框、表格的灰底列才不會被挖出白色方塊
            page.add_redact_annot(pymupdf.Rect(b.bbox), fill=None)
        page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE,
                              graphics=pymupdf.PDF_REDACT_LINE_ART_NONE)
        rules = _rules(page)
        for b in blocks:
            _place_zh(page, b, b.zh, others.get(pno, []), med, rules)
    doc.subset_fonts()  # 只保留用到的中文字，不然每段都嵌入整套字型，檔案會大到幾十 MB
    doc.save(out_path, garbage=4, deflate=True)
    doc.close()


def _font_size(b: Block, med: float) -> float:
    """字級層級：標題 > 內文 > 圖表說明、表格文字。"""
    if not med:
        return b.size
    if b.kind == "heading":
        # 比內文小的「標題」通常是頁首、頁尾，保持原字級；真正的標題至少比內文大一級
        return b.size if b.size < med * 0.95 else max(b.size, med * 1.12)
    if b.kind in ("caption", "cell"):
        return min(b.size, med * 0.9)
    return b.size


def _zh_rect(page, b: Block, zh: str, others: list, size: float | None = None) -> tuple[pymupdf.Rect, bool, bool]:
    """譯文要放的範圍：原段落位置，往下留一點行距、短標題可以往右延伸，但不能蓋到相鄰的其他段落。"""
    size = size or b.size
    box = pymupdf.Rect(b.bbox)
    short = b.kind in ("heading", "cell") or len(zh) < 40
    if b.kind == "cell":
        # 表格的格子：寬度不超出原本的文字範圍（才不會越過直線蓋到隔壁欄），只往下多留一點行高
        r = box + (-0.5, -0.5, 0.5, size * 0.3)
        if r.height < size * 1.4:
            r.y1 = r.y0 + size * 1.4
        for o in others:
            if o != box and o.intersects(r) and not o.intersects(box) and o.y0 >= box.y1 - 1:
                r.y1 = max(box.y1 + 0.5, min(r.y1, o.y0 - 0.5))
        return r, True, False
    r = box + (0, 0, 0, size * (0.15 if short else 0.5))  # 字下方通常有行距空白
    if short and r.height < size * 1.4:  # 一行的高度要放得下中文字，不然會被縮成很小的字
        r.y1 = r.y0 + size * 1.4
    centered = abs((r.x0 + r.x1) / 2 - page.rect.width / 2) < 6 and short
    if short and not centered:  # 標題變短時可以往右延伸，避免被擠成小字
        r.x1 = max(r.x1, min(page.rect.x1 - 36, r.x0 + 240, r.x0 + len(zh) * size * 1.1))
    for o in others:
        if o == box or not o.intersects(r):
            continue
        if o.intersects(box):
            # 下一段和這段的範圍有一點重疊：不再往下延伸，免得蓋到下一段的第一行
            if o.y0 > box.y0 + box.height * 0.5 and o.x0 < box.x1 and o.x1 > box.x0:
                r.y1 = min(r.y1, box.y1)
            continue
        if o.y0 >= box.y1 - 1:
            r.y1 = max(box.y1, min(r.y1, o.y0 - 0.5))
        elif o.x0 >= box.x1 - 1:
            r.x1 = max(box.x1, min(r.x1, o.x0 - 2))
    return r, short, centered


def _stop_at_rules(r: pymupdf.Rect, box: pymupdf.Rect, size: float, rules: list) -> pymupdf.Rect:
    """往下延伸時碰到表格線、分隔線就停，字才不會被線劃過去。"""
    for ru in rules or []:
        if ru.x0 < r.x1 and ru.x1 > r.x0 and box.y0 + box.height * 0.5 < ru.y0 < r.y1:
            r.y1 = max(box.y0 + size * 1.05, ru.y0 - 0.5)
    return r


def _place_zh(page, b: Block, zh: str, others: list, med: float = 0, rules: list | None = None) -> None:
    size = _font_size(b, med)
    r, short, centered = _zh_rect(page, b, zh, others, size)
    r = _stop_at_rules(r, pymupdf.Rect(b.bbox), size, rules)
    weight = "bold" if b.kind == "heading" or b.bold else "normal"
    # 不用左右對齊（justify）：中英夾雜時會把英文字前後的空白拉得很大，複製出來也會多出空格
    css = (f"* {{font-family: sans-serif; font-size: {size:.1f}px; color: #{b.color & 0xFFFFFF:06x};"
           f" line-height: {1.15 if short else 1.35}; font-weight: {weight};"
           f" text-align: {'center' if centered else 'left'}; margin: 0;}}"
           # 段落預設上下各留一行空白，「*」選擇器蓋不掉，要直接指定 p，否則字會被縮得很小
           " p {margin: 0; padding: 0;}")
    html = f"<p>{_esc(zh)}</p>"
    # 先試原字級；放不下時標題最多縮到 85%，再不行才不限制縮小
    for low in ((1, 0.85, 0) if b.kind == "heading" else (1, 0)):
        spare, _ = page.insert_htmlbox(r, html, css=css, scale_low=low)
        if spare >= 0:
            return


def patch_translated_pdf(translated: Path, out_path: Path, changes: list[tuple[Block, str]],
                         page_blocks: dict[int, list[Block]]) -> None:
    """舊版結果沒有存版面位置時用：直接在現有的中文 PDF 上，把指定段落的舊譯文蓋掉換成新譯文。
    changes: [(段落, 舊譯文)]，段落的 zh 是新譯文。"""
    doc = pymupdf.open(translated)
    med = body_size([x for v in page_blocks.values() for x in v])
    by_page: dict[int, list[tuple[Block, str]]] = {}
    for b, old in changes:
        by_page.setdefault(b.page, []).append((b, old))
    for pno, items in by_page.items():
        page = doc[pno]
        others = [pymupdf.Rect(x.bbox) for x in page_blocks.get(pno, [])]
        for b, old in items:
            # 舊譯文當初放的範圍（可能比原段落大一點）整個清掉
            r, _, _ = _zh_rect(page, b, old or b.zh, others)
            page.add_redact_annot(r | pymupdf.Rect(b.bbox), fill=None)
        page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE,
                              graphics=pymupdf.PDF_REDACT_LINE_ART_NONE)
        rules = _rules(page)
        for b, _ in items:
            _place_zh(page, b, b.zh, others, med, rules)
    doc.subset_fonts()
    doc.save(out_path, garbage=4, deflate=True)
    doc.close()


def build_side_by_side_pdf(original: Path, translated: Path, out_path: Path) -> None:
    """左邊原文頁、右邊中文頁。"""
    src, tr = pymupdf.open(original), pymupdf.open(translated)
    out = pymupdf.open()
    for i in range(src.page_count):
        w, h = src[i].rect.width, src[i].rect.height
        p = out.new_page(width=w * 2, height=h)
        p.show_pdf_page(pymupdf.Rect(0, 0, w, h), src, i)
        p.show_pdf_page(pymupdf.Rect(w, 0, w * 2, h), tr, i)
        p.draw_line((w, 0), (w, h), color=(0.7, 0.7, 0.7), width=0.5)
    out.save(out_path, garbage=4, deflate=True)
    for d in (src, tr, out):
        d.close()


def page_thumbnails(pdf: Path, out_dir: Path, dpi=110) -> list[str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open(pdf)
    names = []
    for i, page in enumerate(doc):
        n = f"page{i + 1:03d}.png"
        page.get_pixmap(dpi=dpi).save(out_dir / n)
        names.append(n)
    doc.close()
    return names
