"""Validate the host AI's per-occurrence decisions and format confirmed findings."""

import argparse
import json
from pathlib import Path


def resolve(layout, decisions):
    if not isinstance(layout, dict) or not isinstance(layout.get("issues"), list):
        raise ValueError("须提供 check_layout.py 生成的完整 JSON 报告。")
    candidates = {}
    for item in layout["issues"]:
        if item["rule"] != "references-format":
            continue
        evidence = item.get("evidence", {})
        cid = evidence.get("id")
        if not cid or cid in candidates or item["severity"] != "review":
            raise ValueError("候选编号缺失或重复，请重新运行 check_layout.py。")
        candidates[cid] = item

    if not isinstance(decisions, list):
        raise ValueError("复核记录必须是 JSON 数组。")
    reviewed = {}
    for record in decisions:
        if not isinstance(record, dict):
            raise ValueError("复核记录须逐条填写。")
        cid = record.get("id")
        if cid not in candidates or cid in reviewed:
            raise ValueError(f"复核编号未知或重复：{cid}")
        role, visual = record.get("role"), record.get("visual")
        if role not in ("inline", "source", "other", "uncertain"):
            raise ValueError(f"{cid} 请判定编号的语义作用。")
        if visual not in ("plain", "superscript", "uncertain", "skip"):
            raise ValueError(f"{cid} 缺少有效的原页核对结果。")
        if role == "source" and visual == "skip":
            raise ValueError(f"{cid} 出处引注须查看原页，无法确认时填 uncertain。")
        if not isinstance(record.get("reason"), str) or not record["reason"].strip():
            raise ValueError(f"{cid} 请简述判断依据。")
        reviewed[cid] = record
    missing = [cid for cid in candidates if cid not in reviewed]
    if missing:
        raise ValueError("尚未逐条复核：" + "、".join(missing))

    confirmed, uncertain = [], []
    for cid, item in candidates.items():
        record = reviewed[cid]
        if record["role"] == "uncertain" or (
                record["role"] == "source" and record["visual"] == "uncertain"):
            uncertain.append(cid)
        if record["role"] != "source" or record["visual"] != "plain":
            continue
        ev = item["evidence"]
        sizes = "、".join(dict.fromkeys(str(m["size_pt"]) for m in ev["measurements"]))
        left = ev["context"].partition("⟦" + ev["citation"] + "⟧")[0]
        excerpt = ("…" if len(left) > 24 else "") + left[-24:] + ev["citation"]
        confirmed.append({
            "id": cid, "page": item["page"], "citation": ev["citation"],
            "context": ev["context"], "reason": record["reason"],
            "text": (f"【引用上标】PDF 第 {item['page']} 页“{excerpt}”末尾的序号"
                     f"仅标注出处，原页显示为平排（编号 {sizes} pt，正文 {ev['body_size_pt']} pt）。"
                     "按南航撰写要求三、7，建议将该处序号改为上标。"),
        })
    return {"reviewed": len(reviewed), "confirmed": confirmed, "uncertain": uncertain}


def read_review(layout_path, decisions_path=None):
    layout = json.loads(Path(layout_path).read_text(encoding="utf-8-sig"))
    data = json.loads(Path(decisions_path).read_text(encoding="utf-8-sig")) if decisions_path else []
    result = resolve(layout, data)
    result["degree"] = layout.get("degree", "unknown")
    for issue in layout["issues"]:
        if issue["rule"] == "abstract-length" and issue["severity"] == "low":
            result["abstract_cn_chars"] = issue["evidence"]["cn_chars"]
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="核对 AI 引文复核记录，列出可写入评阅书的意见")
    parser.add_argument("layout")
    parser.add_argument("decisions", nargs="?")
    args = parser.parse_args()
    try:
        print(json.dumps(read_review(args.layout, args.decisions), ensure_ascii=False, indent=2))
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.error(str(exc))
