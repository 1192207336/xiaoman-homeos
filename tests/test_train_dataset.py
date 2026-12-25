"""自建数据集工具链测试：标注校验/统计/切分/SFT 导出、图片脱敏与去 EXIF。

运行：python -m unittest discover -s tests -p "test_train_dataset.py" -v
"""
from __future__ import annotations

import io
import json
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from PIL import Image, ImageChops, ImageStat

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from train import dataset  # noqa: E402
from train import sanitize  # noqa: E402


def make_image(path, size=(200, 160), exif=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    w, h = size
    img = Image.new("RGB", size)
    img.putdata([
        ((x * 37 + y * 17) % 256, (x * 13 + y * 29) % 256, (x * 7 + y * 53) % 256)
        for y in range(h) for x in range(w)
    ])
    if exif:
        ex = Image.Exif()
        ex[0x010F] = "TestCam"
        ex[0x0110] = "ModelX"
        img.save(path, format="JPEG", quality=95, exif=ex)
    else:
        fmt = "PNG" if path.suffix.lower() == ".png" else "JPEG"
        img.save(path, format=fmt, quality=95)
    return path


def make_rec(file="images/kitchen/a.jpg", preset="kitchen", abnormal=True,
             kind="gas", evidence=None, note=None, redact=None):
    rec = {"file": file, "preset": preset, "abnormal": abnormal, "kind": kind}
    if evidence is not None:
        rec["evidence"] = evidence
    if note is not None:
        rec["note"] = note
    if redact is not None:
        rec["redact"] = redact
    return rec


def stddev(img, box=None):
    target = img.crop(box) if box else img
    values = ImageStat.Stat(target).stddev
    return sum(values) / len(values)


def mean_abs_diff(a, b, box=None):
    ta, tb = (a.crop(box), b.crop(box)) if box else (a, b)
    values = ImageStat.Stat(ImageChops.difference(ta, tb)).mean
    return sum(values) / len(values)


class DatasetValidateTest(unittest.TestCase):
    def test_valid_records_and_defaults(self):
        rec = dataset.validate_record(make_rec(
            evidence=[[10, 20, 50, 60]], note="燃气泄漏", redact=[[0, 0, 100, 80]]))
        self.assertEqual(rec["file"], "images/kitchen/a.jpg")
        self.assertEqual(rec["evidence"], [[10, 20, 50, 60]])
        self.assertEqual(rec["redact"], [[0, 0, 100, 80]])
        self.assertEqual(rec["note"], "燃气泄漏")

        normal = dataset.validate_record(make_rec(
            file="images/living/ok-01.png", preset="living", abnormal=False,
            kind="normal", evidence=[]))
        self.assertEqual(normal["kind"], "normal")
        self.assertEqual(normal["evidence"], [])
        self.assertNotIn("note", normal)
        self.assertNotIn("redact", normal)

    def test_validation_errors(self):
        cases = [
            ({"file": "images/kitchen/a.jpg", "preset": "kitchen",
              "abnormal": True, "kind": "gas", "extra": 1}, "未知字段"),
            (make_rec(file="/abs/a.jpg"), "相对路径"),
            (make_rec(file="images/kitchen/../a.jpg"), "相对路径"),
            (make_rec(file="images/kitchen/sub/a.jpg"), None),
            (make_rec(file="images/kitchen/a.gif"), "仅支持"),
            (make_rec(preset="garage"), "preset"),
            (make_rec(file="images/door/a.jpg", preset="kitchen"), "不一致"),
            (make_rec(abnormal=1), "abnormal 必须是布尔值"),
            (make_rec(kind="fire"), "kind 必须是"),
            (make_rec(abnormal=True, kind="normal"), "kind 不能是 normal"),
            (make_rec(abnormal=False, kind="gas"), "kind 必须是 normal"),
            (make_rec(evidence="x"), "evidence 应为数组"),
            (make_rec(evidence=[[1, 2, 3]]), "evidence[0]"),
            (make_rec(evidence=[[1, 2, 3, "a"]]), "坐标必须是数字"),
            (make_rec(evidence=[[1, 2, 3, True]]), "坐标必须是数字"),
            (make_rec(evidence=[[-1, 0, 5, 5]]), "0<=x1<x2"),
            (make_rec(evidence=[[10, 10, 10, 20]]), "0<=x1<x2"),
            (make_rec(evidence=[[10, 20, 5, 30]]), "0<=x1<x2"),
            (make_rec(note=123), "note 必须是字符串"),
            (make_rec(redact=[[5, 5, 5, 10]]), "redact[0]"),
        ]
        for raw, needle in cases:
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError) as ctx:
                    dataset.validate_record(raw, 7)
                msg = str(ctx.exception)
                self.assertIn("第 7 条", msg)
                if needle:
                    self.assertIn(needle, msg)
        with self.assertRaises(ValueError):
            dataset.validate_record(["not", "object"], 2)

    def test_load_annotations_errors_and_roundtrip(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        ann = tmp / "ann.jsonl"
        dataset.write_annotations([
            make_rec(file="images/kitchen/a.jpg", evidence=[[1, 2, 3, 4]]),
            make_rec(file="images/door/b.jpg", preset="door", abnormal=False,
                     kind="normal"),
        ], ann)
        text = ann.read_text(encoding="utf-8")
        self.assertTrue(text.endswith("\n"))
        ann.write_text(text + "\n", encoding="utf-8")
        records = dataset.load_annotations(ann)
        self.assertEqual([r["file"] for r in records],
                         ["images/kitchen/a.jpg", "images/door/b.jpg"])
        self.assertEqual(records[1]["evidence"], [])

        bad_json = tmp / "bad.jsonl"
        bad_json.write_text(json.dumps(make_rec()) + "\nnot-json\n",
                            encoding="utf-8")
        with self.assertRaises(ValueError) as ctx:
            dataset.load_annotations(bad_json)
        self.assertIn("第 2 行不是合法 JSON", str(ctx.exception))

        dup = tmp / "dup.jsonl"
        rec_line = json.dumps(make_rec())
        dup.write_text(rec_line + "\n" + rec_line + "\n", encoding="utf-8")
        with self.assertRaises(ValueError) as ctx:
            dataset.load_annotations(dup)
        self.assertIn("file 重复", str(ctx.exception))

        empty = tmp / "empty.jsonl"
        empty.write_text("\n\n", encoding="utf-8")
        with self.assertRaises(ValueError) as ctx:
            dataset.load_annotations(empty)
        self.assertIn("为空", str(ctx.exception))

    def test_check_images_bounds_and_missing(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        make_image(tmp / "images/kitchen/a.jpg", size=(100, 80))
        ann = tmp / "ann.jsonl"
        dataset.write_annotations([make_rec(evidence=[[10, 10, 90, 70]])], ann)
        records = dataset.load_annotations(ann, data_root=tmp, check_images=True)
        self.assertEqual(len(records), 1)

        dataset.write_annotations([make_rec(evidence=[[10, 10, 101, 70]])], ann)
        with self.assertRaises(ValueError) as ctx:
            dataset.load_annotations(ann, data_root=tmp, check_images=True)
        self.assertIn("超出图片尺寸 100x80", str(ctx.exception))

        dataset.write_annotations([make_rec(file="images/kitchen/missing.jpg")], ann)
        with self.assertRaises(ValueError) as ctx:
            dataset.load_annotations(ann, data_root=tmp, check_images=True)
        self.assertIn("图片不存在", str(ctx.exception))

        junk = tmp / "images/kitchen/junk.jpg"
        junk.write_text("not an image", encoding="utf-8")
        dataset.write_annotations([make_rec(file="images/kitchen/junk.jpg")], ann)
        with self.assertRaises(ValueError) as ctx:
            dataset.load_annotations(ann, data_root=tmp, check_images=True)
        self.assertIn("图片无法读取", str(ctx.exception))


class DatasetSplitSftTest(unittest.TestCase):
    def _records(self):
        recs = []
        specs = [
            ("kitchen", "gas", 9), ("kitchen", "normal", 12),
            ("living", "water", 7), ("living", "normal", 10),
            ("door", "person", 5), ("door", "normal", 8),
            ("table", "item", 4), ("table", "package", 5),
            ("door", "door", 3),
        ]
        for preset, kind, n in specs:
            for i in range(n):
                abnormal = kind != "normal"
                recs.append(make_rec(
                    file="images/%s/%s-%02d.jpg" % (preset, kind, i),
                    preset=preset, abnormal=abnormal, kind=kind,
                    evidence=[[0, 0, 10 + i, 10]] if abnormal else []))
        return recs

    def test_stats(self):
        recs = self._records()
        stats = dataset.dataset_stats(recs)
        self.assertEqual(stats["total"], len(recs))
        self.assertEqual(stats["abnormal"] + stats["normal"], len(recs))
        self.assertEqual(stats["kinds"]["normal"], 30)
        self.assertEqual(stats["kinds"]["gas"], 9)
        self.assertEqual(stats["presets"]["kitchen"]["total"], 21)
        self.assertEqual(stats["presets"]["kitchen"]["abnormal"], 9)
        self.assertEqual(stats["presets"]["table"]["total"], 9)
        expected_boxes = sum(len(r["evidence"]) for r in recs if r["abnormal"])
        self.assertEqual(stats["evidence_boxes"], expected_boxes)
        self.assertAlmostEqual(stats["abnormal_ratio"],
                               round(stats["abnormal"] / len(recs), 4))

    def test_split_deterministic_stratified_and_disjoint(self):
        recs = self._records()
        train, test = dataset.split_records(recs, test_size=30, seed=42)
        self.assertEqual(len(test), 30)
        self.assertEqual(len(train), len(recs) - 30)
        test_files = [r["file"] for r in test]
        train_files = [r["file"] for r in train]
        self.assertFalse(set(test_files) & set(train_files))
        self.assertEqual(set(test_files) | set(train_files),
                         {r["file"] for r in recs})
        self.assertEqual(test_files, sorted(test_files))
        self.assertEqual(train_files, sorted(train_files))

        train2, test2 = dataset.split_records(recs, test_size=30, seed=42)
        self.assertEqual([r["file"] for r in test2], test_files)
        self.assertEqual([r["file"] for r in train2], train_files)
        _, test_other = dataset.split_records(recs, test_size=30, seed=7)
        self.assertNotEqual([r["file"] for r in test_other], test_files)

        strata = {(r["preset"], r["kind"]) for r in recs}
        test_strata = {(r["preset"], r["kind"]) for r in test}
        self.assertEqual(test_strata, strata)
        for preset, kind in strata:
            quota = sum(1 for r in test if (r["preset"], r["kind"]) == (preset, kind))
            self.assertGreaterEqual(quota, 1)

    def test_split_min_one_per_stratum_and_errors(self):
        recs = self._records()
        strata_count = len({(r["preset"], r["kind"]) for r in recs})
        _, test = dataset.split_records(recs, test_size=strata_count, seed=1)
        self.assertEqual(len(test), strata_count)
        self.assertEqual({(r["preset"], r["kind"]) for r in test},
                         {(r["preset"], r["kind"]) for r in recs})
        for preset, kind in {(r["preset"], r["kind"]) for r in recs}:
            self.assertEqual(
                sum(1 for r in test if (r["preset"], r["kind"]) == (preset, kind)), 1)
        with self.assertRaises(ValueError):
            dataset.split_records(recs, test_size=0)
        with self.assertRaises(ValueError):
            dataset.split_records(recs, test_size=len(recs))

    def test_build_sft_and_export(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        make_image(tmp / "images/kitchen/a.jpg", size=(200, 100))
        make_image(tmp / "images/kitchen/b.jpg", size=(200, 100))
        abnormal = dataset.validate_record(make_rec(
            evidence=[[20, 10, 60, 30]], note="厨房有燃气泄漏"))
        ex = dataset.build_sft_example(abnormal, tmp)
        self.assertEqual(ex["image"], "images/kitchen/a.jpg")
        self.assertIn("只输出 JSON", ex["prompt"])
        answer = json.loads(ex["answer"])
        self.assertEqual(answer["abnormal"], True)
        self.assertEqual(answer["kind"], "gas")
        self.assertEqual(answer["conclusion"], "厨房有燃气泄漏")
        self.assertEqual(answer["evidence"], [{"bbox": [0.1, 0.1, 0.2, 0.2], "label": "gas"}])

        default_note = dataset.build_sft_example(
            dataset.validate_record(make_rec(evidence=[[0, 0, 20, 20]])), tmp)
        self.assertEqual(json.loads(default_note["answer"])["conclusion"],
                         "发现 gas 类异常")
        normal = dataset.build_sft_example(
            dataset.validate_record(make_rec(
                file="images/kitchen/b.jpg", abnormal=False, kind="normal")), tmp)
        normal_answer = json.loads(normal["answer"])
        self.assertEqual(normal_answer["conclusion"], "画面无异常")
        self.assertEqual(normal_answer["evidence"], [])
        self.assertFalse(normal_answer["abnormal"])

        out = tmp / "sft.jsonl"
        count = dataset.export_sft([abnormal, dataset.validate_record(make_rec(
            file="images/kitchen/b.jpg", abnormal=False, kind="normal"))], tmp, out)
        self.assertEqual(count, 2)
        rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertEqual(set(row), {"image", "prompt", "answer"})
            json.loads(row["answer"])
        with self.assertRaises(ValueError):
            dataset.build_sft_example(
                dataset.validate_record(make_rec(file="images/kitchen/none.jpg")), tmp)


class DatasetCLITest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        make_image(self.tmp / "images/kitchen/a.jpg", size=(100, 80))
        make_image(self.tmp / "images/door/b.jpg", size=(100, 80))
        self.ann = self.tmp / "ann.jsonl"
        dataset.write_annotations([
            make_rec(evidence=[[0, 0, 50, 50]]),
            make_rec(file="images/door/b.jpg", preset="door", abnormal=False,
                     kind="normal", evidence=[]),
        ], self.ann)

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = dataset.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_cli_validate_stats_split_sft(self):
        code, out, _ = self.run_cli(["validate", "--annotations", str(self.ann)])
        self.assertEqual(code, 0)
        self.assertIn("校验通过：2 条标注", out)

        code, out, _ = self.run_cli(["validate", "--annotations", str(self.ann),
                                     "--data-root", str(self.tmp), "--check-images"])
        self.assertEqual(code, 0)

        code, out, _ = self.run_cli(["stats", "--annotations", str(self.ann)])
        self.assertEqual(code, 0)
        self.assertIn("样本总数 2", out)
        self.assertIn("kitchen", out)
        self.assertIn("gas 1", out)

        train_out, test_out = self.tmp / "train.jsonl", self.tmp / "test.jsonl"
        code, out, _ = self.run_cli(["split", "--annotations", str(self.ann),
                                     "--test-size", "1", "--seed", "3",
                                     "--train-out", str(train_out),
                                     "--test-out", str(test_out)])
        self.assertEqual(code, 0)
        self.assertIn("训练 1", out)
        self.assertIn("测试 1", out)
        self.assertEqual(len(dataset.load_annotations(train_out)), 1)
        self.assertEqual(len(dataset.load_annotations(test_out)), 1)

        code, out, err = self.run_cli(["sft", "--annotations", str(self.ann),
                                       "--out", str(self.tmp / "sft.jsonl")])
        self.assertEqual(code, 1)
        self.assertIn("需要 --data-root", err)

        code, out, _ = self.run_cli(["sft", "--annotations", str(self.ann),
                                     "--data-root", str(self.tmp),
                                     "--out", str(self.tmp / "sft.jsonl")])
        self.assertEqual(code, 0)
        self.assertIn("已导出 2 条 SFT 样本", out)
        self.assertEqual(len((self.tmp / "sft.jsonl").read_text(
            encoding="utf-8").splitlines()), 2)

    def test_cli_invalid_returns_1(self):
        bad = self.tmp / "bad.jsonl"
        bad.write_text('{"file": "images/kitchen/a.jpg"}\n', encoding="utf-8")
        code, out, err = self.run_cli(["validate", "--annotations", str(bad)])
        self.assertEqual(code, 1)
        self.assertIn("错误：", err)
        self.assertEqual(out, "")

        code, out, err = self.run_cli(["split", "--annotations", str(self.ann),
                                       "--test-size", "2",
                                       "--train-out", str(self.tmp / "t.jsonl"),
                                       "--test-out", str(self.tmp / "e.jsonl")])
        self.assertEqual(code, 1)
        self.assertIn("错误：", err)


class SanitizeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.src_root = self.tmp / "raw"
        self.dst_root = self.tmp / "clean"

    def test_mosaic_and_blur_region_outside_untouched(self):
        rel = "images/kitchen/a.jpg"
        src = make_image(self.src_root / rel)
        box = (40, 20, 136, 116)
        with Image.open(src) as im:
            original = im.convert("RGB")
        inside_before = stddev(original, box)
        outside_before = stddev(original, (0, 0, 200, 20))
        for method in ("mosaic", "blur"):
            dst = self.dst_root / method / "a.jpg"
            info = sanitize.sanitize_image(src, dst, boxes=[box], method=method)
            self.assertEqual(info["size"], [200, 160])
            self.assertEqual(info["manual_boxes"], 1)
            self.assertEqual(info["face_boxes"], 0)
            self.assertEqual(info["boxes"], 1)
            with Image.open(dst) as im:
                out = im.convert("RGB")
                self.assertEqual(out.size, (200, 160))
            self.assertLess(stddev(out, box), inside_before * 0.5, method)
            self.assertGreater(mean_abs_diff(original, out, box), 12.0, method)
            self.assertLess(mean_abs_diff(original, out, (0, 0, 200, 20)), 12.0, method)
            self.assertLess(abs(stddev(out, (0, 0, 200, 20)) - outside_before), 12.0, method)

    def test_exif_removed_and_source_untouched(self):
        rel = "images/door/face.jpg"
        src = make_image(self.src_root / rel, exif=True)
        with Image.open(src) as im:
            self.assertEqual(im.getexif().get(0x010F), "TestCam")
        before = src.read_bytes()
        dst = self.dst_root / rel
        info = sanitize.sanitize_image(src, dst, boxes=[[10, 10, 60, 60]])
        self.assertEqual(info["boxes"], 1)
        self.assertEqual(src.read_bytes(), before)
        with Image.open(dst) as im:
            self.assertEqual(len(im.getexif()), 0)
            self.assertNotIn(0x010F, im.getexif())

        with self.assertRaises(ValueError):
            sanitize.sanitize_image(src, src)
        with self.assertRaises(ValueError):
            sanitize.sanitize_image(src, self.dst_root / "x.jpg", method="pixelate")
        with self.assertRaises(ValueError):
            sanitize.sanitize_image(self.src_root / "missing.jpg", self.dst_root / "x.jpg")

    def test_auto_face_uses_detector_and_clamps_boxes(self):
        rel = "images/living/p.jpg"
        src = make_image(self.src_root / rel)
        dst = self.dst_root / rel
        seen = []

        def detector(img):
            seen.append(img.size)
            return [[-20, 10, 60, 60], [150, 80, 320, 240], [30, 30, 30, 30]]

        info = sanitize.sanitize_image(
            src, dst, boxes=[[100, 100, 140, 140]], method="mosaic",
            auto_face=True, detector=detector)
        self.assertEqual(seen, [(200, 160)])
        self.assertEqual(info["manual_boxes"], 1)
        self.assertEqual(info["face_boxes"], 2)
        self.assertEqual(info["boxes"], 3)
        with Image.open(src) as im:
            original = im.convert("RGB")
        with Image.open(dst) as im:
            out = im.convert("RGB")
        self.assertGreater(mean_abs_diff(original, out, (0, 10, 60, 60)), 12.0)
        self.assertGreater(mean_abs_diff(original, out, (150, 80, 200, 160)), 12.0)

    def test_detect_faces_reports_missing_opencv(self):
        img = Image.new("RGB", (64, 64), (128, 128, 128))
        with mock.patch.dict(sys.modules, {"cv2": None, "numpy": None}):
            with self.assertRaises(RuntimeError) as ctx:
                sanitize.detect_faces(img)
        self.assertIn("--auto-face", str(ctx.exception))

    def test_sanitize_dataset_drops_redact_and_cli(self):
        records = [
            dataset.validate_record(make_rec(
                file="images/kitchen/gas.jpg", evidence=[[10, 10, 50, 50]],
                redact=[[100, 100, 140, 140]], note="燃气")),
            dataset.validate_record(make_rec(
                file="images/door/d.jpg", preset="door", abnormal=False,
                kind="normal", evidence=[])),
        ]
        make_image(self.src_root / "images/kitchen/gas.jpg")
        make_image(self.src_root / "images/door/d.jpg")
        ann = self.tmp / "ann.jsonl"
        dataset.write_annotations(records, ann)

        clean, summary = sanitize.sanitize_dataset(
            records, self.src_root, self.tmp / "clean2", method="blur")
        self.assertEqual(summary, {"images": 2, "manual_boxes": 1, "face_boxes": 0,
                                   "boxes": 1})
        self.assertNotIn("redact", clean[0])
        self.assertEqual(clean[0]["evidence"], [[10, 10, 50, 50]])
        self.assertTrue((self.tmp / "clean2/images/kitchen/gas.jpg").is_file())

        out_ann = self.tmp / "clean.jsonl"
        argv = ["--annotations", str(ann), "--src-root", str(self.src_root),
                "--dst-root", str(self.dst_root), "--method", "mosaic",
                "--out-annotations", str(out_ann)]
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = sanitize.main(argv)
        self.assertEqual(code, 0)
        self.assertIn("已脱敏 2 张", out.getvalue())
        self.assertTrue((self.dst_root / "images/door/d.jpg").is_file())
        cleaned = dataset.load_annotations(out_ann)
        self.assertTrue(all("redact" not in r for r in cleaned))

        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = sanitize.main(["--annotations", str(ann),
                                  "--src-root", str(self.src_root),
                                  "--dst-root", str(self.src_root)])
        self.assertEqual(code, 1)
        self.assertIn("不能覆盖原图", err.getvalue())

        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = sanitize.main(["--annotations", str(self.tmp / "missing.jsonl"),
                                  "--src-root", str(self.src_root),
                                  "--dst-root", str(self.dst_root)])
        self.assertEqual(code, 1)
        self.assertIn("错误：", err.getvalue())


if __name__ == "__main__":
    unittest.main()
