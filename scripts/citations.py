"""正文引文解析。引用关系和上标检查共用同一套括号、分隔符和范围规则。"""

import re


_NUM = r"[1-9１-９]\d{0,4}"
_DASH = r"[-‐‑‒–—−－~～至]"
_SEP = r"[,，、;；]"
_ITEM = rf"{_NUM}(?:\s*{_DASH}\s*{_NUM})?"
_GROUP = rf"[\[［【]\s*{_ITEM}(?:\s*{_SEP}\s*{_ITEM})*\s*[\]］】]"
_CITATION = re.compile(_GROUP)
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
