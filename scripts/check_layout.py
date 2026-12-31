#!/usr/bin/env python3
"""PDF 版面量化核查脚本（跨平台，依赖 pymupdf）。

用法：
    python check_layout.py <论文.pdf> [--school nuaa] [--degree auto] [--json out.json] [--md out.md]

学位层次：--degree auto（默认）从封面学号/论文编号自动识别（B=博士，S=硕士），亦可显式指定 phd / master。

输出按可信度分三级：
    error  —— 高确定，违反明文校规/格式规范，可直接写入"（一）根据南航学位论文撰写要求存在的问题"
    low    —— 低优先级呈现瑕疵与通用惯例建议，写入"（二）其他常见要求与学术改进建议"下的"常见格式与呈现要求"
    review —— 证据不足或偏差轻微，须渲染页面图像人工复核后再决定是否写入

注意 PDF 导出常见的 10.5pt -> 10.56pt 浮点偏差，不得把合规值误报为错误。
"""

import argparse
import collections
import hashlib
import json
import re
import sys
from bisect import bisect_right
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from citations import citations

try:
    import pymupdf
except ImportError:
    try:
        import fitz as pymupdf
    except ImportError:
        sys.exit("需要安装 pymupdf：python -m pip install pymupdf")

CN = re.compile(r"[\u4e00-\u9fff]")
FIG_CAP = re.compile(r"^图\s*\d+\.\d+")
TBL_CAP = re.compile(r"^表\s*\d+\.\d+")
DOT_LEADER = re.compile(r"\.{4,}|…{2,}")

NUAA = {
    "body_size": 10.5,
    "body_font": ("SimSun", "宋体", "STSong", "NSimSun"),
    "chapter_size": 15.0,
    "chapter_font": ("SimHei", "黑体"),
    "line_spacing": 20.0,
    "keywords_min": 5,
    "keywords_max": 8,
    "header_size": 10.5,
    "size_tolerance": 0.30,      # PDF 导出浮点容差（10.5 -> 10.56）
    "size_error_delta": 0.90,    # 超过此偏差判为明确错误
    "line_error_delta": 1.50,    # 行距超过此偏差判为明确错误
    "caption_center_tol": 20.0,
}

# 摘要篇幅仅用于内部筛选一般建议，不作为校规要求输出。
DEGREE_RULES = {
    "phd": {
        "label": "博士",
        "abstract_min": 800,
        "abstract_max": 1100,
        "body_min": 50000,
        "body_max": 100000,
        "header_odd": "南京航空航天大学博士学位论文、实践成果",
    },
    "master": {
        "label": "硕士",
        "abstract_min": 400,
        "abstract_max": 1000,
        "body_min": 30000,
        "body_max": 60000,
        "header_odd": "南京航空航天大学硕士学位论文、实践成果",
    },
}


def detect_degree(pages, degree="auto"):
    """用户指定优先。自动识别时按学号、论文编号、标题顺序收集证据，冲突时不猜测。"""
    if degree in DEGREE_RULES:
        return degree, f"用户指定：{DEGREE_RULES[degree]['label']}"
    if degree != "auto":
        raise ValueError("学位层次应为 auto、phd 或 master")
    front = []
    for page in pages[:3]:
        text = re.sub(r"[ \t\u3000]+", "", page.get_text())
        # 声明模板常写“博/硕士学位论文”，不能用作题名页证据。
        stop = re.search(r"(?m)^(承诺书|独创性声明|原创性声明|摘要|目录)\s*$", text)
        if stop:
            # 摘要或声明页标题上方可能已有篇眉，不把它当作封面层次证据。
            if not front:
                front.append(text[:stop.start()])
            break
        front.append(text)
    cover = "\n".join(front)
    signals = {}
    patterns = (
        ("学号前缀", r"学号[：:]?\s*([BS])(?=[A-Z0-9])"),
        ("论文编号类别码", r"论文编号[：:]?\s*\d{7}\s*\d{2}[-－]\s*([BS])\d{3}"),
        ("封面或题名页", r"(?m)^(?:南京航空航天大学)?(?:学术学位|专业学位|[\u4e00-\u9fff]{1,5}学)?"
                     r"(博士|硕士)(?:专业|研究生)?学位论文"),
    )
    for source, pattern in patterns:
        for value in re.findall(pattern, cover):
            signals[source + value] = "phd" if value in ("B", "博士") else "master"
    evidence = "、".join(signals)
    if len(set(signals.values())) == 1:
        return next(iter(signals.values())), evidence
    reason = f"学位层次信息冲突（{evidence}）" if signals else "未识别到可靠的学位层次信息"
    return "unknown", reason + "，请向用户确认后用 --degree phd 或 --degree master 重新核查"


def issue(severity, rule, spec, page, observation, suggestion, evidence=None):
    d = {
        "severity": severity,
        "rule": rule,
        "spec": spec,
        "page": page,
        "observation": observation,
        "suggestion": suggestion,
    }
    if evidence:
        d["evidence"] = evidence
    return d


REF_MARK = re.compile(r"\[[JMDCSR]\]|\[\d{4}-\d{2}-\d{2}\]|\d{4}\s*[,，]\s*(?:\d+\s*)?[（(]\d+[）)]|^\s*[\d①②③④⑤⑥⑦⑧⑨]+[\.、\s]")


def line_items(page):
    """提取文本行，并标记页眉/脚注区文本；表格仅在疑似异常页按需标记。"""
    h = page.rect.height
    out = []
    for b in page.get_text("dict")["blocks"]:
        if b["type"] != 0:
            continue
        for l in b["lines"]:
            spans = []
            for s in l["spans"]:
                if not s["text"].strip():
                    continue
                s = dict(s)
                s["_in_table"] = False
                s["_in_footnote"] = s["bbox"][1] > h * 0.85
                spans.append(s)
            if not spans:
                continue
            text = "".join(s["text"] for s in spans).strip()
            in_table = sum(1 for s in spans if s["_in_table"]) >= max(1, len(spans) // 2)
            out.append({
                "text": text,
                "bbox": l["bbox"],
                "spans": spans,
                "baseline": min(s["origin"][1] for s in spans),
                "top": min(s["bbox"][1] for s in spans),
                "bottom": max(s["bbox"][3] for s in spans),
                "in_table": in_table,
                "in_footnote": min(s["bbox"][1] for s in spans) > h * 0.85,
                "in_header": min(s["bbox"][1] for s in spans) < h * 0.09,
            })
    return out


def mark_table_spans(page, merged_lines):
    """仅对疑似异常的页检测表格区域，给落在表格内的 span 打标，避免逐页 find_tables 开销。"""
    try:
        tables = [pymupdf.Rect(t.bbox) for t in page.find_tables().tables]
    except Exception:
        return merged_lines
    if not tables:
        return merged_lines
    for ln in merged_lines:
        for s in ln["spans"]:
            if any(pymupdf.Rect(s["bbox"]).intersects(t) for t in tables):
                s["_in_table"] = True
        ln["in_table"] = sum(1 for s in ln["spans"] if s["_in_table"]) >= max(1, len(ln["spans"]) // 2)
    return merged_lines


def zone(y, height):
    if y < height * 0.09:
        return "header"
    if y > height * 0.89:
        return "footer"
    return "body"


def dominant_body_size(lines):
    c = collections.Counter()
    for ln in lines:
        t = ln["text"]
        if ln.get("in_table") or ln.get("in_footnote") or ln.get("in_header"):
            continue
        if len(CN.findall(t)) < 12 or FIG_CAP.match(t) or TBL_CAP.match(t) or DOT_LEADER.search(t):
            continue
        for s in ln["spans"]:
            if s.get("_in_table") or s.get("_in_footnote"):
                continue
            if CN.search(s["text"]) and any(f.lower() in s["font"].lower() for f in NUAA["body_font"]):
                c[round(s["size"], 2)] += 1
    return c.most_common(1)[0][0] if c else NUAA["body_size"]


def is_body_line(ln, body_size):
    t = ln["text"]
    if ln.get("in_table") or ln.get("in_footnote") or ln.get("in_header"):
        return False
    if len(CN.findall(t)) < 12 or len(t) < 15:
        return False
    if FIG_CAP.match(t) or TBL_CAP.match(t) or DOT_LEADER.search(t):
        return False
    if REF_MARK.search(t):
        return False
    for s in ln["spans"]:
        if s.get("_in_table") or s.get("_in_footnote"):
            continue
        if "simhei" in s["font"].lower() or "黑体" in s["font"]:
            return False
        if s["size"] >= body_size + 2.0:
            return False
    return True


def merge_visual_lines(lines):
    """把基线差 <=4pt 的拆行合并为同一视觉行，取主体 span 的基线。"""
    out = []
    for ln in sorted(lines, key=lambda x: x["baseline"]):
        if out and abs(ln["baseline"] - out[-1]["baseline"]) <= 4.0:
            prev = out[-1]
            # 取字号最大的主体 span 的基线作为该视觉行基线
            prev_size = max(s["size"] for s in prev["spans"])
            cur_size = max(s["size"] for s in ln["spans"])
            if cur_size > prev_size + 0.5:
                prev["baseline"] = ln["baseline"]
            prev["spans"].extend(ln["spans"])
            prev["text"] = prev["text"] + ln["text"]
            prev["bbox"] = (
                min(prev["bbox"][0], ln["bbox"][0]),
                min(prev["bbox"][1], ln["bbox"][1]),
                max(prev["bbox"][2], ln["bbox"][2]),
                max(prev["bbox"][3], ln["bbox"][3]),
            )
            for k in ("in_table", "in_footnote", "in_header"):
                prev[k] = prev.get(k, False) and ln.get(k, False)
        else:
            out.append(dict(ln, spans=list(ln["spans"])))
    return out


def abstract_title_index(lines):
    """定位“摘要”标题后一行索引，兼容单行“摘 要”与分行“摘 / 要”。"""
    head = lines[:12]
    for i, ln in enumerate(head):
        if re.match(r"^摘\s*要$", ln["text"]):
            return i + 1
        if ln["text"].strip() == "摘" and i + 1 < len(head) and head[i + 1]["text"].strip() == "要":
            return i + 2
    return None


def detect_boundaries(pages, lines_by_page):
    """定位中文摘要页、正文起始页（绪论/第一章）、参考文献起始页。"""
    abstract_page = body_start = ref_start = None
    for pno, lines in lines_by_page.items():
        if abstract_page is None and abstract_title_index(lines) is not None:
            abstract_page = pno
        if ref_start is None and any(re.match(r"^参\s*考\s*文\s*献$", ln["text"]) for ln in lines[:12]):
            ref_start = pno
        if body_start is None and pno > (abstract_page or 0):
            # 正文第一页通常含"绪论"或"第一章"独立标题（黑体大字）
            for ln in lines[:12]:
                if re.match(r"^(绪论|第[一二三四五六七八九十百\d]+章)", ln["text"]) and not DOT_LEADER.search(ln["text"]):
                    if len(ln["text"]) <= 26 and (ln["spans"][0]["size"] >= 13 or "hei" in ln["spans"][0]["font"].lower()):
                        body_start = pno
                        break
    return abstract_page, body_start, ref_start


def check_abstract_and_keywords(lines_by_page, abstract_page, degree):
    out = []
    rule = DEGREE_RULES.get(degree)
    spec = "中文摘要篇幅（一般建议）"
    if abstract_page is None:
        return [issue("review", "abstract-length", spec, None,
                      "未能自动定位中文摘要页。", "人工核对摘要字数与关键词。")]
    lines = lines_by_page.get(abstract_page, [])
    start = abstract_title_index(lines)
    if start is None:
        return []
    body, kw_line, reached_end = [], None, False
    for pno in range(abstract_page, min(abstract_page + 3, max(lines_by_page) + 1)):
        pg_lines = lines_by_page.get(pno, [])
        begin = start if pno == abstract_page else 0
        for ln in pg_lines[begin:]:
            t = ln["text"].strip()
            # 剔除页眉、罗马页码、重复题名行与标题本身
            if ln.get("in_header") or ln.get("in_footnote"):
                continue
            if t in ("摘", "要") or re.match(r"^摘\s*要$", t) or re.match(r"^[ivxlcdmIVXLCDM]{1,5}$", t):
                continue
            if len(t) <= 2 and not CN.search(t):
                continue
            if re.match(r"^关\s*键\s*词", t):
                kw_line = t
                break
            if re.match(r"^(?:ABSTRACT|目\s*录$)", t, re.I):
                reached_end = True
                break
            body.append(t)
        if kw_line or reached_end:
            break
    cn_count = len(CN.findall("".join(body)))
    if not cn_count:
        out.append(issue(
            "review", "abstract-length", spec, abstract_page,
            "未提取到中文摘要正文。", "请查看原页，不能据此判定摘要过短。",
        ))
    elif rule and not rule["abstract_min"] <= cn_count <= rule["abstract_max"]:
        short = cn_count < rule["abstract_min"]
        out.append(issue(
            "low", "abstract-length", spec, abstract_page,
            "中文摘要过短。" if short else "中文摘要偏长。",
            "建议适当扩充。" if short else "建议适当缩短。",
            {"cn_chars": cn_count, "degree": degree},
        ))
    if kw_line:
        m = re.search(r"关键词[：:\s]*(.+)", kw_line)
        val = m.group(1) if m else ""
        sep_semi = ";" in val or "；" in val
        parts = [p for p in re.split(r"[,，;；、]", val) if p.strip()]
        if not (NUAA["keywords_min"] <= len(parts) <= NUAA["keywords_max"]) or sep_semi:
            out.append(issue(
                "error", "keywords", "二、1（4）中文关键词 5~8 个，逗号分隔", abstract_page,
                f"中文关键词“{val[:60]}”共 {len(parts)} 个" + ("，且含分号分隔符" if sep_semi else "") + "，与 5~8 个、逗号分隔的要求不符。",
                "将关键词调整为 5~8 个并用逗号分隔。",
            ))
    else:
        out.append(issue(
            "review", "keywords", "二、1（4）中文关键词另起一行、5~8 个、逗号分隔", abstract_page,
            "未能自动定位中文关键词行。", "人工核对关键词是否另起一行、5~8 个且用逗号分隔。",
        ))
    return out


def check_body_font(lines_by_page, body_size, body_start, ref_start, pages=None):
    errs, revs = [], []
    base = NUAA["body_size"]
    for pno, lines in lines_by_page.items():
        if pno < body_start or (ref_start and pno >= ref_start):
            continue
        merged = merge_visual_lines(lines)
        # 先粗筛是否存在字号异常，只有疑似异常页才调用开销较大的表格检测
        suspect = False
        for ln in merged:
            if not is_body_line(ln, body_size) or ln["text"].lstrip().startswith("注："):
                continue
            if len(CN.findall(ln["text"])) < 25:
                continue
            for s in ln["spans"]:
                if s.get("_in_footnote") or len(CN.findall(s["text"])) < 20:
                    continue
                if any(f.lower() in s["font"].lower() for f in NUAA["body_font"]) and abs(s["size"] - body_size) >= NUAA["size_error_delta"]:
                    suspect = True
                    break
            if suspect:
                break
        if suspect and pages is not None:
            mark_table_spans(pages[pno - 1], merged)
        bad_err, bad_rev = [], []
        for ln in merged:
            if not is_body_line(ln, body_size):
                continue
            if ln["text"].lstrip().startswith("注："):
                continue
            if len(CN.findall(ln["text"])) < 25:
                continue
            for s in ln["spans"]:
                if s.get("_in_table") or s.get("_in_footnote"):
                    continue
                if len(CN.findall(s["text"])) < 20:
                    continue
                if not any(f.lower() in s["font"].lower() for f in NUAA["body_font"]):
                    continue
                # 排除上标/下标、图内标注等明显小字号文本
                if s["size"] < body_size * 0.85:
                    continue
                d = s["size"] - base
                if abs(d) <= NUAA["size_tolerance"]:
                    continue
                rec = (round(s["size"], 2), s["font"], s["text"].strip()[:28], round(s["bbox"][1], 1))
                (bad_err if abs(d) >= NUAA["size_error_delta"] else bad_rev).append(rec)
        if len(bad_err) >= 2:
            sizes = sorted(set(r[0] for r in bad_err))
            errs.append(issue(
                "error", "body-font", "四、3 正文宋体五号（10.5 pt）", pno,
                f"正文段落多处实测为 {','.join(str(x) for x in sizes)} pt（如“{bad_err[0][2]}”），"
                f"共 {len(bad_err)} 处，不符合正文宋体五号 10.5 pt 要求。",
                "将该页正文段落字号统一改为宋体 10.5 pt，并复核相邻段落是否一致。",
                {"samples": bad_err[:8]},
            ))
        elif bad_rev:
            revs.append(issue(
                "review", "body-font", "四、3 正文宋体五号（10.5 pt）", pno,
                f"正文出现 {len(bad_rev)} 处 {bad_rev[0][0]} pt 的宋体文本（如“{bad_rev[0][2]}”），与 10.5 pt 存在轻微偏差，可能为 PDF 嵌入或测量误差。",
                "在 Word 源文件中复核该段是否为宋体五号 10.5 pt；如仅提取偏差可保留。",
            ))
    return errs + revs


def check_chapter_font(lines_by_page, body_start, body_size):
    """只检查正文中真正的章标题行（排除目录与叙述句）。"""
    out = []
    for pno, lines in lines_by_page.items():
        if pno < body_start:
            continue
        for ln in merge_visual_lines(lines):
            t = ln["text"]
            if not re.match(r"^第[一二三四五六七八九十百\d]+章\s*\S{0,28}$", t):
                continue
            if re.search(r"[，。、；：,.;]|……|\.{3,}", t):
                continue
            head = ln["spans"][0]
            fname = head["font"].lower()
            is_hei = "simhei" in fname or "黑体" in fname
            known_font = is_hei or "simsun" in fname or "宋体" in fname or "times" in fname
            # 字号接近正文且非黑体的，视为正文叙述句而非章标题，不报错
            if not is_hei and head["size"] < body_size + 1.5:
                continue
            ok_size = abs(head["size"] - NUAA["chapter_size"]) <= 0.6
            if ok_size and not known_font:
                # CIDFont+F3 等嵌入子集无法由字体名判断字形，字号合规时不误报
                continue
            if not ok_size:
                out.append(issue(
                    "error", "chapter-font", "四、3 大标题（第一章）黑体小三号（15 pt）", pno,
                    f"章标题“{t[:32]}”实测为 {head['font']} {head['size']:.2f} pt，字号与黑体小三号（15 pt）不符。",
                    "将章标题字号设为小三号（15 pt）。",
                ))
            elif not is_hei:
                out.append(issue(
                    "review", "chapter-font", "四、3 大标题（第一章）黑体小三号（15 pt）", pno,
                    f"章标题“{t[:32]}”实测字体为 {head['font']}，字号 15 pt 合规，需核对是否为黑体。",
                    "在 Word 源文件中核对章标题字体是否设为黑体。",
                ))
    return out


def is_clean_body_line(ln, body_size):
    """纯正文行：排除含上下标、引用、公式字符的行，避免其造成假行距。"""
    if not is_body_line(ln, body_size):
        return False
    if ln.get("in_table") or ln.get("in_footnote"):
        return False
    if len(CN.findall(ln["text"])) < 25:
        return False
    for s in ln["spans"]:
        if s.get("_in_table") or s.get("_in_footnote"):
            return False
        if s["size"] < body_size * 0.82 or s["size"] > body_size * 1.18:
            return False
    return True


def check_line_spacing(lines_by_page, body_size, body_start, ref_start, pages=None):
    errs, revs = [], []
    target = NUAA["line_spacing"]
    for pno, lines in lines_by_page.items():
        if pno < body_start or (ref_start and pno >= ref_start):
            continue
        merged = merge_visual_lines(lines)
        body = [ln for ln in merged if is_clean_body_line(ln, body_size)]
        baselines = sorted(set(round(ln["baseline"], 1) for ln in body))
        diffs = [round(baselines[i + 1] - baselines[i], 1) for i in range(len(baselines) - 1)]
        valid = [d for d in diffs if 12 <= d <= 32]
        if len(valid) < 3:
            continue
        # 连续同值段检测：上标行会造成 16.6/23.4 交替，只有连续 >=3 组同值偏离才算真实行距异常
        runs, cur = [], [valid[0]]
        for d in valid[1:]:
            if abs(d - cur[-1]) <= 0.4:
                cur.append(d)
            else:
                runs.append(cur)
                cur = [d]
        runs.append(cur)
        best = max(runs, key=lambda r: (len(r), -abs(sum(r) / len(r) - target)))
        dom = sum(best) / len(best)
        cnt = len(best)
        delta = dom - target
        if abs(delta) >= NUAA["line_error_delta"] and cnt >= 3 and pages is not None:
            # 疑似表格行距时做表格排除后重算，避免 15.6pt 表格被当作正文行距
            mark_table_spans(pages[pno - 1], merged)
            body = [ln for ln in merged if is_clean_body_line(ln, body_size)]
            baselines = sorted(set(round(ln["baseline"], 1) for ln in body))
            diffs = [round(baselines[i + 1] - baselines[i], 1) for i in range(len(baselines) - 1)]
            valid = [d for d in diffs if 12 <= d <= 32]
            if len(valid) < 3:
                continue
            runs, cur = [], [valid[0]]
            for d in valid[1:]:
                if abs(d - cur[-1]) <= 0.4:
                    cur.append(d)
                else:
                    runs.append(cur)
                    cur = [d]
            runs.append(cur)
            best = max(runs, key=lambda r: (len(r), -abs(sum(r) / len(r) - target)))
            dom = sum(best) / len(best)
            cnt = len(best)
            delta = dom - target
        if abs(delta) >= NUAA["line_error_delta"] and cnt >= 3:
            errs.append(issue(
                "error", "line-spacing", "四、4（1）正文段落和标题一律取固定行间距 20 磅", pno,
                f"正文连续 {cnt} 组基线间距为 {dom:.1f} pt，偏离固定行距 20 磅。",
                "将该页正文及标题段落行距统一设为固定值 20 磅，并复核相邻页面。",
                {"dominant": round(dom, 1), "groups": cnt, "samples": valid[:14]},
            ))
        elif abs(delta) >= 0.8 and cnt >= 3:
            revs.append(issue(
                "review", "line-spacing", "四、4（1）固定行间距 20 磅", pno,
                f"正文连续 {cnt} 组基线间距为 {dom:.1f} pt，与 20 磅存在 {abs(delta):.1f} pt 偏差。",
                "核对 Word 段落行距设置是否为固定值 20 磅。",
            ))
    return errs + revs


def check_header(pages, lines_by_page, abstract_page, degree):
    errs, revs = [], []
    if abstract_page is None:
        return []
    center = pages[0].rect.width / 2
    missing, off, size_bad, wrong_degree = [], [], [], []
    for pno in range(abstract_page, len(pages) + 1):
        h = pages[pno - 1].rect.height
        hdr = [ln for ln in lines_by_page.get(pno, []) if ln["top"] < h * 0.09 and ln["text"].strip()]
        if not hdr:
            missing.append(pno)
            continue
        ln = hdr[0]
        if degree in DEGREE_RULES and (pno - abstract_page) % 2 == 0:
            header = re.sub(r"\s+", "", "".join(line["text"] for line in hdr))
            match = re.search(r"南京航空航天大学(博士|硕士)(?:专业)?学位论文", header)
            if match and match.group(1) != DEGREE_RULES[degree]["label"]:
                wrong_degree.append(pno)
        cx = (ln["bbox"][0] + ln["bbox"][2]) / 2
        if abs(cx - center) > 20:
            off.append((pno, round(cx - center, 1)))
        s = ln["spans"][0]
        if abs(s["size"] - NUAA["header_size"]) > 0.3:
            size_bad.append((pno, round(s["size"], 2)))
    if wrong_degree:
        expected = DEGREE_RULES[degree]["header_odd"]
        revs.append(issue(
            "review", "header-degree", "三、4 奇数页篇眉与学位层次一致", wrong_degree[0],
            f"从摘要起计的奇数页中有 {len(wrong_degree)} 页篇眉学位层次不符，"
            f"涉及 PDF 第 {', '.join(map(str, wrong_degree[:12]))} 页。",
            f"核对原页的奇偶页及篇眉，确认后按“{expected}”对应的学位层次修正。",
            {"pages": wrong_degree, "degree": degree},
        ))
    if size_bad:
        errs.append(issue(
            "error", "header", "三、4 篇眉宋体五号居中", size_bad[0][0],
            f"篇眉字号实测偏离五号（10.5 pt）：第 {size_bad[0][0]} 页为 {size_bad[0][1]} pt，共 {len(size_bad)} 页。",
            "将篇眉字号统一改为宋体五号（10.5 pt）。",
        ))
    if missing:
        revs.append(issue(
            "review", "header", "三、4 从摘要开始设置篇眉", missing[0],
            f"第 {','.join(str(x) for x in missing[:12])} 页未可靠识别到篇眉（共 {len(missing)} 页）。",
            "核对原页篇眉是否存在，并确认从摘要页开始设置。",
        ))
    if off:
        revs.append(issue(
            "review", "header", "三、4 篇眉居中", off[0][0],
            f"篇眉文本中心相对页面中心偏移超过 20 pt：第 {off[0][0]} 页偏移 {off[0][1]} pt，共 {len(off)} 页。",
            "核对篇眉段落是否设置为居中对齐，并排除页边距或文本框位置影响。",
        ))
    return errs + revs


def check_figure_caption(lines_by_page, pages, body_start, body_size):
    """以版心中心为基准检查图题居中；排除正文中的“图 X.Y 所示”叙述句。"""
    out = []
    for pno, lines in lines_by_page.items():
        if pno < body_start:
            continue
        merged = merge_visual_lines(lines)
        body = [ln for ln in merged if is_body_line(ln, body_size)]
        if len(body) < 3:
            continue
        # 版心左右边界取正文行首/行尾的众数，中心 = (left+right)/2
        left = collections.Counter(round(ln["bbox"][0]) for ln in body).most_common(1)[0][0]
        right = collections.Counter(round(ln["bbox"][2]) for ln in body).most_common(1)[0][0]
        center = (left + right) / 2
        for ln in merged:
            t = ln["text"]
            if not FIG_CAP.match(t):
                continue
            if len(t) > 60 or re.search(r"[。；;]$|^图\s*\d+\.\d+\s*(为|所示|见)|所示|如图|见表", t):
                continue
            if abs(ln["spans"][0]["size"] - body_size) > 1.0:
                continue
            cx = (ln["bbox"][0] + ln["bbox"][2]) / 2
            cap_w = ln["bbox"][2] - ln["bbox"][0]
            delta = abs(cx - center)
            # 宽度小于版心 55% 的多为双栏/并列子图，居中基准可能是分栏中心，不作硬判
            if 20 < delta <= 45:
                out.append(issue(
                    "low", "figure-caption", "三、6 图号和图题居中置于图下方", pno,
                    f"图题“{t[:40]}”相对版心中心偏移 {delta:.1f} pt。",
                    "建议核对图题与对应图框的水平居中关系，将图题居中对齐。",
                    {"offset_pt": round(delta, 1)},
                ))
            elif delta > 45 and cap_w >= (right - left) * 0.55:
                out.append(issue(
                    "low", "figure-caption", "三、6 图号和图题居中置于图下方", pno,
                    f"单栏图题“{t[:40]}”相对版心中心偏移 {delta:.1f} pt，疑似未居中。",
                    "建议核对图题与对应图框的水平居中关系；若为双栏排版可忽略。",
                    {"offset_pt": round(delta, 1)},
                ))
            elif delta > 45:
                out.append(issue(
                    "review", "figure-caption", "三、6 图号和图题居中置于图下方", pno,
                    f"图题“{t[:40]}”相对版心中心偏移 {delta:.1f} pt，可能属双栏/并列子图居中。",
                    "核对原页图题与对应图框的居中关系后决定是否调整。",
                ))
    return out


def check_citations(lines_by_page, body_size, body_start, ref_start):
    """第一阶段仅测量排版。保留每处可疑编号及完整语境，语义由当前 AI 复核。"""
    # 先拼接正文，再定位序号。换行时不丢失句首、短行、独占行的引用或跨行编号。
    parts, spans, ends = [], [], []
    position = 0
    for page, lines in sorted(lines_by_page.items()):
        if page < body_start or (ref_start and page >= ref_start):
            continue
        for row, ln in enumerate(merge_visual_lines(lines), 1):
            if any(ln.get(k) for k in ("in_table", "in_header", "in_footnote")):
                continue
            if FIG_CAP.match(ln["text"]) or TBL_CAP.match(ln["text"]) or DOT_LEADER.search(ln["text"]):
                continue
            if re.match(r"^第[一二三四五六七八九十百\d]+章", ln["text"]) and ln["spans"][0]["size"] >= 13:
                parts.append("\n\n")
                position += 2
                continue
            top = min(s["bbox"][1] for s in ln["spans"])
            for span in sorted(ln["spans"], key=lambda s: s["bbox"][0]):
                if span.get("_in_table") or span.get("_in_footnote"):
                    continue
                parts.append(span["text"])
                spans.append((position, page, row, top, span))
                position += len(span["text"])
                ends.append(position)
            parts.append("\n")
            position += 1

    text = "".join(parts)
    issues = []
    for start, end, numbers in citations(text):
        # 只测量数字所在的文字块，忽略相邻标点和方括号的字号。
        measurements = []
        for i in range(bisect_right(ends, start), len(spans)):
            offset, page, row, top, span = spans[i]
            if offset >= end:
                break
            if not re.search(r"\d", text[max(start, offset):min(end, ends[i])]):
                continue
            measurements.append({
                "page": page, "line": row, "size_pt": round(span["size"], 3),
                "ratio": round(span["size"] / body_size, 4),
                "top_delta_pt": round(span["bbox"][1] - top, 2),
                "span_bbox": [round(v, 2) for v in span["bbox"]],
            })
        if not measurements or all(m["ratio"] <= 0.82 and m["top_delta_pt"] <= 3
                                   for m in measurements):
            continue
        page = measurements[0]["page"]
        token = text[start:end].replace("\n", "")
        # 截取完整句子，异常长段落保留两侧各 240 字。标明本次目标，避免同句同号混淆。
        left = re.split(r"[。！？!?]|\n\n", text[max(0, start-240):start])[-1]
        right = re.split(r"(?<=[。！？!?])|\n\n", text[end:end+240], maxsplit=1)[0]
        context = (left + "⟦" + token + "⟧" + right).replace("\n", "").strip()
        key = json.dumps([page, start, context, measurements, body_size], ensure_ascii=False)
        cid = f"p{page}-" + hashlib.sha256(key.encode()).hexdigest()[:12]
        reason = ("字号接近正文" if all(m["ratio"] >= 0.92 for m in measurements)
                  else "字号或垂直位置需核实")
        details = "、".join(f'{m["size_pt"]} pt（行顶偏移 {m["top_delta_pt"]} pt）'
                           for m in measurements)
        issues.append(issue(
            "review", "references-format", "三、7 引文上标，待 AI 逐处判定", page,
            f"{cid} {token} {reason}。正文 {body_size:.2f} pt，编号 {details}。\n  原句：{context}",
            "判断标出编号在句中的作用。仅在它补充出处且原图确认平排时提议改为上标。",
            {"id": cid, "citation": token, "numbers": numbers, "context": context,
             "body_size_pt": body_size, "measurements": measurements},
        ))
    return issues


def check_margins(pages, lines_by_page, body_start, ref_start):
    xs, ys, xe, ye = [], [], [], []
    for pno, lines in lines_by_page.items():
        if pno < body_start or (ref_start and pno >= ref_start):
            continue
        h = pages[pno - 1].rect.height
        for ln in merge_visual_lines(lines):
            if not is_body_line(ln, NUAA["body_size"]):
                continue
            x0, y0, x1, y1 = ln["bbox"]
            if y0 < h * 0.09 or y1 > h * 0.89:
                continue
            if NUAA["body_size"] * 0.9 < (y1 - y0) < NUAA["body_size"] * 1.6:
                xs.append(x0)
                xe.append(pages[pno - 1].rect.width - x1)
                ys.append(y0)
                ye.append(pages[pno - 1].rect.height - y1)
    if len(xs) < 20:
        return [issue("review", "layout", "四、5 上/下 3.3 cm、左 3.0 cm、右 2.8 cm", body_start,
                      "未能采集足够正文边界样本以估算页边距。",
                      "在 Word 页面设置中核对上下左右页边距。")]
    pt2cm = 2.54 / 72.0
    est = {
        "top_cm": round(min(ys) * pt2cm, 2),
        "bottom_cm": round(min(ye) * pt2cm, 2),
        "left_cm": round(min(xs) * pt2cm, 2),
        "right_cm": round(min(xe) * pt2cm, 2),
    }
    return [issue(
        "review", "layout", "十、页面设置：上 3.3 cm、下 3.3 cm、左 3.0 cm、右 2.8 cm", body_start,
        "由 PDF 正文文字边界估算页边距："
        f"上 {est['top_cm']} cm、下 {est['bottom_cm']} cm、左 {est['left_cm']} cm、右 {est['right_cm']} cm；"
        "文字边界与 Word 页边距存在字符留白差异，不能直接据此判定。",
        "对照源文档“页面设置”精确测量并核对上下、左右页边距。",
        {"estimated_cm": est},
    )]


def run(pdf_path, school="nuaa", degree="auto"):
    doc = pymupdf.open(str(pdf_path))
    pages = list(doc)
    degree, degree_evidence = detect_degree(pages, degree)
    lines_by_page = {}
    for i, p in enumerate(pages):
        h = p.rect.height
        lines_by_page[i + 1] = [ln for ln in line_items(p)
                                if zone((ln["top"] + ln["bottom"]) / 2, h) == "body"
                                or ln["top"] < h * 0.09 or ln["top"] > h * 0.89]
    body_lines = [ln for pno, lines in lines_by_page.items() for ln in lines
                  if zone((ln["top"] + ln["bottom"]) / 2, pages[pno - 1].rect.height) == "body"]
    body_size = dominant_body_size(body_lines)
    abstract_page, body_start, ref_start = detect_boundaries(pages, lines_by_page)
    issues = []
    if school == "nuaa":
        issues += check_abstract_and_keywords(lines_by_page, abstract_page, degree)
        issues += check_body_font(lines_by_page, body_size, body_start or 1, ref_start, pages)
        issues += check_chapter_font(lines_by_page, body_start or 1, body_size)
        issues += check_line_spacing(lines_by_page, body_size, body_start or 1, ref_start, pages)
        issues += check_header(pages, lines_by_page, abstract_page, degree)
        issues += check_figure_caption(lines_by_page, pages, body_start or 1, body_size)
        issues += check_citations(lines_by_page, body_size, body_start or 1, ref_start)
        issues += check_margins(pages, lines_by_page, body_start or 1, ref_start)
    order = {"error": 0, "low": 1, "review": 2}
    issues.sort(key=lambda x: (order[x["severity"]], x["page"] or 0, x["rule"]))
    counts = collections.Counter(x["severity"] for x in issues)
    return {
        "pdf": str(pdf_path),
        "pages": len(pages),
        "school": school,
        "degree": degree,
        "degree_evidence": degree_evidence,
        "detected_body_size_pt": round(body_size, 2),
        "boundaries": {"abstract_page": abstract_page, "body_start": body_start, "ref_start": ref_start},
        "summary": {"error": counts["error"], "low": counts["low"], "review": counts["review"]},
        "issues": issues,
    }


def to_markdown(result):
    lines = [
        f"# 版面量化核查报告：{Path(result['pdf']).name}",
        "",
        f"页数：{result['pages']} ｜ 基准：{result['school'].upper()} ｜ "
        f"学位层次：{result['degree']}（{result.get('degree_evidence', '')}） ｜ "
        f"正文基准字号实测：{result['detected_body_size_pt']} pt ｜ "
        f"格式问题 {result['summary']['error']} / 低优先级 {result['summary']['low']} / "
        f"待人工复核 {result['summary']['review']}",
        "",
    ]
    for sev, title in [("error", "格式问题"), ("low", "低优先级格式问题"), ("review", "待人工复核")]:
        items = [x for x in result["issues"] if x["severity"] == sev]
        if not items:
            continue
        lines += [f"## {title}", ""]
        for x in items:
            pg = f"PDF 第 {x['page']} 页" if x["page"] else "未定位"
            lines.append(f"### {x['rule']}（{pg}）")
            lines.append(f"- 规范依据：{x['spec']}")
            lines.append(f"- 检查观察：{x['observation']}")
            lines.append(f"- 处理建议：{x['suggestion']}")
            lines.append("")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description="博士/硕士学位论文 PDF 版面量化核查")
    ap.add_argument("pdf", help="论文 PDF 路径")
    ap.add_argument("--school", default="nuaa", choices=["nuaa"], help="校级规范（默认 nuaa）")
    ap.add_argument("--degree", default="auto", choices=["auto", "phd", "master"], help="学位层次（默认 auto：B 开头学号=博士，S 开头=硕士）")
    ap.add_argument("--json", help="JSON 报告输出路径")
    ap.add_argument("--md", help="Markdown 报告输出路径")
    args = ap.parse_args()
    result = run(args.pdf, args.school, args.degree)
    if args.json:
        Path(args.json).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    md = to_markdown(result)
    if args.md:
        Path(args.md).write_text(md, encoding="utf-8")
    else:
        print(md)


if __name__ == "__main__":
    main()
