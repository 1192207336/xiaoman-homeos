"""药盒 OCR 批量评测工具测试：清单校验、repeat 展开、逐次判定、诚实统计与 CLI。"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent import med_eval  # noqa: E402


class FakeCloud:
    def __init__(self, replies):
        self.replies = replies
        self.calls = []

    def ocr_extract(self, frame, fields, doc_type=None):
        self.calls.append({"id": frame.get("id"), "path": frame.get("path"),
                           "fields": list(fields), "doc_type": doc_type})
        reply = self.replies.get(frame.get("id"))
        if isinstance(reply, Exception):
            raise reply
        if callable(reply):
            return reply(frame)
        return reply if reply is not None else {"fields": {}, "backend": "fake"}


class MedEvalManifestTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "bp.png").write_bytes(b"x")
        (self.tmp / "vitc.png").write_bytes(b"x")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, data):
        path = self.tmp / "manifest.json"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def test_load_manifest_expands_repeat_and_resolves_images(self):
        path = self.write({
            "name": "小批量",
            "cases": [
                {"id": "bp-normal", "image": "bp.png", "expected": "布洛芬",
                 "dose": "0.3g", "expect_verdict": "match", "box": "布洛芬",
                 "condition": "normal", "repeat": 3},
                {"id": "vitc-dim", "image": str(self.tmp / "vitc.png"),
                 "expected": "布洛芬", "aliases": "芬必得，布洛芬片",
                 "expect_verdict": "mismatch", "box": "维生素C", "condition": "dim"},
            ],
        })
        manifest = med_eval.load_manifest(path)
        self.assertEqual(manifest["name"], "小批量")
        self.assertEqual(len(manifest["cases"]), 4)
        trials = [c["trial_id"] for c in manifest["cases"]]
        self.assertEqual(trials, ["bp-normal#1", "bp-normal#2", "bp-normal#3", "vitc-dim"])
        first = manifest["cases"][0]
        self.assertEqual(Path(first["image"]), (self.tmp / "bp.png").resolve())
        self.assertEqual(first["image_ref"], "bp.png")
        self.assertEqual(first["rule"]["dose"], "0.3g")
        self.assertIn("芬必得", manifest["cases"][-1]["rule"]["aliases"])
        self.assertEqual(manifest["cases"][-1]["expect_verdict"], "mismatch")

    def test_load_manifest_rejects_invalid_entries(self):
        base = {"id": "a", "image": "bp.png", "expected": "布洛芬",
                "expect_verdict": "match"}
        cases = [
            ("missing_cases", {"name": "x"}),
            ("empty_cases", {"cases": []}),
            ("duplicate_id", {"cases": [base, dict(base)]}),
            ("missing_image", {"cases": [dict(base, image="nope.png")]}),
            ("missing_expected", {"cases": [dict(base, expected="")]}),
            ("bad_verdict", {"cases": [dict(base, expect_verdict="ok")]}),
            ("bad_repeat", {"cases": [dict(base, repeat=0)]}),
            ("too_many_repeat", {"cases": [dict(base, repeat=51)]}),
            ("bad_repeat_type", {"cases": [dict(base, repeat="many")]}),
            ("missing_id", {"cases": [dict(base, id="")]}),
        ]
        for label, data in cases:
            with self.subTest(label=label):
                with self.assertRaises(ValueError):
                    med_eval.load_manifest(self.write(data))
        broken = self.tmp / "broken.json"
        broken.write_text("{not json", encoding="utf-8")
        with self.assertRaises(ValueError):
            med_eval.load_manifest(broken)
        arr = self.tmp / "arr.json"
        arr.write_text("[]", encoding="utf-8")
        with self.assertRaises(ValueError):
            med_eval.load_manifest(arr)
        with self.assertRaises(ValueError):
            med_eval.load_manifest(self.tmp / "absent.json")


class MedEvalRunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        for name in ("bp.png", "vitc.png", "blur.png"):
            (self.tmp / name).write_bytes(b"x")
        self.manifest_path = self.tmp / "manifest.json"
        self.manifest_path.write_text(json.dumps({
            "name": "防误服评测",
            "cases": [
                {"id": "bp-normal", "image": "bp.png", "expected": "布洛芬",
                 "dose": "0.3g", "expect_verdict": "match", "box": "布洛芬",
                 "condition": "normal", "repeat": 2},
                {"id": "vitc-dim", "image": "vitc.png", "expected": "布洛芬",
                 "dose": "0.3g", "expect_verdict": "mismatch", "box": "维生素C",
                 "condition": "dim"},
                {"id": "blur-dark", "image": "blur.png", "expected": "布洛芬",
                 "dose": "0.3g", "expect_verdict": "uncertain", "box": "布洛芬",
                 "condition": "dark", "repeat": 2},
            ],
        }, ensure_ascii=False), encoding="utf-8")
        self.manifest = med_eval.load_manifest(self.manifest_path)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_evaluate_scores_verdicts_and_keeps_errors_honest(self):
        cloud = FakeCloud({
            "bp-normal#1": {"fields": {"药名": "布洛芬缓释胶囊", "规格": "0.3g",
                                       "联系电话": "13800138000"}, "backend": "fake"},
            "bp-normal#2": {"fields": {"药名": "芬必得", "规格": "0.3g"},
                            "backend": "fake"},
            "vitc-dim": {"fields": {"药名": "维生素C", "规格": "100mg"}, "backend": "fake"},
            # 深夜模糊：一次误判成 match，一次 OCR 直接报错；两次都不能算正确
            "blur-dark#1": {"fields": {"药名": "布洛芬", "规格": "0.3g"}, "backend": "fake"},
            "blur-dark#2": RuntimeError("ocr timeout"),
        })
        ticks = iter([0.0, 0.5, 0.5, 0.7, 0.7, 1.1, 1.1, 2.0, 2.0, 2.2])

        report = med_eval.evaluate(self.manifest, cloud, clock=lambda: next(ticks))
        summary = report["summary"]
        self.assertEqual(summary["total"], 5)
        self.assertEqual(summary["ok"], 3)
        self.assertEqual(summary["failed"], 2)
        self.assertEqual(summary["accuracy"], 0.6)
        self.assertEqual(summary["ocr_errors"], 1)
        self.assertEqual(summary["mean_latency_s"], 0.44)
        self.assertEqual(summary["by_expect_verdict"]["match"]["ok"], 2)
        self.assertEqual(summary["by_expect_verdict"]["uncertain"]["total"], 2)
        self.assertEqual(summary["by_expect_verdict"]["uncertain"]["ok"], 0)
        self.assertEqual(summary["by_condition"]["normal"], {"total": 2, "ok": 2, "accuracy": 1.0})
        self.assertEqual(summary["by_condition"]["dark"], {"total": 2, "ok": 0, "accuracy": 0.0})
        self.assertEqual(summary["by_box"]["维生素C"]["ok"], 1)

        rows = {r["id"]: r for r in report["results"]}
        self.assertEqual(rows["bp-normal#1"]["verdict"], "match")
        self.assertTrue(rows["bp-normal#1"]["correct"])
        self.assertEqual(rows["bp-normal#1"]["fields"]["联系电话"], "138****8000")
        self.assertEqual(rows["vitc-dim"]["verdict"], "mismatch")
        self.assertTrue(rows["vitc-dim"]["correct"])
        self.assertFalse(rows["blur-dark#1"]["correct"])
        self.assertFalse(rows["blur-dark#2"]["correct"])
        self.assertEqual(rows["blur-dark#2"]["verdict"], "uncertain")
        self.assertIn("RuntimeError", rows["blur-dark#2"]["ocr_error"])
        self.assertEqual(rows["blur-dark#2"]["fields"], {})
        self.assertEqual(rows["blur-dark#2"]["condition"], "dark")
        self.assertEqual([c["id"] for c in cloud.calls],
                         ["bp-normal#1", "bp-normal#2", "vitc-dim", "blur-dark#1", "blur-dark#2"])
        self.assertTrue(all(c["doc_type"] == "medicine" for c in cloud.calls))
        self.assertEqual(cloud.calls[0]["fields"], ["药名", "规格", "用法用量"])

    def test_ocr_medicine_fallback_and_errors(self):
        class OldCloud:
            def __init__(self):
                self.calls = 0

            def ocr_extract(self, frame, fields):
                self.calls += 1
                return {"fields": {"药名": "布洛芬", "收件人": "张三"}, "backend": "old"}

        old = OldCloud()
        out = med_eval.ocr_medicine(old, {"id": "x", "path": "x.png"})
        self.assertEqual(old.calls, 1)
        self.assertEqual(out["error"], "")
        self.assertEqual(out["fields"]["药名"], "布洛芬")
        self.assertEqual(out["fields"]["收件人"], "张*")

        class BadCloud:
            def ocr_extract(self, frame, fields, doc_type=None):
                return ["not", "a", "dict"]

        bad = med_eval.ocr_medicine(BadCloud(), {"id": "x", "path": "x.png"})
        self.assertIn("RuntimeError", bad["error"])
        self.assertEqual(bad["fields"], {})

    def test_format_summary_lists_groups_and_failures(self):
        cloud = FakeCloud({
            "bp-normal#1": {"fields": {"药名": "布洛芬", "规格": "0.3g"}},
            "bp-normal#2": {"fields": {"药名": "布洛芬", "规格": "0.3g"}},
            "vitc-dim": {"fields": {"药名": "维生素C"}},
            "blur-dark#1": {"fields": {"药名": "布洛芬", "规格": "0.3g"}},
            "blur-dark#2": {"fields": {}},
        })
        report = med_eval.evaluate(self.manifest, cloud)
        text = med_eval.format_summary(report)
        self.assertIn("防误服评测", text)
        self.assertIn("正确 4 / 失败 1", text)
        self.assertIn("80.00%", text)
        self.assertIn("blur-dark#1", text)
        self.assertIn("期望=uncertain 实际=match", text)
        self.assertIn("条件：", text)
        self.assertIn("药盒：", text)

        all_pass = med_eval.evaluate({
            "name": "全对", "source": "", "cases": [self.manifest["cases"][0]],
        }, FakeCloud({"bp-normal#1": {"fields": {"药名": "布洛芬", "规格": "0.3g"}}}))
        self.assertNotIn("失败样例", med_eval.format_summary(all_pass))
        self.assertTrue(all_pass["results"][0]["correct"])

    def test_manifest_errors_return_exit_code_two(self):
        stderr = mock.patch("sys.stderr")
        with stderr as err:
            code = med_eval.main(["--manifest", str(self.tmp / "absent.json")])
        self.assertEqual(code, 2)
        self.assertTrue(any("清单错误" in str(call) for call in err.write.call_args_list))

    def test_cli_writes_report_and_min_accuracy_gate(self):
        fake_cfg = mock.MagicMock()
        fake_cfg.llm.backend = "openai_compat"
        fake_cfg.llm.vision_model = "v"
        fake_cfg.llm.ocr_model = "o"
        fake_cfg.llm.tts_model = "t"
        cloud = FakeCloud({
            "bp-normal#1": {"fields": {"药名": "布洛芬", "规格": "0.3g"}},
            "bp-normal#2": {"fields": {"药名": "布洛芬", "规格": "0.3g"}},
            "vitc-dim": {"fields": {"药名": "维生素C"}},
            "blur-dark#1": {"fields": {"药名": "布洛芬", "规格": "0.3g"}},
            "blur-dark#2": {"fields": {}},
        })
        with mock.patch.object(med_eval.Config, "load", return_value=fake_cfg), \
                mock.patch.object(med_eval, "build_client", return_value=object()), \
                mock.patch.object(med_eval, "LLMCloud", return_value=cloud), \
                mock.patch("sys.stdout", new=mock.MagicMock()):
            out = self.tmp / "out" / "report.json"
            code = med_eval.main(["--manifest", str(self.manifest_path),
                                  "--report", str(out), "--min-accuracy", "0.9"])
            self.assertEqual(code, 1)
            self.assertTrue(out.is_file())
            saved = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(saved["summary"]["total"], 5)
            self.assertEqual(saved["summary"]["accuracy"], 0.8)
            self.assertEqual(len(saved["results"]), 5)

            good = self.tmp / "good.json"
            code = med_eval.main(["--manifest", str(self.manifest_path),
                                  "--report", str(good), "--min-accuracy", "0.5"])
            self.assertEqual(code, 0)
            self.assertTrue(good.is_file())

    def test_cli_rejects_non_real_backend(self):
        fake_cfg = mock.MagicMock()
        fake_cfg.llm.backend = "scripted"
        with mock.patch.object(med_eval.Config, "load", return_value=fake_cfg), \
                mock.patch("sys.stderr", new=mock.MagicMock()):
            code = med_eval.main(["--manifest", str(self.manifest_path)])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
