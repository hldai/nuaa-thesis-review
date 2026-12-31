#!/usr/bin/env python3
"""Validate a doctoral or master's thesis review draft before exporting to DOCX.

Usage:
    python validate_review.py draft.md --layout layout.json --decisions decisions.json
    cat draft.md | python validate_review.py --degree master

Checks:
    1. All four metadata fields are present and filled, and no student-ID field
       or bracketed fill-in instructions remain.
    2. The commentary has 150–500 Han characters and avoids common
       degree-standard, defense and degree-award verdicts.
    3. The weaknesses section is filled, split into the two required subsections
       (NUAA writing requirements vs. other common reviewer expectations),
       includes the NUAA writing-requirements download link under subsection (一),
       and contains format-error items in the school-requirements subsection.
    4. Only academic suggestions count toward the eight-item limit.
"""

import argparse
import json
import re
import sys
from pathlib import Path

from review_citations import read_review
from review_first_person import read_first_person
from abstract_length import abstract_advice

FIELDS = ["姓名", "学科专业", "研究方向", "论文题目"]
TITLES = {"phd": "博士学位论文AI评阅书", "master": "硕士学位论文AI评阅书"}
COMMENTARY_HEAD = "对论文的学术评语"
WEAKNESS_HEAD = "论文的不足之处及建议"
SCHOOL_HEAD = "（一）根据南航学位论文撰写要求存在的问题"
COMMON_HEAD = "（二）其他常见要求与学术改进建议"
NUAA_LINK = "https://www.graduate.nuaa.edu.cn/2011/0831/c2122a53807/page.htm"
NUAA_LINK_TITLE = "《南京航空航天大学研究生学位论文、实践成果撰写要求》"
COMMON_SUBCAT = "常见格式与呈现要求"
ACADEMIC_SUBCAT = "学术与内容建议"
RECOMMENDED_ITEMS = 5
MAX_ITEMS = 8
ITEM_MIN_CHARS, ITEM_MAX_CHARS = 50, 200
ITEM_MARKER = re.compile(
    r"^(?:[（(][0-9一二三四五六七八九十]+[）)]|[0-9一二三四五六七八九十]+[、.．）)]"
    r"|[①-⑳]|[-*+•]\s+)\s*"
)
NO_SCHOOL_ISSUE = "未发现明显违反学校明确要求的问题"
FORMAT_MARKERS = [
    "【", "页码", "第", "章", "格式", "字体", "字号", "行距", "页边距", "页眉", "页脚",
    "目录", "封面", "摘要", "关键词", "参考文献", "图表", "图 ", "表 ", "公式",
    "编号", "标点", "著录", "缩进", "对齐", "签名", "声明", "附录", "致谢",
]

CN_CHAR = re.compile(r"[\u4e00-\u9fff]")
MIN_COMMENTARY = 150
MAX_COMMENTARY = 500
WORD_COUNT = r"(\d+)\s*(?:个)?(?:汉字|中文字符|字(?!节))"
ABSTRACT_SIZE = re.compile(
    r"(?<!英文)摘要[^。；\n]{0,45}?(?:篇幅|长度|字数|偏长|过长|较短|过短|偏短|" + WORD_COUNT + r")"
)


def check_abstract_note(line, degree, measured_count):
    if re.search(r"校规|学校要求|按规定|规定区间|不符合规定|违反|撰写要求|\d\s*[~～—至-]\s*\d+\s*字", line):
        return "中文摘要篇幅只作建议，请删除校规或字数区间。"
    counts = [int(n) for n in re.findall(WORD_COUNT, line)]
    if not counts or not re.search(WORD_COUNT, line.split("建议", 1)[0]):
        return "请先写明中文摘要正文当前的汉字数，再给出修改建议。"
    if measured_count is not None and counts[0] != measured_count:
        return "中文摘要现有字数与版面报告不一致，请核对原文和计数。"
    advice = abstract_advice(degree, counts[0])
    if not advice:
        return "学位或摘要长度未确认，或当前篇幅无需提示，请核对。"
    observation, action = advice
    short = "篇幅较短" in observation
    direction = r"篇幅较短.*?(?:扩充|充实|补充|增加)" if short else r"(?:偏长|过长).*?(?:缩短|精简|压缩|删减)"
    targets = re.findall(WORD_COUNT, action)
    if [str(n) for n in counts[1:]] != targets or not re.search(direction, line):
        return "请核对中文摘要字数和修改方向：" + observation + action
    if degree == "phd" and not re.search(r"字\s*以上" if short else r"字\s*以内", line):
        return "请明确博士摘要的修改目标：" + action
    return None


IGNORED_PAGE_STYLE = re.compile(
    r"页码(?:体系|位置|编排方式|大小写|起编方式)"
    r"|(?:前置部分|页码|页脚)[^。；\n]{0,30}(?:罗马数字|罗马字|左下角|右下角|左下区域|右下区域)"
    r"|(?:大写|小写)罗马数字页码"
)

# Limit matches to the commentary. Dates and signatures in the format
# checklist may legitimately mention a defense.
VERDICT = re.compile(
    r"(?:达到|达到了|符合|满足|具备|体现出|未达|不及|低于|相当于|超过)"
    r"[^。！？；，]{0,10}(?:博士|硕士|学位论文)[^。！？；，]{0,12}(?:水平|要求|标准|条件)"
    r"|(?:博士|硕士|学位论文)(?:学位)?(?:论文)?(?:的)?(?:学术)?(?:水平|质量)?"
    r"(?:已|尚未|未|不|基本)*(?:达标|达到要求|符合要求|合格)"
    r"|(?:同意|建议|准予|允许|推荐|批准|通过|参加|提交|组织|安排|进行|进入|举行|"
    r"可以|可予|可|应予|暂缓|推迟|修改后|具备|符合|满足|达到)"
    r"[^。！？；，]{0,18}答辩(?!前|后)"
    r"|答辩(?:资格|条件|要求|标准|申请|获准|通过)"
    r"|(?:授予|授与|获得|取得|授给)[^。！？；，]{0,12}学位(?!论文)"
    r"|学位授予(?:条件|标准|要求|资格)"
)


def extract_section(text: str, start_marker: str, end_marker: str) -> str:
    start = text.find(start_marker)
    if start < 0:
        return ""
    body_start = start + len(start_marker)
    end = text.find(end_marker, body_start)
    return text[body_start:end if end >= 0 else len(text)]


def academic_lengths(common_part, errors, warnings):
    """Each suggestion is a separate paragraph in the draft template."""
    lines = []
    for line in common_part.splitlines():
        line = line.strip().lstrip("#").strip().replace("**", "")
        if line and line != "---":
            lines.append(ITEM_MARKER.sub("", line, count=1).strip())
    heads = [i for i, line in enumerate(lines)
             if line.rstrip("：: ") == ACADEMIC_SUBCAT or
             re.fullmatch(ACADEMIC_SUBCAT + r"[：:]\s*无[。.]?", line)]
    if len(heads) != 1:
        errors.append("分区（二）须单列一个“学术与内容建议”小标题，无建议时在标题下写“无”。")
        return []
    index = heads[0]
    if any(line.rstrip("：: ") == COMMON_SUBCAT for line in lines[index+1:]):
        errors.append("请将“学术与内容建议”放在“常见格式与呈现要求”之后。")
        return []
    items = lines[index+1:]
    if "无" in lines[index]:
        items.insert(0, "无")
    if not items or any(not item for item in items):
        errors.append("学术与内容建议缺少正文，无建议时请写“无”。")
        return []
    if any(item.rstrip("。.") == "无" for item in items):
        if len(items) != 1:
            errors.append("学术与内容建议不能同时填写“无”和具体条目。")
        return []
    lengths = [len(CN_CHAR.findall(item)) for item in items]
    if len(items) > MAX_ITEMS:
        errors.append(f"学术与内容建议共 {len(items)} 条，最多 {MAX_ITEMS} 条，请合并同类问题并择要保留。")
    elif len(items) > RECOMMENDED_ITEMS:
        warnings.append(f"学术与内容建议共 {len(items)} 条，推荐 1～{RECOMMENDED_ITEMS} 条，请核对是否重复。")
    for i, n in enumerate(lengths, 1):
        if not ITEM_MIN_CHARS <= n <= ITEM_MAX_CHARS:
            warnings.append(f"学术与内容建议第 {i} 条共 {n} 个汉字，建议 {ITEM_MIN_CHARS}～{ITEM_MAX_CHARS} 个汉字。")
    return lengths


def check_first_person(weakness, review, errors):
    common = extract_section(weakness, COMMON_HEAD, "\x00")
    formats = extract_section(common, COMMON_SUBCAT, ACADEMIC_SUBCAT)
    for finding in (review or {}).get("confirmed", []):
        note = finding["text"]
        if note not in formats or weakness.count(note) != 1:
            errors.append(f"请在“常见格式与呈现要求”中原样列出一次已确认的“{finding['word']}”建议。")
        weakness = weakness.replace(note, "", 1)
    if re.search(r"行文人称|第一人称(?:代词|表述|措辞|写法|语气|[“‘「\"'])"
                 r"|(?:第一人称|我们|本人|(?<!自)我(?![国校院方军省市县]))"
                 r"[^\n；]{0,120}?(?:改为|改成|换为|换成|建议使用|建议用)\s*[“‘「\"']?(?:本文|作者)"
                 r"|(?:本文|作者)[”’」\"']?\s*(?:替换|代替|取代)\s*[“‘「\"']?(?:我们|本人|我)",
                 weakness):
        errors.append("第一人称建议仅采用 review_first_person.py 确认的条目，改为“本文”。")


def validate(text: str, citation_review=None, degree=None, person_review=None) -> dict:
    errors = []
    warnings = []

    measured = (citation_review or {}).get("degree")
    if degree and measured and degree != measured:
        errors.append("指定学位与版面报告不一致，请按已确认的学位重新运行两份核查脚本。")
    degree = degree or measured
    if person_review and person_review.get("degree") not in (None, degree):
        errors.append("全文核查报告的学位与评阅书不一致，请按已确认的学位重新检查。")
    title = TITLES.get(degree)
    first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    if not title:
        errors.append("学位层次尚未确定。若用户未指定，请询问“这篇论文是博士论文还是硕士论文？”")
    elif first_line.lstrip("# ").strip("* ") != title:
        errors.append(f"草稿首行标题应为“{title}”。")

    name = ""
    for field in FIELDS:
        pattern = re.compile(rf"^{re.escape(field)}[^\S\n]*[：:][^\S\n]*(\S.*)$", re.MULTILINE)
        match = pattern.search(text)
        if not match or not match.group(1).strip() or "【填写】" in match.group(1):
            errors.append(f"字段缺失或未填写：{field}")
        elif field == "姓名":
            name = match.group(1).strip()

    if re.search(r"^学号\s*[：:]", text, re.MULTILINE):
        errors.append("评阅书不应包含学号字段")
    for bracketed in ("（请对论文的学术水平", "（明确指出论文中存在的问题和不足之处"):
        if bracketed in text:
            errors.append(f"评阅书不应保留括号内填写说明：{bracketed}")

    if COMMENTARY_HEAD not in text:
        errors.append(f"缺少章节：{COMMENTARY_HEAD}")
    if WEAKNESS_HEAD not in text:
        errors.append(f"缺少章节：{WEAKNESS_HEAD}")

    commentary = extract_section(text, COMMENTARY_HEAD, WEAKNESS_HEAD)
    weakness = extract_section(text, WEAKNESS_HEAD, "\x00")
    lengths = []

    if re.search(r"论文编号|封面.{0,12}学生类别(?:码|标识)", weakness):
        errors.append("请删除封面论文编号相关意见。")
    check_first_person(weakness, person_review, errors)
    if IGNORED_PAGE_STYLE.search(weakness):
        errors.append("请删除页码体系、位置相关意见，保留目录和清单与正文的对应检查。")

    # 只接受经逐处复核的引注意见，防止同号不同位置被合并或扩大为全篇要求。
    remaining = weakness
    for finding in (citation_review or {}).get("confirmed", []):
        if finding["text"] not in extract_section(weakness, SCHOOL_HEAD, COMMON_HEAD):
            errors.append(f"分区（一）缺少已复核的引用上标意见：{finding['id']}")
        remaining = remaining.replace(finding["text"], "", 1)
    if any("上标" in line and re.search(r"引用|文献|引注|出处|[\[［【]\s*\d", line)
           for line in remaining.splitlines()):
        errors.append("存在未经确认的引用上标意见，请仅采用 review_citations.py 输出的确认条目。")

    count = len(CN_CHAR.findall(commentary))
    if not MIN_COMMENTARY <= count <= MAX_COMMENTARY:
        errors.append(f"学术评语共 {count} 个汉字，要求 {MIN_COMMENTARY}～{MAX_COMMENTARY} 个汉字")
    else:
        warnings.append(f"学术评语中文字符数：{count}")
    verdict = VERDICT.search(re.sub(r"[\s*_]+", "", commentary))
    if verdict:
        errors.append(
            f"学术评语含资格判断或答辩意见（“{verdict.group()}”），"
            "请删除相关表述，以研究贡献、论证质量或写作评价收尾。"
        )

    if not weakness.strip() or "【此处填写" in weakness:
        errors.append("论文的不足之处及建议未填写")
    else:
        if SCHOOL_HEAD not in weakness:
            errors.append(f"缺少分区标题：{SCHOOL_HEAD}")
        if COMMON_HEAD not in weakness:
            errors.append(f"缺少分区标题：{COMMON_HEAD}")
        school_part = extract_section(weakness, SCHOOL_HEAD, COMMON_HEAD)
        common_part = extract_section(weakness, COMMON_HEAD, "\x00")
        format_part = extract_section(common_part, COMMON_SUBCAT, ACADEMIC_SUBCAT)
        for line in weakness.splitlines():
            if not ABSTRACT_SIZE.search(line):
                continue
            if line not in format_part:
                errors.append("中文摘要篇幅仅作一般建议，请移至“常见格式与呈现要求”。")
            error = check_abstract_note(line, degree, (citation_review or {}).get("abstract_cn_chars"))
            if error:
                errors.append(error)
        if SCHOOL_HEAD in weakness and COMMON_HEAD in weakness:
            if NUAA_LINK not in school_part or NUAA_LINK_TITLE not in school_part:
                errors.append("分区（一）缺少《南京航空航天大学研究生学位论文、实践成果撰写要求》下载链接")
            if COMMON_SUBCAT not in common_part:
                errors.append(f"分区（二）缺少小类标题：{COMMON_SUBCAT}")
            lengths = academic_lengths(common_part, errors, warnings)
            if not school_part.strip():
                errors.append("学校明确要求分区未填写（无问题时应如实写明）")
            elif NO_SCHOOL_ISSUE not in school_part:
                has_marker = any(marker in school_part for marker in FORMAT_MARKERS)
                if not has_marker:
                    errors.append("学校明确要求分区中未发现格式错误相关内容")
            if not common_part.strip():
                errors.append("其他常见要求分区未填写（无问题时应如实写明'无'）")
        if not re.search(r"\d", weakness):
            warnings.append("不足之处及建议中未发现页码或编号，建议补充定位信息")

    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "commentary_cn_chars": count,
        "academic_suggestions": {"count": len(lengths), "cn_chars": lengths},
        "title": title,
        "filename": f"{title}_{name}.docx" if not errors else None,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="校验评阅书、引文和第一人称复核结果")
    parser.add_argument("draft", nargs="?")
    parser.add_argument("--degree", choices=list(TITLES), help="已确认的学位，默认使用版面核查报告")
    parser.add_argument("--layout", help="版面核查 JSON 报告")
    parser.add_argument("--decisions", help="AI 逐处复核引文的 JSON 数组")
    parser.add_argument("--content", help="全文核查 JSON 报告")
    parser.add_argument("--person-decisions", help="AI 逐处复核第一人称的 JSON 数组")
    args = parser.parse_args()
    if args.decisions and not args.layout:
        parser.error("--decisions 必须配合 --layout 使用")
    if args.person_decisions and not args.content:
        parser.error("--person-decisions 必须配合 --content 使用")
    try:
        text = Path(args.draft).read_text(encoding="utf-8-sig") if args.draft else sys.stdin.read()
        review = read_review(args.layout, args.decisions) if args.layout else None
        persons = read_first_person(args.content, args.person_decisions) if args.content else None
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    result = validate(text, review, args.degree, persons)
    if not args.content:
        result["warnings"].append("未提供 --content，无法核对第一人称候选是否均已复核。")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
