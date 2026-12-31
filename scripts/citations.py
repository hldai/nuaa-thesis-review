"""正文引文解析。引用关系和上标检查共用同一套括号、分隔符和范围规则。"""

import re


_NUM = r"[1-9１-９]\d{0,4}"
_DASH = r"[-‐‑‒–—−－~～至]"
_SEP = r"[,，、;；]"
_ITEM = rf"{_NUM}(?:\s*{_DASH}\s*{_NUM})?"
_GROUP = rf"[\[［【]\s*{_ITEM}(?:\s*{_SEP}\s*{_ITEM})*\s*[\]］】]"
_CITATION = re.compile(_GROUP)
_INLINE_PREFIX = re.compile(
    r"(?:文献|文中|参见|详见|参阅|见|参考|引自|摘自|出自|依据|根据|按照|如|"
    r"对照|源自|来自|参考资料|来源|Refs?\.?|References?)[:：]?$", re.I
)
_INLINE_PREDICATE = re.compile(
    r"^(?:中(?:的|所|给出|提出|指出|采用)|所(?:示|述|提|用)|给出|提出|指出|表明|"
    r"报道|证明|研究了|采用|认为|发现|讨论|介绍|阐述|提供|分析|展示|建议)"
)
_INTERVAL = re.compile(r"(?:区间|范围|取值|定义域|值域|坐标|矩阵|向量|下标|∈|=|＝)[:：为在是]*$")


def citations(text):
    """产出 (起点, 终点, 按原顺序展开的编号)。排除参数区间和异常范围。"""
    for match in _CITATION.finditer(text):
        start, end = match.span()
        before = re.sub(r"\s+", "", text[max(0, start - 20):start])
        if (re.search(_SEP, match.group()) and
                (_INTERVAL.search(before) or text[end:end + 4].lstrip().startswith(("之间", "区间")))):
            continue
        numbers = []
        for item in re.split(_SEP, match.group()[1:-1]):
            bounds = [int(n) for n in re.split(_DASH, item)]
            first, last = bounds[0], bounds[-1]
            if last < first or last - first > 1000:
                break
            numbers.extend(range(first, last + 1))
        else:
            yield start, end, numbers


def is_inline(prefix, suffix):
    """仅影响上标检查。句内引文仍须参与文后对应和首次出现顺序检查。"""
    prefix = re.sub(r"\s+", "", prefix)
    suffix = re.sub(r"\s+", "", suffix)
    if _INLINE_PREFIX.search(prefix):
        return True
    # 句首作主语，如“[12]指出……”。“已有研究[12]指出”仍属普通引注。
    return (not prefix or prefix[-1] in "。！？；：，、（(") and bool(_INLINE_PREDICATE.match(suffix))
