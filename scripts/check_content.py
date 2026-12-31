#!/usr/bin/env python3
"""博士/硕士学位论文全文交叉与文字层核查脚本（跨平台，依赖 pymupdf）。

用法：
    python check_content.py <论文.pdf> [--school nuaa] [--degree auto] [--json out.json] [--md out.md]

与 check_layout.py 同构，输出三级结果：
    error  —— 高确定，违反明文校规/格式清单，可直接写入"（一）根据南航学位论文撰写要求存在的问题"
    low    —— 低优先级呈现瑕疵/评审常见要求，写入"（二）其他常见要求与学术改进建议"下的"常见格式与呈现要求"，措辞用"建议/宜"
    review —— 须核对原文语义或原页图像后再决定是否写入

设计原则：
    1. 只做可定位、可验证的交叉核对与文本模式检查，不臆断内容质量。
    2. 对双面打印留白、自动编号、跨词叠字、参考文献区英文标点等设置豁免，避免误报。
    3. 结果按规则聚合，避免逐条刷屏；每条给出出现次数、页码与代表原文。
"""

import argparse
import collections
import difflib
import json
import re
import sys
from pathlib import Path

try:
    import pymupdf
except ImportError:
    try:
        import fitz as pymupdf
    except ImportError:
        sys.exit("需要安装 pymupdf：python -m pip install pymupdf")

sys.path.insert(0, str(Path(__file__).resolve().parent))
from citations import citations

import check_layout as cl

CN = re.compile(r"[\u4e00-\u9fff]")
FIG_CAP = re.compile(r"^图\s*(\d+\.\d+)\s*\S")
TBL_CAP = re.compile(r"^表\s*(\d+\.\d+)\s*\S")
LIST_ITEM = re.compile(r"^(图|表)\s*(\d+\.\d+)\s*(.*?)\.{3,}\s*(\d+)\s*$")
TOC_ITEM = re.compile(r"^(.{2,70}?)\.{4,}\s*(\d+)\s*$")
REF_NUMBER = re.compile(r"^[ \t]*[\[［【]\s*([1-9１-９]\d{0,4})\s*[\]］】]", re.M)


NUAA = {
    "title_max": 25,
    "note_font": ("KaiTi", "楷体", "STKaiti", "FangSong"),
    "note_size": 10.5,
    "note_tol": 0.35,
    "caption_size": 10.5,
    "caption_tol": 0.35,
    "recent_years": 5,
}

# 确定的叠字错误（不含跨词合法重叠，如"层层递进""加载载荷""座椅椅腿"）
REPEAT_TYPOS = (
    "的的", "了了", "在在", "是是", "和和", "与与", "这这", "那那",
    "中中", "均均", "也也", "并并", "而而", "及及", "对对", "为为",
    "有有", "不不", "将将", "把把", "被被", "从从", "由由", "所所",
)

# 高置信错别字/术语误用词典：(模式, 建议替换, 级别, 说明)
TYPO_DICT = (
    ("显示动力学", "显式动力学", "error", "力学仿真术语应为\"显式动力学\""),
    ("兰利研究中", "兰利研究中心", "error", "机构名称漏\"心\"字"),
    ("有目的的抗坠撞", "有目的地开展抗坠撞", "error", "\"的/地\"用法"),
    ("较好得", "较好地", "error", "\"的/地/得\"用法"),
    ("给与考虑", "给予考虑", "error", "固定搭配误写"),
    ("以代表表明", "以代表……表明", "error", "重复用字/语病"),
    ("按装", "安装", "error", "错别字"),
    ("既使", "即使", "error", "错别字"),
    ("作抛出", "作……抛出", "error", "错别字"),
    ("其它", "其他", "low", "学位论文宜统一用\"其他\""),
    ("斯而建", None, "review", "疑似人名译写有误，请核对原文"),
)

# 数字紧连的物理单位（排除型号、编号、年份）
UNIT_PAT = re.compile(
    r"(?<![A-Za-z0-9])\d+(?:\.\d+)?(?:ft/s|m/s|mm|cm|kPa|MPa|GPa|Hz|kHz|kg|kN|°C|μs|ms)\b"
)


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


def fmt_pages(pages, limit=12):
    ps = sorted(set(pages))
    s = "、".join(str(x) for x in ps[:limit])
    if len(ps) > limit:
        s += " 等共 %d 页" % len(ps)
    return s


def clean_lines(text):
    return [l.strip() for l in text.splitlines() if l.strip()]


def norm_title(s):
    """只保留汉字与希腊字母，用于比对清单与正文题名（忽略标点、数字、空格与文献标号）。"""
    return re.sub(r"[^\u4e00-\u9fff\u0370-\u03ff]", "", s)


NARRATIVE = ("所示", "如图", "见图", "见表", "如下", "可知", "详见", "表明")


def is_caption_line(line, kind, num):
    """区分独立图题/表题行与正文中的交叉引用句。"""
    if "...." in line or len(line) > 70:
        return False
    if re.search(r"[。；;！？?!]$", line):
        return False
    if any(k in line for k in NARRATIVE):
        return False
    tail = line[len(kind) + len(num):].strip()
    return len(tail) >= 2


def parse_front_and_body(pages, lines_by_page):
    """定位摘要、正文、参考文献、致谢起始页。"""
    abstract = body_start = ref_start = ack_start = None
    for p, lines in lines_by_page.items():
        if p <= 25 and abstract is None and any(re.match(r"^摘\s*要$", l) for l in lines[:8]):
            abstract = p
        if body_start is None and abstract and p > abstract + 3:
            for l in lines[:8]:
                if re.match(r"^(绪论|第[一二三四五六七八九十\d]+章)", l) and len(l) <= 40 and "...." not in l:
                    body_start = p
                    break
        if body_start and p > body_start + 20:
            if ref_start is None and any(re.match(r"^参\s*考\s*文\s*献$", l) for l in lines[:8]):
                ref_start = p
            if ack_start is None and any(re.match(r"^致\s*谢$", l) for l in lines[:8]):
                ack_start = p
    return abstract, body_start, ref_start, ack_start


def check_cover_and_front(pages, lines_by_page, school):
    out = []
    if school != "nuaa":
        return out
    cover = pages.get(1, "")
    # 题名长度（封面中文字名行，通常紧接"博士学位论文"之后）
    m = re.search(r"(?:博士|硕士)学位论文\s*\n(.+?)\n(?:研究生姓名|研究生|学科)", cover, re.S)
    if m:
        title = re.sub(r"\s+", "", m.group(1))
        if len(title) > NUAA["title_max"]:
            out.append(issue(
                "error", "title-length", "二、1（1）封面：题目严格控制在 25 字以内", 1,
                f"封面题名\"{title}\"共 {len(title)} 字，超过 25 字上限。",
                f"精简题名至 25 字以内（当前需删减 {len(title)-NUAA['title_max']} 字）。",
            ))
    # 承诺页签名与日期（图像核对提示）
    for p, lines in lines_by_page.items():
        if p > 8 or not any(re.match(r"^承\s*诺\s*书$", l) for l in lines[:5]):
            continue
        out.append(issue(
            "review", "commitment", "二、1（3）承诺页：含独创性声明和使用授权声明，须签名并填写日期", p,
            "已定位承诺书页；手写签名与日期不在文字层，须渲染页面图像核对是否均已填写。",
            "对照原页核对作者签名与日期栏，缺失者补签补填。",
        ))
        break
    # 空白页（豁免双面打印的章/前置起页留白）
    blanks = [p for p, t in pages.items()
              if not t.strip() and not doc_images.get(p, 0)]
    if blanks:
        # 双面打印时，奇数页起新部分的前一偶数页空白属正常留白
        meaningful = [p for p in blanks if not (p % 2 == 0 and (p + 1) in lines_by_page and lines_by_page[p + 1])]
        if meaningful:
            out.append(issue(
                "review", "blank-page", "通用格式清单：空白页未删除",
                meaningful[0],
                f"第 {fmt_pages(meaningful)} 为完全空白页（已排除双面打印起页留白）。",
                "对照 Word 源文档确认是否为多余分页符或空白页，必要时删除。",
                {"pages": meaningful},
            ))
    return out


def check_toc_and_lists(lines_by_page, body_start, ref_start):
    out = []
    toc_pages = [p for p in range(4, min(20, max(lines_by_page) + 1))
                 if any(re.match(r"^目\s*录$", l) for l in lines_by_page[p][:8])]
    if toc_pages:
        tp = toc_pages[0]
        end = next((p for p in range(tp + 1, min(tp + 6, max(lines_by_page))) if
                    any(re.match(r"^(图\s*清\s*单|图\s*表\s*清\s*单|表\s*清\s*单|注\s*释\s*表)", l)
                        for l in lines_by_page[p][:6])), min(tp + 4, max(lines_by_page)))
        list_start = next((p for p in range(tp + 1, min(tp + 8, max(lines_by_page)))
                           if any(re.match(r"^(图\s*清\s*单|图\s*表\s*清\s*单|表\s*清\s*单|注\s*释\s*表)", l)
                                  for l in lines_by_page[p][:6])), None)
        end = (list_start - 1) if list_start else min(tp + 4, max(lines_by_page))
        toc_lines = sum((lines_by_page[p] for p in range(tp, end + 1)), [])
        deep = [l for l in toc_lines if re.match(r"^\d+(?:\.\d+){3,}\s*$", l)]
        if deep:
            out.append(issue(
                "error", "toc-level", "二、1（6）目录：标题最多写到三级", tp,
                f"目录出现四级及以上编号 {len(deep)} 处，如\"{deep[0]}\"。",
                "将目录显示层级设为三级，或将四级标题并入三级标题。",
            ))
        entries = [(p, m.group(1).strip(), int(m.group(2)))
                   for p in range(tp, end + 1) for l in lines_by_page[p]
                   for m in [TOC_ITEM.match(l)] if m]
        norm = lambda s: re.sub(r"\s+", "", s)
        body_txt = {p: norm("".join(lines_by_page[p])) for p in range(body_start or 17, min((ref_start or max(lines_by_page) + 1) + 3, max(lines_by_page) + 1))}
        bad = []
        for p, title, pg in entries:
            t = norm(title)
            if len(t) < 3 or re.match(r"^(参考文献|致\s*谢|附\s*录|在学期间)", title):
                continue
            if not any(t in txt and q - (body_start or 17) + 1 == pg for q, txt in body_txt.items()):
                bad.append((title, pg, [q - (body_start or 17) + 1 for q, txt in body_txt.items() if t in txt][:4]))
        if bad:
            out.append(issue(
                "error", "toc-page", "二、1（6）目录：条目标题与页码须与正文一致", tp,
                f"目录共 {len(entries)} 条，其中 {len(bad)} 条的标题或页码与正文不符，如\"{bad[0][0]}\"（目录记 {bad[0][1]}，正文实际 {bad[0][2]}）。",
                "更新目录域并核对每条页码，确保自动生成目录与正文一致。",
                {"samples": bad[:8]},
            ))

    # 图、表清单 vs 正文题名与页码
    lst = {"图": {}, "表": {}}
    for p in range(6, min(22, max(lines_by_page) + 1)):
        for l in lines_by_page[p]:
            m = LIST_ITEM.match(l)
            if m:
                lst[m.group(1)][m.group(2)] = (p, m.group(3).strip(), int(m.group(4)))
    cands = {"图": collections.defaultdict(list), "表": collections.defaultdict(list)}
    for p in range(body_start or 17, ref_start or max(lines_by_page) + 1):
        for l in lines_by_page[p]:
            for kind, pat in (("图", FIG_CAP), ("表", TBL_CAP)):
                m = pat.match(l)
                if m and "...." not in l and not re.search(r"[。；;！？?!]$", l):
                    cands[kind][m.group(1)].append((p, l))

    def pick(num, title, kind):
        """按与清单题名的相似度选出真正的图题/表题行，避免把正文引用句误当题名。"""
        clist = cands[kind].get(num, [])
        if not clist:
            return None
        want = norm_title(title)
        pool = [(p, l) for p, l in clist if is_caption_line(l, kind, num)] or clist
        best = max(pool, key=lambda c: difflib.SequenceMatcher(
            None, want, norm_title(c[1][len(kind) + len(num):])).ratio())
        got = norm_title(best[1][len(kind) + len(num):])
        ratio = difflib.SequenceMatcher(None, want, got).ratio() if want else 1.0
        return best[0], best[1], ratio

    body = {"图": {}, "表": {}}
    body_pg = {"图": {}, "表": {}}
    for kind in ("图", "表"):
        for num, cands_list in cands[kind].items():
            body_pg[kind][num] = [p - (body_start or 17) + 1 for p, _ in cands_list]
            if lst[kind].get(num):
                body[kind][num] = pick(num, lst[kind][num][1], kind)[:2]
            else:
                body[kind][num] = cands_list[0]
    for kind in ("图", "表"):
        if not lst[kind] and not body[kind]:
            continue
        title_mismatch, pg_mismatch, missing = [], [], []
        for num, (lp, title, listed_pg) in lst[kind].items():
            if num not in body[kind]:
                missing.append(num)
                continue
            bp, bline, ratio = pick(num, title, kind)
            a, b = norm_title(title), norm_title(bline[len(kind) + len(num):])
            if ratio < 0.95 and a != b and a not in b and b not in a:
                title_mismatch.append((num, title[:45], bline[:45]))
            if listed_pg not in body_pg[kind][num]:
                pg_mismatch.append((num, listed_pg, body_pg[kind][num]))
        for num in body[kind]:
            if num not in lst[kind]:
                missing.append(num)
        if title_mismatch:
            first = title_mismatch[0]
            out.append(issue(
                "error", "list-caption", f"二、1（7）{kind}清单：清单题名须与正文{kind}题一致",
                lst[kind][first[0]][0] if first[0] in lst[kind] else body[kind][first[0]][0],
                f"{kind}清单与正文题名不一致 {len(title_mismatch)} 处，如 {kind}{first[0]}：清单为\"{first[1]}\"，正文为\"{first[2]}\"。",
                f"逐一核对并统一{kind}清单与正文{kind}题中的符号、大小写与文字。",
                {"samples": title_mismatch[:8]},
            ))
        if pg_mismatch:
            first = pg_mismatch[0]
            out.append(issue(
                "error", "list-page", f"二、1（7）{kind}清单：清单页码须与正文一致",
                lst[kind][first[0]][0] if first[0] in lst[kind] else None,
                f"{kind}清单页码与正文实际页码不符 {len(pg_mismatch)} 处，如 {kind}{first[0]}：清单记 {first[1]}，正文在第 {first[2]} 页。",
                "更新清单页码，使其与正文实际页码一致。",
                {"samples": pg_mismatch[:8]},
            ))
        if missing:
            out.append(issue(
                "review", "list-missing", f"二、1（7）{kind}清单与正文{kind}号须一一对应",
                None,
                f"文字层识别到的{kind}清单与正文编号存在差异：{', '.join(kind+x for x in sorted(set(missing))[:12])}{' 等' if len(set(missing))>12 else ''}（可能为连字符编号或 Word 自动编号未被提取）。",
                f"对照原页核对{kind}清单与正文{kind}号是否一一对应。",
            ))
        # 编号连续性（仅报同章中间跳号，起始不为 1 多为自动编号提取差异）
        by_ch = collections.defaultdict(list)
        for num in body[kind]:
            c, n = num.split(".")
            by_ch[int(c)].append(int(n))
        gaps = []
        for c in sorted(by_ch):
            ns = sorted(by_ch[c])
            miss = [x for x in range(min(ns), max(ns) + 1) if x not in ns]
            if miss:
                gaps.append((c, miss))
        if gaps:
            out.append(issue(
                "review", "figure-sequence" if kind == "图" else "table-sequence",
                f"五、{kind}编号由章序号与本章序号构成，连续无跳号", None,
                f"文字层识别到的{kind}编号存在中间跳号：{gaps[:5]}（请排除自动编号提取差异）。",
                f"核对原页，若确有跳号则重排{kind}编号并同步更新清单与正文引用。",
            ))
    return out


def check_note_font(lines_by_page, body_start, ref_start, pages):
    """校规五：图表注释用（注：……），楷体五号。"""
    out = []
    bad = []
    for p in range(body_start or 17, ref_start or max(lines_by_page) + 1):
        for ln in cl.line_items(pages[p - 1]):
            if not re.match(r"^[（(]?注[：:]", ln["text"]):
                continue
            s = ln["spans"][0]
            is_kai = any(f.lower() in s["font"].lower() for f in NUAA["note_font"])
            bad_size = abs(s["size"] - NUAA["note_size"]) > NUAA["note_tol"]
            if not is_kai or bad_size:
                bad.append((p, round(s["size"], 2), s["font"], ln["text"][:55]))
    if bad:
        detail = "；".join(f"第 {x[0]} 页 {x[2]} {x[1]} pt\"{x[3][:24]}\"" for x in bad[:4])
        out.append(issue(
            "error", "note-font", "三、6 图表注释用\"（注：……）\"，楷体五号",
            bad[0][0],
            f"图表注释字体/字号不符合楷体五号（10.5 pt）共 {len(bad)} 处：{detail}。",
            "将图表注释统一设为楷体五号（10.5 pt），与正文宋体五号区分。",
            {"samples": bad[:10]},
        ))
    return out


def check_references(lines_by_page, body_start, ref_start, ack_start):
    out = []
    if not ref_start:
        return out
    ref_end = ack_start if ack_start and ack_start > ref_start else max(lines_by_page) + 1
    ref_text = "\n".join(line for p in range(ref_start, ref_end) for line in lines_by_page[p])
    # 文后仅认条目起始编号，避免把标题、日期等方括号内的数字计作条目。
    ref_pages = {}
    for page in range(ref_start, ref_end):
        for number in REF_NUMBER.findall("\n".join(lines_by_page[page])):
            ref_pages.setdefault(int(number), page)
    refs = set(ref_pages)
    if not refs or not body_start or body_start >= ref_start:
        return [issue("review", "ref-boundary", "参考文献引用对应关系", ref_start,
                      "未可靠识别正文起点或文后条目编号，无法核对引用关系。",
                      "对照正文及文后条目核实编号。")]
    body_text = "\n".join(line for p in range(body_start, ref_start) for line in lines_by_page[p])
    first_seen = dict.fromkeys(n for _, _, group in citations(body_text) for n in group)
    cites = set(first_seen)
    uncited = sorted(refs - cites)
    if uncited:
        out.append(issue(
            "error", "ref-uncited", "二、2（4）参考文献：只列作者直接阅读过、正文引用过的文献", ref_pages[uncited[0]],
            f"文后共 {len(refs)} 条文献，其中 {len(uncited)} 条在正文文字层未检出引用：{', '.join('['+str(x)+']' for x in uncited[:25])}{' 等' if len(uncited)>25 else ''}。",
            "在正文相应论述处补引上述文献，或删除正文确未引用的条目并重排序号。",
            {"uncited": uncited, "pages": {n: ref_pages[n] for n in uncited}},
        ))
    dangling = sorted(cites - refs)
    if dangling:
        out.append(issue(
            "error", "ref-dangling", "三、7 参考文献：正文引用须与文后条目一一对应", None,
            f"正文引用但文后无对应条目的编号：{dangling[:20]}。",
            "补齐文后文献条目或改正正文引用编号。",
        ))
    # 首次引用顺序
    order = [n for n in first_seen if n in refs]
    desc = [(order[i - 1], order[i]) for i in range(1, len(order)) if order[i] < order[i - 1]]
    if desc:
        out.append(issue(
            "review", "ref-order", "三、7 顺序编码制：正文引用按首次出现顺序递增", None,
            f"正文方括号编号首次出现顺序存在 {len(desc)} 处逆序，如 [{desc[0][0]}] 之后先出现 [{desc[0][1]}]（需排除公式编号、参数区间等非引用）。",
            "核对是否为真实文献引用；若是，按正文首次出现顺序重新编号文后文献并同步修改正文引用号。",
        ))
    # 著录异常
    anomalies = []
    for m in re.finditer(r"\[(\d+)\]\s*(.*?)(?=\n\[\d+\]|\Z)", ref_text, re.S):
        n = int(m.group(1))
        body = " ".join(m.group(2).split())
        flags = []
        if ".." in body or "。。" in body:
            flags.append("双句点")
        if body.rstrip().endswith((",", "，")):
            flags.append("逗号结尾")
        if re.search(r"Administration\s+F\s*A|Assistance\s+F\s*A", body):
            flags.append("机构名称倒装")
        if "．" in body and "." in body:
            flags.append("全半角句点混用")
        if flags:
            anomalies.append((n, flags, body[:150]))
    hard = [x for x in anomalies if any(f in x[1] for f in ("双句点", "逗号结尾", "机构名称倒装"))]
    soft = [x for x in anomalies if x not in hard]
    if hard:
        out.append(issue(
            "error", "ref-entry", "三、7 参考文献著录式：标点、机构名与格式统一", ref_start,
            f"发现 {len(hard)} 条明确著录异常：{'; '.join('[%d]%s'%(x[0],'/'.join(x[1])) for x in hard[:6])}。",
            "逐条修正：删除多余标点、补全末句点、改正倒装的机构名称。",
            {"samples": hard[:12]},
        ))
    if soft:
        out.append(issue(
            "low", "ref-punct", "评审常见要求：参考文献标点体例宜全文统一", ref_start,
            f"发现 {len(soft)} 条文献存在全半角句点混用（如 [{soft[0][0]}]）。",
            "建议统一同一条文献内的标点体例。",
            {"samples": soft[:12]},
        ))
    # 类型标识内部一致性（仅当论文自行采用 GB/T 标识时按常见要求提出）
    tags = collections.Counter(re.findall(r"\[([MJCDRS])\]", ref_text))
    if tags and len(refs) > 10:
        no_tag = [int(m.group(1)) for m in re.finditer(r"\[(\d+)\]\s*(.*?)(?=\n\[\d+\]|\Z)", ref_text, re.S)
                  if not re.search(r"\[[MJCDRS]\]", m.group(2))]
        if 0 < len(no_tag) <= max(3, len(refs) * 0.1):
            out.append(issue(
                "low", "ref-tag", "评审常见要求：自行采用文献类型标识时应全文一致", ref_start,
                f"多数文献带 [J]/[D]/[R] 等类型标识，但有 {len(no_tag)} 条缺失：{no_tag[:12]}。",
                "建议统一为同一著录体例：或全部保留类型标识，或按南航简化式全部不加。",
            ))
    # 文献时效
    years = [int(y) for y in re.findall(r"(?:19|20)\d{2}", ref_text)]
    if years:
        recent = sum(y >= max(years) - NUAA["recent_years"] + 1 for y in years)
        ratio = recent / len(years)
        if ratio < 0.15:
            out.append(issue(
                "low", "ref-recency", "评审常见要求：参考文献宜兼顾近五年前沿成果", ref_start,
                f"共 {len(refs)} 条文献，近五年（{max(years)-NUAA['recent_years']+1} 年以来）约 {recent} 条，占比 {ratio:.1%}。",
                "建议补充近五年本方向代表性期刊与会议论文，提升文献时效性。",
            ))
    return out


FIRST_PERSON = re.compile(r"我们|本人|(?<!自)我(?![国校院方军省市县])")


def first_person_candidates(lines_by_page, body_start, ref_start, ack_start):
    """仅标记位置。合并同页断行以识别“我/们”，不按引号推断说话者。"""
    start = body_start or 1
    stop = min((p for p in (ref_start, ack_start) if p and p >= start), default=None)
    for page, lines in sorted(lines_by_page.items()):
        if page < start or (stop and page >= stop):
            continue
        headings = {re.sub(r"\s+", "", line) for line in lines[:8]}
        if headings & {"致谢", "参考文献"}:
            break
        if headings & {"承诺书", "声明", "原创性声明", "学位论文原创性声明", "学位论文使用授权书"}:
            continue
        text = re.sub(r"\s+", "", "".join(lines))
        for match in FIRST_PERSON.finditer(text):
            word = match.group()
            offset = match.start()
            cid = f"fp-{page}-{offset}"
            left = text[max(0, offset-55):offset]
            right = text[match.end():match.end()+55]
            context = f"{left}⟦{word}⟧{right}"
            yield issue(
                "review", "first-person", "评审常见要求：正文行文人称", page,
                f"{cid} 待核对语境：{context}", "请逐处确认说话者及所在章节。",
                {"id": cid, "word": word, "offset": offset, "context": context},
            )


def check_text_issues(lines_by_page, body_start, ref_start, ack_start):
    out = []
    limit = (ref_start or ack_start or max(lines_by_page) + 1) - 1
    body_range = range(body_start or 17, limit + 1)
    body_lines = [(p, l) for p in body_range for l in lines_by_page[p]]

    # 1. 确定叠字
    rep = []
    for p, l in body_lines:
        for w in REPEAT_TYPOS:
            for m in re.finditer(w, l):
                rep.append((p, w, l[max(0, m.start()-18):m.end()+18]))
    if rep:
        examples = "; ".join(f'第{p}页"{word}"' for p, word, _ in rep[:8])
        out.append(issue(
            "error", "typo-repeat", "三、1、3 采用国家正式公布的简化汉字，行文简练可读", rep[0][0],
            f"发现重复字 {len(rep)} 处：{examples}。",
            "逐处删除重复字，并通读全文排查同类录入错误。",
            {"samples": rep[:15]},
        ))

    # 2. 错别字/术语词典
    typos = collections.defaultdict(list)
    for p, l in body_lines:
        for pat, fix, sev, note in TYPO_DICT:
            if pat == "兰利研究中" and "兰利研究中心" in l:
                continue
            if pat in l:
                typos[(pat, fix, sev, note)].append((p, l[max(0, l.find(pat)-18):l.find(pat)+35]))
    for (pat, fix, sev, note), hits in typos.items():
        out.append(issue(
            sev, "typo-word", "四、术语、符号、代号全文统一；采用规范汉字与用词", hits[0][0],
            f"\"{pat}\"共 {len(hits)} 处（第 {fmt_pages([x[0] for x in hits])} 页），{note}；例：\"{hits[0][1][:60]}\"。",
            (f"改为\"{fix}\"并核查全文同类表述。" if fix else "核对原文并改正。"),
            {"samples": hits[:8]},
        ))

    # 3. 中文语境半角标点（排除参考文献）
    half = []
    for p, l in body_lines:
        if ref_start and p >= ref_start:
            continue
        if "...." in l:
            continue
        for m in re.finditer(r"[\u4e00-\u9fff][,;:?!]|[,;:?!][\u4e00-\u9fff]", l):
            half.append((p, m.group(0), l[max(0, m.start()-18):m.end()+18]))
    if half:
        out.append(issue(
            "error", "punct-halfwidth", "三、1、3 标点与术语、符号全文统一", half[0][0],
            f"中文语境使用半角标点 {len(half)} 处（第 {fmt_pages([x[0] for x in half])} 页），如第 {half[0][0]} 页\"{half[0][2][:55]}\"。",
            "将中文语句中的半角逗号、冒号、分号等统一改为全角标点或顿号。",
            {"samples": half[:12]},
        ))

    # 4. 第一人称逐处保留，待 AI 复核后再汇总。
    out.extend(first_person_candidates(lines_by_page, body_start, ref_start, ack_start))

    # 5. 数字与单位紧连
    us = []
    for p, l in body_lines:
        if ref_start and p >= ref_start:
            continue
        for m in UNIT_PAT.finditer(l):
            us.append((p, m.group(0), l[max(0, m.start()-15):m.end()+15]))
    if us:
        out.append(issue(
            "low", "unit-space", "三、8 计量单位：数值与单位符号之间宜留适当空格且全文统一", us[0][0],
            f"数值与单位符号直接相连 {len(us)} 处（{fmt_pages([x[0] for x in us])}），如\"{us[0][1]}\"（\"{us[0][2][:50]}\"）。",
            "建议统一在数值与单位之间留半角空格（如 26 ft/s、2.5 mm），或全文统一采用中文单位。",
            {"count": len(us), "samples": us[:8]},
        ))

    # 6. 中英关键词对应
    abstract_page = next((p for p, ls in lines_by_page.items() if p <= 12 and
                          any(re.match(r"^摘\s*要$", l) for l in ls[:8])), None)
    if abstract_page:
        zh = []
        en = []
        for p in range(abstract_page, min(abstract_page + 4, max(lines_by_page) + 1)):
            for l in lines_by_page[p]:
                m = re.match(r"^关\s*键\s*词[：:]\s*(.*)$", l)
                if m:
                    zh = [x.strip() for x in re.split(r"[，,]", m.group(1)) if x.strip()]
        en_chunk = " ".join(
            l for p in range(abstract_page, min(abstract_page + 3, max(lines_by_page)) + 1)
            for l in lines_by_page[p]
            if re.search(r"[A-Za-z]{3}", l) and not re.match(r"^[ivxIVX\d]+$", l)
        )
        m2 = re.search(r"Key\s*Words?[：:]\s*(.*)", en_chunk, re.I)
        if m2:
            raw = en_chunk[m2.start(1):].strip().rstrip(".")
            en = [x.strip() for x in raw.split(",") if x.strip()]
        if zh and en:
            en_lower = [x.lower() for x in en]
            dup = [x for x, c in collections.Counter(en_lower).items() if c > 1]
            sem_dup = ("crashworthiness" in en_lower and
                       any("crashworthiness" in x and x != "crashworthiness" for x in en_lower))
            if len(zh) != len(en) or dup or sem_dup:
                out.append(issue(
                    "low", "keyword-match", "评审常见要求：中英文关键词须一一对应且不重复", abstract_page,
                    f"中文关键词 {len(zh)} 个、英文关键词 {len(en)} 个"
                    + (f"，英文存在重复词 {dup}" if dup else "")
                    + f"；中文：{'、'.join(zh)}；英文：{', '.join(en)}。",
                    "建议逐条对齐中英文关键词译法，删除语义重复项。",
                ))

    # 7. 缩略词表中文对照列（评审常见要求）
    for p, ls in lines_by_page.items():
        if p > 25 or not any(re.match(r"^缩\s*略\s*词$", l) for l in ls[:6]):
            continue
        if not any("中文" in l or "释义" in l for l in ls[:8]):
            out.append(issue(
                "low", "abbr-table", "评审常见要求：缩略词表宜设中文对照列并带栏目名", p,
                f"第 {p} 页缩略词表仅列\"缩略词/英文全称\"，未提供中文对照或栏目名。",
                "建议增设\"中文对照\"列并统一表格样式，便于读者查阅。",
            ))
        break
    return out


def check_structure_common(lines_by_page, body_start, ref_start):
    out = []
    body = range(body_start or 17, ref_start or max(lines_by_page) + 1)
    # 第三章及以后各章"引言"小节
    intros = []
    for p in body:
        ls = lines_by_page[p]
        for i, l in enumerate(ls):
            if l.strip() in ("引言", "前 言"):
                if any(re.match(r"^第[一二三四五六七八九十]章", x) for x in ls[max(0, i-2):i]):
                    intros.append(p)
    if len(intros) >= 2:
        out.append(issue(
            "low", "chapter-intro", "评审常见要求：后续章节不宜重复设置\"引言\"小节", intros[0],
            f"第 {fmt_pages(intros)} 页在章标题下重复设置\"引言\"小节，共 {len(intros)} 处。",
            "建议后续章节取消独立\"引言\"标题，将必要背景融入首节或章首自然段。",
        ))
    return out


doc_images = collections.Counter()


def body_length_reference(lines_by_page, body_start, ref_start, degree):
    """仅供了解篇幅，不生成问题、建议或工作量结论。"""
    rule = cl.DEGREE_RULES.get(degree)
    if not rule or not body_start or not ref_start or ref_start <= body_start:
        return None
    count = sum(len(CN.findall(line)) for page in range(body_start, ref_start)
                for line in lines_by_page.get(page, []) if len(line.strip()) >= 8)
    return {"estimated_cn_chars": count, "suggested_range": [rule["body_min"], rule["body_max"]]}


def run(pdf_path, school="nuaa", degree="auto"):
    global doc_images
    pages_doc = pymupdf.open(str(pdf_path))
    pages = {i + 1: pages_doc[i].get_text() for i in range(len(pages_doc))}
    lines_by_page = {p: clean_lines(t) for p, t in pages.items()}
    doc_images = collections.Counter({p: len(pages_doc[p - 1].get_images()) for p in pages})
    abstract, body_start, ref_start, ack_start = parse_front_and_body(pages, lines_by_page)
    degree, degree_evidence = cl.detect_degree(pages_doc, degree)
    issues = []
    if school == "nuaa":
        issues += check_cover_and_front(pages, lines_by_page, school)
        issues += check_toc_and_lists(lines_by_page, body_start, ref_start)
        issues += check_note_font(lines_by_page, body_start, ref_start, pages_doc)
        issues += check_references(lines_by_page, body_start, ref_start, ack_start)
        issues += check_text_issues(lines_by_page, body_start, ref_start, ack_start)
        issues += check_structure_common(lines_by_page, body_start, ref_start)
    order = {"error": 0, "low": 1, "review": 2}
    issues.sort(key=lambda x: (order[x["severity"]], x["page"] or 0, x["rule"]))
    c = collections.Counter(x["severity"] for x in issues)
    return {
        "pdf": str(pdf_path),
        "pages": len(pages),
        "school": school,
        "degree": degree,
        "degree_evidence": degree_evidence,
        "body_length_reference": body_length_reference(lines_by_page, body_start, ref_start, degree),
        "boundaries": {
            "abstract_page": abstract, "body_start": body_start,
            "ref_start": ref_start, "ack_start": ack_start,
        },
        "summary": {"error": c["error"], "low": c["low"], "review": c["review"]},
        "issues": issues,
    }


def to_markdown(result):
    lines = [
        f"# 全文交叉与文字层核查报告：{Path(result['pdf']).name}",
        "",
        f"页数：{result['pages']} ｜ 基准：{result['school'].upper()} ｜ "
        f"学位层次：{result['degree']}（{result.get('degree_evidence', '')}） ｜ "
        f"确定问题 {result['summary']['error']} / 常见建议 {result['summary']['low']} / "
        f"待人工复核 {result['summary']['review']}",
        "",
    ]
    length = result.get("body_length_reference")
    if length:
        low, high = length["suggested_range"]
        lines.extend([f"正文汉字估计数 {length['estimated_cn_chars']}，参考篇幅 {low // 10000}～{high // 10000} 万字。"
                      "仅供参考，不计入问题，也不用于判断工作量。", ""])
    for sev, title in [("error", "确定问题（学校明确要求）"),
                       ("low", "常见要求与呈现建议"),
                       ("review", "待人工复核")]:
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
    ap = argparse.ArgumentParser(description="博士/硕士学位论文全文交叉与文字层核查")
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
