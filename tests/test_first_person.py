"""正文第一人称的候选、语义复核及最终评阅书校验。"""
import unittest

from test_degree import content, draft, review
from review_first_person import resolve


def candidates(lines):
    issues = content.check_text_issues(lines, 1, None, None)
    return [item for item in issues if item["rule"] == "first-person"]


def record(item, role, reason):
    return {"id": item["evidence"]["id"], "role": role, "reason": reason}


class FirstPersonTests(unittest.TestCase):
    def test_positions_and_exclusions(self):
        items = candidates({1: ["我国、我校、我院与自我修复。自", "我评价。我", "们提出，我验证，本人确认。"]})
        self.assertEqual([x["evidence"]["word"] for x in items], ["我们", "我", "本人"])
        self.assertEqual(len({x["evidence"]["id"] for x in items}), 3)
        for item in items:
            self.assertEqual(item["severity"], "review")
            self.assertNotIn("改为", item["suggestion"])
            ev = item["evidence"]
            self.assertIn("⟦" + ev["word"] + "⟧", ev["context"])

    def test_boundaries(self):
        pages = {1: ["承 诺 书", "本人声明"], 2: ["我认为"], 3: ["致 谢", "我要感谢"],
                 4: ["我的导师"], 5: ["参考文献", "本人"]}
        self.assertEqual([x["page"] for x in candidates(pages)], [2])
        pages[3] = ["我要感谢"]
        items = content.first_person_candidates(pages, 2, 5, 3)
        self.assertEqual([x["page"] for x in items], [2])

    def test_distinguish_speakers_and_count_only_confirmed(self):
        items = candidates({1: ["我记录了受访者的回答‘我同意’。经受访者本人确认。"],
                            2: ["我还验证了结果。", "我……"]})
        decisions = [record(x, role, reason) for x, (role, reason) in zip(items, [
            ("author", "描述研究记录"), ("quoted", "受访者原话"), ("other", "指受访者"),
            ("author", "论文撰写者验证结果"), ("uncertain", "语句残缺"),
        ])]
        result = resolve({"issues": items}, decisions[::-1])
        self.assertEqual(result["reviewed"], 5)
        self.assertEqual(result["uncertain"], [items[-1]["evidence"]["id"]])
        note, = result["confirmed"]
        self.assertEqual(note["pages"], [1, 2])
        self.assertEqual(note["ids"], [items[i]["evidence"]["id"] for i in (0, 3)])
        self.assertIn("共 2 处", note["text"])
        self.assertNotIn("我同意", note["text"])
        self.assertIn("建议将“我”改为“本文”", note["text"])

    def test_invalid_records(self):
        items = candidates({1: ["我们提出了一种方法。"]})
        r = record(items[0], "author", "自述研究方法")
        for records in ([], [r, r], [dict(r, id="unknown")], [dict(r, role="yes")],
                        [dict(r, reason=" ")], {}, [None]):
            with self.assertRaises(ValueError):
                resolve({"issues": items}, records)
        with self.assertRaises(ValueError):
            resolve({"issues": items * 2}, [r])
        with self.assertRaises(ValueError):
            resolve({"issues": [{"rule": "first-person", "severity": "low"}]}, [])
        self.assertEqual(resolve({"issues": []}, [])["confirmed"], [])

    def test_final_review(self):
        for degree in review.TITLES:
            for word in ("我", "我们", "本人"):
                item, = candidates({1: [word + "提出新方法。"]})
                result = resolve({"issues": [item], "degree": degree},
                                 [record(item, "author", "作者提出方法")])
                note = result["confirmed"][0]["text"]
                self.assertIn(f"建议将“{word}”改为“本文”", note)

                def check(text, evidence=result, section=review.COMMON_SUBCAT):
                    doc = draft(degree).replace(section + "\n无", section + "\n1. " + text)
                    return review.validate(doc, degree=degree, person_review=evidence)["ok"]

                self.assertTrue(check(note))
                self.assertFalse(check(note, None))
                self.assertFalse(check(note, section=review.ACADEMIC_SUBCAT))
                self.assertFalse(check(note + "\n2. " + note))
                self.assertFalse(check("无"))
                self.assertTrue(check("请核对作者签名。", None))
                self.assertTrue(check("建议补充第一人称视角下的实验。", None))
                self.assertFalse(check(f"建议用“作者”替换“{word}”。", None))
                for target in ("“作者”", "“本文/作者”", "“本文”或“作者”", "“本文”"):
                    self.assertFalse(check(f"建议将“{word}”改为{target}。", None))
                    self.assertFalse(check(item["observation"] + f"建议改为{target}。", None))
