"""数据评测与预测器测试：IoU/recall/FPR/报告渲染、xywh→xyxy、inconclusive、续跑与 CLI。

运行：python -m unittest discover -s tests -p "test_train_eval.py" -v
"""
from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from train import dataset  # noqa: E402
from train import evaluate  # noqa: E402
from train import predict  # noqa: E402


def make_image(path, size=(200, 100)):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, (120, 140, 160)).save(
        path, format="PNG" if path.suffix.lower() == ".png" else "JPEG")
    return path


def write_jsonl(path, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return path


def rec(file, preset="kitchen", abnormal=True, kind="gas", evidence=None):
    return {"file": file, "preset": preset, "abnormal": abnormal, "kind": kind,
            "evidence": evidence or []}


def pred(file, abnormal=False, evidence=None, **extra):
    row = {"file": file, "abnormal": abnormal, "evidence": evidence or []}
    row.update(extra)
    return row


class IoUTest(unittest.TestCase):
    def test_iou_and_max_iou(self):
        self.assertAlmostEqual(evaluate.iou_xyxy([0, 0, 10, 10], [0, 0, 10, 10]), 1.0)
        self.assertEqual(evaluate.iou_xyxy([0, 0, 10, 10], [10, 0, 20, 10]), 0.0)
        self.assertEqual(evaluate.iou_xyxy([0, 0, 10, 10], [30, 30, 40, 40]), 0.0)
        self.assertAlmostEqual(evaluate.iou_xyxy([0, 0, 2, 2], [1, 0, 3, 2]), 1.0 / 3.0)
        self.assertAlmostEqual(evaluate.iou_xyxy([0, 0, 10, 10], [5, 5, 15, 15]),
                               25.0 / 175.0)
        self.assertAlmostEqual(
            evaluate.max_iou([[0, 0, 10, 10], [50, 50, 60, 60]], [[50, 50, 60, 60]]), 1.0)
        self.assertEqual(evaluate.max_iou([], [[0, 0, 10, 10]]), 0.0)
        self.assertEqual(evaluate.max_iou([[0, 0, 10, 10]], []), 0.0)


class LoadPredictionsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_valid_predictions_and_defaults(self):
        path = write_jsonl(self.tmp / "p.jsonl", [
            pred("images/kitchen/a.jpg", True, [[1, 2, 3, 4]], kind="gas",
                 conclusion="有烟雾", confidence=0.9, labels=["烟雾"], latency_s=0.5),
            pred("images/kitchen/b.jpg"),
        ])
        loaded = evaluate.load_predictions(path)
        self.assertEqual(list(loaded), ["images/kitchen/a.jpg", "images/kitchen/b.jpg"])
        first = loaded["images/kitchen/a.jpg"]
        self.assertTrue(first["abnormal"])
        self.assertEqual(first["evidence"], [[1, 2, 3, 4]])
        self.assertEqual(first["kind"], "gas")
        self.assertEqual(first["labels"], ["烟雾"])
        self.assertEqual(first["error"], "")
        self.assertEqual(loaded["images/kitchen/b.jpg"]["kind"], "normal")

    def test_invalid_predictions_raise(self):
        cases = [
            ("not-json\n", "不是合法 JSON"),
            ("[1, 2]\n", "JSON object"),
            (json.dumps({"file": "/abs.jpg", "abnormal": True}) + "\n", "相对路径"),
            (json.dumps({"file": "images/kitchen/a.jpg", "abnormal": "yes"}) + "\n",
             "abnormal 必须是布尔值"),
            (json.dumps({"file": "images/kitchen/a.jpg", "abnormal": False,
                         "evidence": [[1, 2, 3]]}) + "\n", "evidence[0]"),
            (json.dumps({"file": "images/kitchen/a.jpg", "abnormal": False}) + "\n" * 2 +
             json.dumps({"file": "images/kitchen/a.jpg", "abnormal": True}) + "\n",
             "file 重复"),
            (json.dumps({"file": "images/kitchen/a.jpg", "abnormal": False,
                         "error": 5}) + "\n", "error 必须是字符串"),
            ("\n\n", "为空"),
        ]
        for i, (text, needle) in enumerate(cases):
            with self.subTest(needle=needle):
                p = self.tmp / ("bad%d.jsonl" % i)
                p.write_text(text, encoding="utf-8")
                with self.assertRaises(ValueError) as ctx:
                    evaluate.load_predictions(p)
                self.assertIn(needle, str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            evaluate.load_predictions(self.tmp / "missing.jsonl")
        self.assertIn("读不到预测文件", str(ctx.exception))


class EvaluateMetricsTest(unittest.TestCase):
    def _records(self):
        return [
            rec("images/kitchen/k1.jpg", "kitchen", True, "gas", [[10, 10, 50, 50]]),
            rec("images/kitchen/k2.jpg", "kitchen", True, "gas", [[10, 10, 50, 50]]),
            rec("images/living/l1.jpg", "living", True, "water", [[0, 0, 40, 40]]),
            rec("images/living/l2.jpg", "living", False, "normal"),
            rec("images/door/d1.jpg", "door", False, "normal"),
            rec("images/table/t1.jpg", "table", False, "normal"),
        ]

    def _predictions(self):
        return {
            "images/kitchen/k1.jpg": {
                "file": "images/kitchen/k1.jpg", "abnormal": True,
                "evidence": [[10, 10, 50, 50]], "kind": "gas",
                "conclusion": "", "inconclusive": False, "error": ""},
            "images/kitchen/k2.jpg": {
                "file": "images/kitchen/k2.jpg", "abnormal": True,
                "evidence": [[30, 30, 70, 70]], "kind": "gas",
                "conclusion": "", "inconclusive": False, "error": ""},
            "images/living/l1.jpg": {
                "file": "images/living/l1.jpg", "abnormal": False,
                "evidence": [], "kind": "normal", "conclusion": "",
                "inconclusive": False, "error": ""},
            "images/living/l2.jpg": {
                "file": "images/living/l2.jpg", "abnormal": True,
                "evidence": [[0, 0, 10, 10]], "kind": "gas",
                "conclusion": "", "inconclusive": False, "error": ""},
            "images/door/d1.jpg": {
                "file": "images/door/d1.jpg", "abnormal": False,
                "evidence": [], "kind": "normal", "conclusion": "",
                "inconclusive": False, "error": ""},
            "images/table/t1.jpg": {
                "file": "images/table/t1.jpg", "abnormal": False,
                "evidence": [], "kind": "normal", "conclusion": "",
                "inconclusive": False, "error": "TimeoutError: boom"},
        }

    def test_evaluate_metrics_failures_per_kind(self):
        result = evaluate.evaluate(self._records(), self._predictions())
        self.assertEqual(result["counts"], {"tp": 2, "fn": 1, "fp": 1, "tn": 2})
        self.assertEqual(result["meta"], {"samples": 6, "abnormal": 3, "normal": 3,
                                          "evidence_samples": 3, "errors": 1})
        self.assertAlmostEqual(result["recall"], 2 / 3, places=4)
        self.assertAlmostEqual(result["fpr"], 1 / 3, places=4)
        self.assertEqual(result["evidence_samples"], 3)
        self.assertAlmostEqual(result["evidence_iou"], (1.0 + 1 / 7 + 0.0) / 3, places=4)
        self.assertEqual(result["errors"], 1)
        self.assertFalse(result["meets_targets"])
        self.assertFalse(result["targets"]["recall"]["ok"])
        self.assertFalse(result["targets"]["fpr"]["ok"])
        self.assertFalse(result["targets"]["evidence_iou"]["ok"])
        self.assertEqual(result["targets"]["recall"]["target"], 0.90)
        self.assertEqual(result["targets"]["fpr"]["target"], 0.10)
        self.assertEqual(result["targets"]["evidence_iou"]["target"], 0.50)

        self.assertEqual(list(result["per_kind"]), ["normal", "gas", "water"])
        gas = result["per_kind"]["gas"]
        self.assertEqual((gas["total"], gas["gt_abnormal"], gas["gt_normal"],
                          gas["pred_abnormal"], gas["tp"], gas["fn"], gas["fp"]),
                         (2, 2, 0, 2, 2, 0, 0))
        water = result["per_kind"]["water"]
        self.assertEqual((water["total"], water["tp"], water["fn"], water["fp"]),
                         (1, 0, 1, 0))
        normal = result["per_kind"]["normal"]
        self.assertEqual((normal["total"], normal["gt_normal"], normal["pred_abnormal"],
                          normal["fp"]), (3, 3, 1, 1))

        failures = {f["file"]: f for f in result["failures"]}
        self.assertEqual(set(failures), {
            "images/kitchen/k2.jpg", "images/living/l1.jpg",
            "images/living/l2.jpg", "images/table/t1.jpg"})
        self.assertIn("证据框 IoU=", failures["images/kitchen/k2.jpg"]["reasons"][0])
        self.assertIn("漏报（GT=water）", failures["images/living/l1.jpg"]["reasons"])
        self.assertIn("误报（预测 kind=gas）", failures["images/living/l2.jpg"]["reasons"])
        self.assertIn("预测失败：TimeoutError: boom",
                      failures["images/table/t1.jpg"]["reasons"][0])
        self.assertEqual(len(failures["images/table/t1.jpg"]["reasons"]), 1)
        json.dumps(result, ensure_ascii=False)

    def test_evaluate_missing_and_extra_predictions_raise(self):
        records = self._records()
        preds = self._predictions()
        del preds["images/kitchen/k1.jpg"]
        with self.assertRaises(ValueError) as ctx:
            evaluate.evaluate(records, preds)
        self.assertIn("预测缺少 1 个测试文件", str(ctx.exception))

        preds = self._predictions()
        preds["images/kitchen/unseen.jpg"] = dict(preds["images/kitchen/k1.jpg"],
                                                  file="images/kitchen/unseen.jpg")
        with self.assertRaises(ValueError) as ctx:
            evaluate.evaluate(records, preds)
        self.assertIn("测试集之外的文件", str(ctx.exception))

    def test_evidence_iou_edge_cases(self):
        records = [
            rec("images/kitchen/a.jpg", "kitchen", True, "gas", [[10, 10, 50, 50]]),
            rec("images/kitchen/b.jpg", "kitchen", True, "gas", []),
            rec("images/kitchen/c.jpg", "kitchen", False, "normal"),
        ]
        preds = {
            "images/kitchen/a.jpg": {
                "file": "images/kitchen/a.jpg", "abnormal": True,
                "evidence": [], "kind": "gas", "conclusion": "",
                "inconclusive": False, "error": ""},
            "images/kitchen/b.jpg": {
                "file": "images/kitchen/b.jpg", "abnormal": True,
                "evidence": [], "kind": "gas", "conclusion": "",
                "inconclusive": False, "error": ""},
            "images/kitchen/c.jpg": {
                "file": "images/kitchen/c.jpg", "abnormal": False,
                "evidence": [], "kind": "normal", "conclusion": "",
                "inconclusive": False, "error": ""},
        }
        result = evaluate.evaluate(records, preds)
        self.assertEqual(result["evidence_samples"], 1)
        self.assertEqual(result["evidence_iou"], 0.0)
        by_file = {f["file"]: f for f in result["failures"]}
        self.assertEqual(list(by_file), ["images/kitchen/a.jpg"])
        self.assertIn("缺少证据框（IoU=0）", by_file["images/kitchen/a.jpg"]["reasons"])
        self.assertTrue(result["targets"]["recall"]["ok"])
        self.assertTrue(result["targets"]["fpr"]["ok"])
        self.assertFalse(result["targets"]["evidence_iou"]["ok"])

    def test_meets_targets_all_pass(self):
        records = []
        preds = {}
        for i in range(10):
            ev = [[0, 0, 50, 50]]
            f = "images/kitchen/abn-%02d.jpg" % i
            records.append(rec(f, "kitchen", True, "gas", ev))
            preds[f] = {"file": f, "abnormal": True, "evidence": ev, "kind": "gas",
                        "conclusion": "", "inconclusive": False, "error": ""}
        for i in range(10):
            f = "images/living/ok-%02d.jpg" % i
            records.append(rec(f, "living", False, "normal"))
            preds[f] = {"file": f, "abnormal": False, "evidence": [],
                        "kind": "normal", "conclusion": "", "inconclusive": False,
                        "error": ""}
        result = evaluate.evaluate(records, preds)
        self.assertEqual(result["recall"], 1.0)
        self.assertEqual(result["fpr"], 0.0)
        self.assertEqual(result["evidence_iou"], 1.0)
        self.assertTrue(result["meets_targets"])
        self.assertEqual(result["failures"], [])

    def test_targets_need_samples_for_each_metric(self):
        records = [rec("images/kitchen/a.jpg", "kitchen", False, "normal"),
                   rec("images/kitchen/b.jpg", "kitchen", True, "gas", [])]
        preds = {
            "images/kitchen/a.jpg": {
                "file": "images/kitchen/a.jpg", "abnormal": False, "evidence": [],
                "kind": "normal", "conclusion": "", "inconclusive": False, "error": ""},
            "images/kitchen/b.jpg": {
                "file": "images/kitchen/b.jpg", "abnormal": True, "evidence": [],
                "kind": "gas", "conclusion": "", "inconclusive": False, "error": ""},
        }
        result = evaluate.evaluate(records, preds)
        self.assertTrue(result["targets"]["recall"]["ok"])
        self.assertTrue(result["targets"]["fpr"]["ok"])
        self.assertFalse(result["targets"]["evidence_iou"]["ok"])
        self.assertFalse(result["meets_targets"])
        report = evaluate.render_report(result, generated_at="t")
        self.assertIn("| 证据框平均 IoU | —（0 个样本） | ≥ 0.50 | 否 |", report)

        only_normal = evaluate.evaluate(
            [rec("images/kitchen/a.jpg", "kitchen", False, "normal")],
            {"images/kitchen/a.jpg": {
                "file": "images/kitchen/a.jpg", "abnormal": False, "evidence": [],
                "kind": "normal", "conclusion": "", "inconclusive": False, "error": ""}})
        self.assertFalse(only_normal["targets"]["recall"]["ok"])
        self.assertFalse(only_normal["targets"]["evidence_iou"]["ok"])
        self.assertFalse(only_normal["meets_targets"])

    def test_render_report(self):
        result = evaluate.evaluate(self._records(), self._predictions())
        report = evaluate.render_report(result, name="固定测试集",
                                        generated_at="2026-12-25 20:00")
        self.assertTrue(report.startswith("# 小满数据集评测报告：固定测试集"))
        self.assertIn("- 生成时间：2026-12-25 20:00", report)
        self.assertIn("- 测试集：6 张（异常 3 / 正常 3）；其中带证据框的异常样本 3 张", report)
        self.assertIn("固定测试集由 `train.dataset split --seed 固定`", report)
        self.assertIn("| 异常召回率 recall | 66.7%（2/3） | ≥ 0.90 | 否 |", report)
        self.assertIn("| 正常误报率 FPR | 33.3%（1/3） | ≤ 0.10 | 否 |", report)
        self.assertIn("| 证据框平均 IoU | 0.3810（3 个样本） | ≥ 0.50 | 否 |", report)
        self.assertIn("**结论：未达标**（未达标项：recall、FPR、证据框 IoU）", report)
        self.assertIn("| 异常 | 2（TP） | 1（FN） |", report)
        self.assertIn("| 正常 | 1（FP） | 2（TN） |", report)
        self.assertIn("| gas | 2 | 2 | 0 | 2 | 2 | 0 | 0 | 100.0%（2/2） | — |", report)
        self.assertIn("| normal | 3 | 0 | 3 | 1 | 0 | 0 | 1 | — | 33.3%（1/3） |",
                      report)
        self.assertIn("共 4 条。", report)
        self.assertIn("| images/kitchen/k2.jpg | 异常/gas | 异常/gas |", report)
        self.assertIn("预测失败：TimeoutError: boom", report)

        ok_records = [rec("images/kitchen/a.jpg", "kitchen", True, "gas", [[0, 0, 10, 10]]),
                      rec("images/kitchen/b.jpg", "kitchen", False, "normal")]
        ok_preds = {
            "images/kitchen/a.jpg": {"file": "images/kitchen/a.jpg", "abnormal": True,
                                     "evidence": [[0, 0, 10, 10]], "kind": "gas",
                                     "conclusion": "", "inconclusive": False, "error": ""},
            "images/kitchen/b.jpg": {"file": "images/kitchen/b.jpg", "abnormal": False,
                                     "evidence": [], "kind": "normal",
                                     "conclusion": "", "inconclusive": False, "error": ""},
        }
        ok_report = evaluate.render_report(evaluate.evaluate(ok_records, ok_preds))
        self.assertIn("**结论：全部达标。**", ok_report)
        self.assertIn("## 失败样例\n\n无。", ok_report)


class EvaluateCLITest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.annotations = write_jsonl(self.tmp / "test.jsonl", [
            rec("images/kitchen/a.jpg", "kitchen", True, "gas", [[0, 0, 50, 50]]),
            rec("images/kitchen/b.jpg", "kitchen", False, "normal"),
        ])
        self.predictions = write_jsonl(self.tmp / "preds.jsonl", [
            pred("images/kitchen/a.jpg", True, [[0, 0, 50, 50]], kind="gas"),
            pred("images/kitchen/b.jpg", False, []),
        ])

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = evaluate.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_cli_writes_report_and_json(self):
        report = self.tmp / "eval/report.md"
        out_json = self.tmp / "eval/result.json"
        code, out, _ = self.run_cli([
            "--annotations", str(self.annotations),
            "--predictions", str(self.predictions),
            "--report", str(report), "--json", str(out_json),
            "--name", "固定测试集", "--strict"])
        self.assertEqual(code, 0)
        self.assertIn("固定测试集：2 张（异常 1 / 正常 1）", out)
        self.assertIn("全部达标", out)
        self.assertIn("报告 →", out)
        self.assertIn("JSON →", out)
        self.assertTrue(report.is_file())
        self.assertIn("小满数据集评测报告：固定测试集",
                      report.read_text(encoding="utf-8"))
        data = json.loads(out_json.read_text(encoding="utf-8"))
        self.assertTrue(data["meets_targets"])
        self.assertEqual(data["name"], "固定测试集")

    def test_cli_strict_fails_when_targets_unmet_and_errors(self):
        bad_preds = write_jsonl(self.tmp / "bad.jsonl", [
            pred("images/kitchen/a.jpg", False, []),
            pred("images/kitchen/b.jpg", False, []),
        ])
        report = self.tmp / "report.md"
        code, out, _ = self.run_cli([
            "--annotations", str(self.annotations),
            "--predictions", str(bad_preds),
            "--report", str(report), "--strict"])
        self.assertEqual(code, 1)
        self.assertIn("未达标", out)
        self.assertTrue(report.is_file())

        code, out, _ = self.run_cli([
            "--annotations", str(self.annotations),
            "--predictions", str(bad_preds)])
        self.assertEqual(code, 0)

        code, out, err = self.run_cli([
            "--annotations", str(self.annotations),
            "--predictions", str(self.tmp / "missing.jsonl")])
        self.assertEqual(code, 1)
        self.assertIn("错误：", err)
        self.assertEqual(out, "")


class FakeCloud:
    def __init__(self, replies):
        self.replies = replies
        self.calls = []

    def vision_judge(self, question, frames, evidence=True):
        self.calls.append({"question": question, "frames": frames, "evidence": evidence})
        reply = self.replies.get(frames[0]["id"])
        if isinstance(reply, Exception):
            raise reply
        return reply


class PredictTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.data_root = self.tmp / "data"
        self.files = ["images/kitchen/k1.jpg", "images/kitchen/k2.jpg",
                      "images/door/d1.jpg"]
        for rel in self.files:
            make_image(self.data_root / rel)
        self.records = [
            {"file": self.files[0], "preset": "kitchen"},
            {"file": self.files[1], "preset": "kitchen"},
            {"file": self.files[2], "preset": "door"},
        ]

    def test_normalized_to_pixel_clamps_and_skips(self):
        boxes, labels = predict.normalized_to_pixel([
            {"bbox": [0.1, 0.2, 0.3, 0.4], "label": "烟雾"},
            {"bbox": [0.9, 0.9, 0.5, 0.5], "label": "边界"},
            {"bbox": [0.1, 0.1, -0.05, 0.2], "label": "反向"},
            {"bbox": [0, 0, 0, 0], "label": "零"},
            {"bbox": [0.1, 0.1, 0.1], "label": "短"},
            {"bbox": [1, 0, 0.2, 0.2], "label": "越界"},
            {"bbox": [True, 0, 0.2, 0.2], "label": "布尔"},
            "not-a-dict",
        ], 200, 100)
        self.assertEqual(boxes, [[20, 20, 80, 60], [180, 90, 200, 100]])
        self.assertEqual(labels, ["烟雾", "边界"])
        self.assertEqual(predict.normalized_to_pixel(None, 200, 100), ([], []))
        self.assertEqual(predict.normalized_to_pixel("x", 200, 100), ([], []))

    def test_predict_one_converts_and_handles_inconclusive(self):
        cloud = FakeCloud({self.files[0]: {
            "abnormal": True, "inconclusive": False, "kind": "gas",
            "conclusion": "厨房有烟雾", "confidence": 0.82,
            "evidence": [{"bbox": [0.1, 0.2, 0.3, 0.4], "label": "烟雾"}]}})
        out = predict.predict_one(self.records[0], self.data_root, cloud)
        self.assertEqual(out["file"], self.files[0])
        self.assertEqual(out["preset"], "kitchen")
        self.assertTrue(out["abnormal"])
        self.assertFalse(out["inconclusive"])
        self.assertEqual(out["kind"], "gas")
        self.assertEqual(out["conclusion"], "厨房有烟雾")
        self.assertEqual(out["confidence"], 0.82)
        self.assertEqual(out["evidence"], [[20, 20, 80, 60]])
        self.assertEqual(out["labels"], ["烟雾"])
        self.assertEqual(out["error"], "")
        self.assertGreaterEqual(out["latency_s"], 0.0)
        self.assertEqual(len(cloud.calls), 1)
        call = cloud.calls[0]
        self.assertEqual(call["question"], predict.DEFAULT_QUESTION)
        self.assertTrue(call["evidence"])
        frame = call["frames"][0]
        self.assertEqual(frame["id"], self.files[0])
        self.assertEqual(frame["preset"], "kitchen")
        self.assertEqual(Path(frame["path"]), (self.data_root / self.files[0]).resolve())

        inconclusive = FakeCloud({self.files[0]: {
            "abnormal": True, "inconclusive": True, "kind": "check",
            "conclusion": "看不清", "confidence": 0.1, "evidence": []}})
        out2 = predict.predict_one(self.records[0], self.data_root, inconclusive)
        self.assertFalse(out2["abnormal"])
        self.assertTrue(out2["inconclusive"])
        self.assertEqual(out2["kind"], "check")
        self.assertEqual(out2["evidence"], [])

        normal = FakeCloud({self.files[0]: {"abnormal": False, "evidence": []}})
        out3 = predict.predict_one(self.records[0], self.data_root, normal,
                                   question="自定义问题")
        self.assertFalse(out3["abnormal"])
        self.assertEqual(out3["kind"], "normal")
        self.assertEqual(normal.calls[0]["question"], "自定义问题")

    def test_predict_one_catches_errors(self):
        cloud = FakeCloud({self.files[0]: RuntimeError("boom")})
        out = predict.predict_one(self.records[0], self.data_root, cloud)
        self.assertFalse(out["abnormal"])
        self.assertEqual(out["evidence"], [])
        self.assertEqual(out["error"], "RuntimeError: boom")
        self.assertGreaterEqual(out["latency_s"], 0.0)

        weird = FakeCloud({self.files[0]: ["not", "dict"]})
        out2 = predict.predict_one(self.records[0], self.data_root, weird)
        self.assertFalse(out2["abnormal"])
        self.assertIn("非对象", out2["error"])

        missing = {"file": "images/kitchen/none.jpg", "preset": "kitchen"}
        out3 = predict.predict_one(missing, self.data_root, cloud)
        self.assertTrue(out3["error"])
        self.assertFalse(out3["abnormal"])

    def test_run_predictions_resume_start_limit_and_progress(self):
        output = self.tmp / "preds.jsonl"
        replies = {
            self.files[0]: {"abnormal": True, "inconclusive": False, "kind": "gas",
                            "conclusion": "烟雾", "confidence": 0.9,
                            "evidence": [{"bbox": [0, 0, 0.5, 0.5], "label": "烟雾"}]},
            self.files[1]: {"abnormal": False, "inconclusive": False, "kind": "normal",
                            "conclusion": "正常", "confidence": 0.8, "evidence": []},
            self.files[2]: RuntimeError("timeout"),
        }
        progress = []
        cloud = FakeCloud(replies)
        written = predict.run_predictions(
            self.records, self.data_root, cloud, output,
            on_progress=lambda i, total, p: progress.append((i, total, p["file"])))
        self.assertEqual(len(written), 3)
        self.assertEqual([p[0] for p in progress], [1, 2, 3])
        self.assertTrue(all(p[1] == 3 for p in progress))
        rows = [json.loads(line) for line in output.read_text(
            encoding="utf-8").splitlines()]
        self.assertEqual([r["file"] for r in rows], self.files)
        self.assertTrue(rows[0]["abnormal"])
        self.assertEqual(rows[0]["evidence"], [[0, 0, 100, 50]])
        self.assertEqual(rows[2]["error"], "RuntimeError: timeout")
        self.assertFalse(rows[2]["abnormal"])

        cloud2 = FakeCloud(replies)
        again = predict.run_predictions(self.records, self.data_root, cloud2, output,
                                        resume=True)
        self.assertEqual(again, [])
        self.assertEqual(cloud2.calls, [])
        self.assertEqual(len(output.read_text(encoding="utf-8").splitlines()), 3)

        partial = self.tmp / "partial.jsonl"
        partial.write_text(json.dumps({"file": self.files[0], "abnormal": False},
                                      ensure_ascii=False) + "\n", encoding="utf-8")
        cloud3 = FakeCloud(replies)
        written2 = predict.run_predictions(self.records, self.data_root, cloud3, partial,
                                           resume=True)
        self.assertEqual([p["file"] for p in written2], self.files[1:])
        lines = partial.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 3)
        self.assertFalse(json.loads(lines[0])["abnormal"])

        limited = self.tmp / "limited.jsonl"
        cloud4 = FakeCloud(replies)
        written3 = predict.run_predictions(self.records, self.data_root, cloud4, limited,
                                           start=1, limit=1)
        self.assertEqual([p["file"] for p in written3], [self.files[1]])
        self.assertEqual(len(cloud4.calls), 1)
        self.assertEqual(cloud4.calls[0]["frames"][0]["id"], self.files[1])

        corrupt = self.tmp / "corrupt.jsonl"
        corrupt.write_text("{broken\n", encoding="utf-8")
        with self.assertRaises(ValueError) as ctx:
            predict.run_predictions(self.records, self.data_root, cloud4, corrupt,
                                    resume=True)
        self.assertIn("不是合法 JSON", str(ctx.exception))

    def test_cli_dry_run_and_config_errors(self):
        ann = write_jsonl(self.tmp / "test.jsonl", [
            {"file": self.files[0], "preset": "kitchen", "abnormal": True,
             "kind": "gas", "evidence": [[0, 0, 50, 50]]},
            {"file": self.files[1], "preset": "kitchen", "abnormal": False,
             "kind": "normal", "evidence": []},
        ])
        output = self.tmp / "preds.jsonl"

        def run(argv):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = predict.main(argv)
            return code, out.getvalue(), err.getvalue()

        base = ["--annotations", str(ann), "--data-root", str(self.data_root),
                "--output", str(output)]
        code, out, _ = run(base + ["--dry-run", "--limit", "1"])
        self.assertEqual(code, 0)
        self.assertIn("预检通过：标注 2 条、图片全部可读；本次将预测 1 条", out)
        self.assertIn("dry-run 不调用模型", out)
        self.assertFalse(output.exists())

        code, out, err = run(base + ["--dry-run", "--resume"])
        self.assertEqual(code, 0)
        self.assertIn("本次将预测 2 条", out)

        missing = write_jsonl(self.tmp / "missing.jsonl", [
            {"file": "images/kitchen/none.jpg", "preset": "kitchen",
             "abnormal": False, "kind": "normal", "evidence": []}])
        code, out, err = run(["--annotations", str(missing),
                              "--data-root", str(self.data_root),
                              "--output", str(output), "--dry-run"])
        self.assertEqual(code, 1)
        self.assertIn("图片不存在", err)

        cfg_scripted = self.tmp / "scripted.json"
        cfg_scripted.write_text(json.dumps({"llm": {"backend": "scripted"}}),
                                encoding="utf-8")
        env_clear = {k: "" for k in ("XIAOMAN_LLM_BASE_URL", "XIAOMAN_LLM_MODEL",
                                     "XIAOMAN_MAP_STATE_DIR", "XIAOMAN_LLM_BACKEND")}
        with mock.patch.dict(os.environ, env_clear):
            code, out, err = run(base + ["--config", str(cfg_scripted)])
        self.assertEqual(code, 1)
        self.assertIn("llm.backend=openai_compat", err)

        cfg_broken = self.tmp / "broken.json"
        cfg_broken.write_text(json.dumps({"llm": {"backend": "openai_compat",
                                                  "base_url": "", "model": ""}}),
                              encoding="utf-8")
        with mock.patch.dict(os.environ, env_clear):
            code, out, err = run(base + ["--config", str(cfg_broken)])
        self.assertEqual(code, 1)
        self.assertIn("模型配置不可用", err)
        self.assertIn("llm.base_url", err)
        self.assertIn("llm.model", err)
        self.assertFalse(output.exists())

    def test_cli_runs_with_injected_cloud(self):
        ann = write_jsonl(self.tmp / "test.jsonl", [
            {"file": self.files[0], "preset": "kitchen", "abnormal": True,
             "kind": "gas", "evidence": [[0, 0, 50, 50]]}])
        output = self.tmp / "preds.jsonl"
        cfg_path = self.tmp / "cfg.json"
        cfg_path.write_text(json.dumps({
            "data_dir": str(self.tmp),
            "llm": {"backend": "openai_compat", "base_url": "https://example.invalid/v1",
                    "api_key": "k", "model": "m", "vision_model": "v"},
        }), encoding="utf-8")
        replies = {self.files[0]: {
            "abnormal": True, "inconclusive": False, "kind": "gas",
            "conclusion": "烟雾", "confidence": 0.9,
            "evidence": [{"bbox": [0.1, 0.1, 0.2, 0.2], "label": "烟雾"}]}}
        fake = FakeCloud(replies)

        class FakeLLMCloud:
            def __new__(cls, *args, **kwargs):
                return fake

        env_clear = {k: "" for k in ("XIAOMAN_LLM_BASE_URL", "XIAOMAN_LLM_MODEL",
                                     "XIAOMAN_MAP_STATE_DIR", "XIAOMAN_LLM_BACKEND")}
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env_clear), \
                mock.patch("agent.cloud.LLMCloud", FakeLLMCloud), \
                mock.patch("agent.llm.build_client", return_value=object()):
            with redirect_stdout(out), redirect_stderr(err):
                code = predict.main([
                    "--annotations", str(ann), "--data-root", str(self.data_root),
                    "--output", str(output), "--config", str(cfg_path)])
        self.assertEqual(code, 0, err.getvalue())
        text = out.getvalue()
        self.assertIn("[1/1] images/kitchen/k1.jpg", text)
        self.assertIn("异常=是 kind=gas 框=1", text)
        self.assertIn("预测完成：新增 1 条（异常 1、错误 0）", text)
        rows = [json.loads(line) for line in output.read_text(
            encoding="utf-8").splitlines()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["evidence"], [[20, 10, 60, 30]])
        self.assertTrue(fake.calls[0]["frames"][0]["path"].endswith("k1.jpg"))


class TrainPackageImportTest(unittest.TestCase):
    def test_cli_modules_have_main(self):
        import train.evaluate
        import train.predict
        import train.sanitize
        self.assertTrue(callable(train.evaluate.main))
        self.assertTrue(callable(train.predict.main))
        self.assertTrue(callable(train.sanitize.main))
        self.assertIn("燃气", predict.DEFAULT_QUESTION)


if __name__ == "__main__":
    unittest.main()
