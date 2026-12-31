"""Regression checks for PDF screening and AI decision handling."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from check_layout import check_citations
from review_citations import resolve
from validate_review import validate, SCHOOL_HEAD, COMMON_HEAD, WEAKNESS_HEAD


def line(y, *chunks):
    spans = []
    for i, (text, size) in enumerate(chunks):
        spans.append({"text": text, "size": size, "bbox": (10*i, y, 10*i+8, y+size)})
    return {"text": "".join(s["text"] for s in spans), "baseline": y+10, "spans": spans}


class CitationTest(unittest.TestCase):
    def setUp(self):
        lines = [line(90, ("这种现象十分常见[18]。在[13]的基础上改进。", 10.5)),
                 line(110, ("已验证[113]，数据见参考文献[113]。参见[3,", 10.5)),
                 line(130, ("4-6]。另有研究支持", 10.5), ("[17]", 6.96)),
                 line(150, ("另一处有待确认", 10.5), ("[12]", 9))]
        self.layout = {"issues": check_citations({3: lines}, 10.5, 3, None)}
        self.evidence = [x["evidence"] for x in self.layout["issues"]]
        # AI decisions are fixtures, not a keyword classifier.
        judgments = [
            ("source", "plain", "常见是谓语，编号提供出处，原图平排"),
            ("inline", "skip", "介词宾语"),
            ("source", "plain", "第一处为论断标注来源，原图平排"),
            ("inline", "skip", "第二处指明数据位置"),
            ("inline", "skip", "参见的对象"),
            ("source", "uncertain", "图像无法确认基线"),
        ]
        self.records = [dict(id=e["id"], role=r, visual=v, reason=why)
                        for e, (r, v, why) in zip(self.evidence, judgments)]

    def test_screening(self):
        self.assertTrue(all(x["severity"] == "review" for x in self.layout["issues"]))
        self.assertEqual([e["citation"] for e in self.evidence],
                         ["[18]", "[13]", "[113]", "[113]", "[3,4-6]", "[12]"])
        self.assertIn("已验证⟦[113]⟧", self.evidence[2]["context"])
        self.assertIn("文献⟦[113]⟧", self.evidence[3]["context"])
        self.assertEqual(self.evidence[4]["numbers"], [3, 4, 5, 6])
        self.assertEqual(len(self.evidence[4]["measurements"]), 2)

    def test_confirmed_only(self):
        result = resolve(self.layout, self.records[::-1])
        self.assertEqual([x["citation"] for x in result["confirmed"]], ["[18]", "[113]"])
        self.assertEqual(result["uncertain"], [self.records[-1]["id"]])
        self.records[0]["visual"] = "superscript"
        self.records[1]["role"] = "other"
        self.assertEqual(len(resolve(self.layout, self.records)["confirmed"]), 1)
        self.assertEqual(resolve({"issues": []}, [])["confirmed"], [])

    def test_incomplete_or_inconsistent(self):
        for records in [self.records[:-1], self.records + self.records[:1],
                        [dict(self.records[0], id="unknown")] + self.records[1:],
                        [dict(self.records[0], visual="skip")] + self.records[1:],
                        [dict(self.records[0], reason="")] + self.records[1:]]:
            with self.assertRaises(ValueError):
                resolve(self.layout, records)

    def test_draft_rejects_unreviewed_advice(self):
        result = resolve(self.layout, self.records)
        text = "\n".join([WEAKNESS_HEAD, SCHOOL_HEAD] +
                         [item["text"] for item in result["confirmed"]] + [COMMON_HEAD])
        def citation_errors(draft):
            return [e for e in validate(draft, result)["errors"] if "上标" in e]
        self.assertFalse(citation_errors(text))
        self.assertTrue(citation_errors(text + "\n所有文献编号均应使用上标。"))
        self.assertTrue(citation_errors(text.replace("[18]", "[13]")))


if __name__ == "__main__":
    unittest.main()
