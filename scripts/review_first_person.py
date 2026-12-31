"""核对当前 AI 对正文人称的逐处判断，按原词汇总已确认的写作建议。"""

import argparse
import json
import re
from pathlib import Path


def resolve(content, decisions):
    if not isinstance(content, dict) or not isinstance(content.get("issues"), list):
        raise ValueError("须提供 check_content.py 的 JSON 报告。")
    candidates = {}
    for item in content["issues"]:
        if item["rule"] != "first-person":
            continue
        ev = item.get("evidence", {})
        cid = ev.get("id")
        if (item["severity"] != "review" or not cid or cid in candidates
                or ev.get("word") not in ("我", "我们", "本人")
                or f"⟦{ev['word']}⟧" not in ev.get("context", "")):
            raise ValueError("第一人称候选缺失、重复或版本过旧，请重新运行 check_content.py。")
        candidates[cid] = item

    if not isinstance(decisions, list):
        raise ValueError("第一人称复核记录必须是 JSON 数组。")
    reviewed = {}
    for record in decisions:
        if not isinstance(record, dict):
            raise ValueError("请逐条填写第一人称复核记录。")
        cid = record.get("id")
        if cid not in candidates or cid in reviewed:
            raise ValueError(f"第一人称复核编号未知或重复：{cid}")
        if record.get("role") not in ("author", "quoted", "other", "uncertain"):
            raise ValueError(f"{cid} 请判断说话者及语境。")
        if not isinstance(record.get("reason"), str) or not record["reason"].strip():
            raise ValueError(f"{cid} 请简述判断依据。")
        reviewed[cid] = record
    missing = [cid for cid in candidates if cid not in reviewed]
    if missing:
        raise ValueError("第一人称尚未逐处复核：" + "、".join(missing))

    groups, uncertain = {}, []
    for cid, item in candidates.items():
        role = reviewed[cid]["role"]
        if role == "uncertain":
            uncertain.append(cid)
        if role == "author":
            groups.setdefault(item["evidence"]["word"], []).append(cid)

    confirmed = []
    for word, ids in groups.items():
        pages = sorted({candidates[cid]["page"] for cid in ids})
        where = "第 " + "、".join(map(str, pages[:10])) + " 页"
        if len(pages) > 10:
            where += f"等共 {len(pages)} 页"
        context = candidates[ids[0]]["evidence"]["context"]
        rest = context.partition(f"⟦{word}⟧")[2]
        suffix = re.split(r"""[。！？；，、：“”‘’「」"']""", rest, maxsplit=1)[0]
        example = word + suffix[:32] + ("…" if len(suffix) > 32 else "")
        confirmed.append({
            "word": word, "ids": ids, "pages": pages,
            "text": (f"【行文人称】PDF {where}正文共 {len(ids)} 处使用第一人称“{word}”，"
                     f"如“{example}”。建议将“{word}”改为“本文”，必要时调整句式。"),
        })
    return {"degree": content.get("degree"), "reviewed": len(reviewed),
            "confirmed": confirmed, "uncertain": uncertain}


def read_first_person(content_path, decisions_path=None):
    content = json.loads(Path(content_path).read_text(encoding="utf-8-sig"))
    if not isinstance(content, dict) or "ack_start" not in content.get("boundaries", {}):
        raise ValueError("请使用 check_content.py 生成的全文核查报告。")
    records = json.loads(Path(decisions_path).read_text(encoding="utf-8-sig")) if decisions_path else []
    return resolve(content, records)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="核对 AI 第一人称复核记录，汇总正文行文建议")
    parser.add_argument("content")
    parser.add_argument("decisions", nargs="?")
    args = parser.parse_args()
    try:
        print(json.dumps(read_first_person(args.content, args.decisions), ensure_ascii=False, indent=2))
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.error(str(exc))
