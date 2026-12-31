"""Internal triggers and wording for Chinese abstract advice, independent of school policy."""


def abstract_advice(degree, count):
    if not count or degree not in ("phd", "master"):
        return None
    low, high = (800, 1100) if degree == "phd" else (400, 1000)
    if low <= count <= high:
        return None
    short = count < low
    description = "过短" if short else "偏长"
    if degree == "phd":
        action = "建议扩充至 800 字以上。" if short else "建议缩短至 1000 字以内。"
    else:
        action = "建议适当扩充。" if short else "建议适当缩短。"
    return f"中文摘要正文共 {count} 个汉字，篇幅{description}。", action
