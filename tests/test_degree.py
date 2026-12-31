"""Degree selection, shared review policy and output checks."""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_layout as layout
import check_content as content
import validate_review as review


def identify(text, requested="auto"):
    page = SimpleNamespace(get_text=lambda: text)
    return layout.detect_degree([page], requested)[0]


def draft(degree):
    return "\n".join([
        "# " + review.TITLES[degree], "姓名：张三", "学科专业：机械工程",
        "研究方向：结构设计", "论文题目：结构优化", review.COMMENTARY_HEAD,
        "评语" * 90, review.WEAKNESS_HEAD, review.SCHOOL_HEAD,
        review.NUAA_LINK_TITLE + review.NUAA_LINK, review.NO_SCHOOL_ISSUE,
        review.COMMON_HEAD, review.COMMON_SUBCAT, "无", review.ACADEMIC_SUBCAT, "无",
    ])


class DegreeTests(unittest.TestCase):
    def test_academic_suggestion_limits(self):
        for degree in review.TITLES:
            base = draft(degree).rsplit("无", 1)[0]
            for n in (0, 1, 5, 6, 8, 9):
                items = "\n".join(f"{i+1}. " + "字"*50 for i in range(n)) or "无"
                result = review.validate(base + items, degree=degree)
                self.assertEqual(result["ok"], n <= 8, result)
                self.assertEqual(result["academic_suggestions"]["count"], n)
                self.assertEqual(any("推荐 1～5" in w for w in result["warnings"]), 6 <= n <= 8)
                if n > 8:
                    self.assertIsNone(result["filename"])

    def test_academic_suggestion_lengths_and_scope(self):
        base = draft("master").split(review.COMMON_SUBCAT)[0]
        formats = "\n".join(f"{i}. 图题偏移" for i in range(1, 13))
        items = "\n".join(f"（{i}）PDF 123 " + "字"*n
                          for i, n in enumerate((49, 50, 200, 201), 1))
        text = base + f"**{review.COMMON_SUBCAT}**\n{formats}\n### **{review.ACADEMIC_SUBCAT}**\n{items}"
        result = review.validate(text, degree="master")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["academic_suggestions"], {"count": 4, "cn_chars": [49, 50, 200, 201]})
        self.assertEqual(sum("50～200" in w for w in result["warnings"]), 2)

    def test_academic_suggestions_omitted_or_empty(self):
        base = draft("phd").split(review.ACADEMIC_SUBCAT)[0]
        for tail in ("", "学术与内容建议\n", "学术与内容建议\n无\n1. 另有问题"):
            self.assertFalse(review.validate(base + tail, degree="phd")["ok"])
        self.assertTrue(review.validate(base + "学术与内容建议：无", degree="phd")["ok"])

    def test_evidence(self):
        self.assertEqual(identify("学 号：BT1234\n博士学位论文"), "phd")
        self.assertEqual(identify("论文编号：1028704 11-S001"), "master")
        self.assertEqual(identify("工学硕士学位论文"), "master")
        self.assertEqual(identify("博士学位论文\n承诺书\n本人声明所提交的博/硕士学位论文"), "phd")
        self.assertEqual(identify("承诺书\n本人声明所提交的博/硕士学位论文"), "unknown")
        conflict = "学号：S2101020\n博士学位论文"
        self.assertEqual(identify(conflict), "unknown")
        self.assertEqual(identify(conflict, "master"), "master")
        self.assertEqual(identify("学号：B1234\n论文编号：1028704 11-S001"), "unknown")

    def test_abstract_limits_only_when_known(self):
        for degree, low, high in [("phd", 800, 1100), ("master", 400, 1000)]:
            for n in [low-1, low, (low+high)//2, 1000, 1001, high, high+1]:
                lines = {1: [{"text": t} for t in ["摘要", "字"*n, "关键词：甲，乙，丙，丁，戊"]]}
                issues = layout.check_abstract_and_keywords(lines, 1, degree)
                self.assertEqual(layout.check_abstract_and_keywords(lines, 1, "unknown"), [])
                if low <= n <= high:
                    self.assertEqual(issues, [])
                    continue
                self.assertEqual(len(issues), 1)
                issue = issues[0]
                self.assertEqual((issue["severity"], issue["rule"]), ("low", "abstract-length"))
                self.assertIn("篇幅较短" if n < low else "篇幅偏长", issue["observation"])
                self.assertIn("扩充" if n < low else "缩短", issue["suggestion"])
                self.assertIn(f"{n} 个汉字", issue["observation"])
                if degree == "phd":
                    self.assertIn("800 字以上" if n < low else "1000 字以内", issue["suggestion"])
                else:
                    self.assertNotRegex(issue["suggestion"], r"\d")
                note = issue["observation"] + issue["suggestion"]
                self.assertNotRegex(note, r"校规|规定|学校要求")
                self.assertIsNone(review.check_abstract_note(note, degree, n))

    def test_abstract_extraction_and_keywords(self):
        pages = {1: [{"text": "摘要"}, {"text": "字"*500}, {"text": "ABSTRACT"}],
                 2: [{"text": "其他文字"*800}]}
        self.assertEqual([i["rule"] for i in layout.check_abstract_and_keywords(pages, 1, "master")],
                         ["keywords"])
        pages[1] = [{"text": "摘要"}, {"text": "关键词：甲；乙"}]
        issues = layout.check_abstract_and_keywords(pages, 1, "master")
        self.assertEqual([(x["rule"], x["severity"]) for x in issues],
                         [("abstract-length", "review"), ("keywords", "error")])

    def test_abstract_feedback_in_review(self):
        for degree in review.TITLES:
            text = draft(degree)
            def add_to(section, note):
                return review.validate(text.replace(section, section + "\n1. 第3页，" + note), degree=degree)
            note = "中文摘要正文共 1150 个汉字，篇幅偏长。" + (
                "建议缩短至 1000 字以内。" if degree == "phd" else "建议适当缩短。")
            self.assertTrue(add_to(review.COMMON_SUBCAT, note)["ok"])
            self.assertFalse(add_to(review.SCHOOL_HEAD, note)["ok"])
            self.assertFalse(add_to(review.COMMON_SUBCAT, "按校规，" + note)["ok"])
            self.assertFalse(add_to(review.COMMON_SUBCAT, "中文摘要偏长，建议适当缩短。")["ok"])
            self.assertIsNotNone(review.check_abstract_note(note, degree, 1120))
            self.assertFalse(add_to(review.COMMON_SUBCAT, "中文摘要应调整至400～600字。")["ok"])
            self.assertTrue(add_to(review.SCHOOL_HEAD, "中文摘要关键词使用分号，建议使用逗号。")["ok"])
        for note in ("中文摘要共 1100 字，篇幅偏长，建议缩短至 1000 字以内。",
                     "中文摘要共 1150 字，篇幅偏长，建议适当缩短。",
                     "中文摘要共 700 字，篇幅较短，建议扩充至 1000 字以内。",
                     "中文摘要较短，建议扩充至 800 字以上。",
                     "中文摘要正文共 681 个汉字，篇幅过短。建议扩充至 800 字以上。"):
            self.assertIsNotNone(review.check_abstract_note(note, "phd", None))

    def test_title_and_filename(self):
        for degree, other in [("phd", "master"), ("master", "phd")]:
            report = {"degree": degree}
            result = review.validate(draft(degree), report)
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["filename"], review.TITLES[degree] + "_张三.docx")
            self.assertFalse(review.validate(draft(other), report)["ok"])
            self.assertFalse(review.validate(draft(other), report, other)["ok"])
            self.assertFalse(review.validate(draft(degree), {"degree": "unknown"})["ok"])
            self.assertTrue(review.validate(draft(degree), degree=degree)["ok"])

    def test_pdf_both_reports_and_body_reference(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "degree.pdf"
            with layout.pymupdf.open() as doc:
                for n in range(1, 28):
                    page = doc.new_page()
                    if n == 1:
                        page.insert_text((70, 110), "硕士学位论文", fontname="china-s")
                    if n == 2:
                        page.insert_text((210, 45), "南京航空航天大学博士学位论文",
                                         fontname="china-s", fontsize=10.5)
                        page.insert_text((70, 110), "摘要", fontname="china-s")
                    if n == 6:
                        page.insert_text((70, 110), "第一章 绪论", fontname="china-s", fontsize=15)
                        page.insert_text((70, 150), "短篇幅不等于研究工作量不足", fontname="china-s")
                    if n == 27:
                        page.insert_text((70, 110), "参考文献", fontname="china-s")
                doc.save(path)
            for mode, expected in [("auto", "master"), ("phd", "phd")]:
                fmt = layout.run(path, degree=mode)
                txt = content.run(path, degree=mode)
                self.assertEqual((fmt["degree"], txt["degree"]), (expected, expected))
                self.assertEqual(any(x["rule"] == "header-degree" for x in fmt["issues"]),
                                 expected == "master")
                self.assertNotIn("body-word-count", [x["rule"] for x in txt["issues"]])
                self.assertEqual(txt["body_length_reference"]["suggested_range"],
                                 [30000, 60000] if expected == "master" else [50000, 100000])
                self.assertIn("仅供参考", content.to_markdown(txt))


if __name__ == "__main__":
    unittest.main()
