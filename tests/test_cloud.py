"""真实云端封装 LLMCloud 的解析与脱敏测试。

运行：python -m unittest discover -s tests -p "test_cloud.py" -v
"""
from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.cloud import LLMCloud, _extract_json, _normalize_bbox, _parse_ocr_fields  # noqa: E402
from agent.llm.base import ChatResult  # noqa: E402
from agent.tools.registry import ToolError  # noqa: E402


class _FakeClient:
    def __init__(self, content):
        self.content = content
        self.calls = []

    def chat_vision(self, question, images, model=None, system=""):
        self.calls.append({"question": question, "images": images, "model": model,
                           "system": system})
        return ChatResult(content=self.content, model=model or "")


class BboxNormalizeTest(unittest.TestCase):
    def test_llm_bbox_0_1000_xyxy_to_normalized_xywh(self):
        self.assertEqual(_normalize_bbox([327, 684, 877, 998]), [0.327, 0.684, 0.55, 0.314])

    def test_normalized_xywh_kept(self):
        self.assertEqual(_normalize_bbox([0.48, 0.62, 0.3, 0.24]), [0.48, 0.62, 0.3, 0.24])
        self.assertEqual(_normalize_bbox([0.3, 0.4, 0.8, 0.9]), [0.3, 0.4, 0.5, 0.5])


class ExtractJsonTest(unittest.TestCase):
    def test_repairs_missing_comma_between_fields(self):
        text = '{"conclusion": "有杯子" "confidence": 0.8}'
        self.assertEqual(_extract_json(text), {"conclusion": "有杯子", "confidence": 0.8})

    def test_repairs_missing_comma_between_objects(self):
        text = ('{"evidence": [{"label": "a", "bbox": [1,2,3,4]} '
                '{"label": "b", "bbox": [1,2,3,4]}]}')
        out = _extract_json(text)
        self.assertEqual([e["label"] for e in out["evidence"]], ["a", "b"])

    def test_repairs_raw_newline_inside_string(self):
        text = '{"description": "第一行\n第二行", "abnormal": false}'
        self.assertEqual(_extract_json(text), {"description": "第一行\n第二行", "abnormal": False})

    def test_ignores_prose_and_trailing_commas(self):
        text = '结果如下：\n```json\n{"conclusion": "无", "evidence": [],}\n```\n备注：{忽略}'
        self.assertEqual(_extract_json(text), {"conclusion": "无", "evidence": []})

    def test_repairs_missing_colon_after_key(self):
        text = '{"conclusion" "有杯子", "confidence": 0.8}'
        self.assertEqual(_extract_json(text), {"conclusion": "有杯子", "confidence": 0.8})

    def test_repairs_multiple_issues_together(self):
        text = '{"conclusion": "第一行\n第二行" "confidence": 0.8,}'
        self.assertEqual(_extract_json(text),
                         {"conclusion": "第一行\n第二行", "confidence": 0.8})

    def test_unparseable_raises_tool_error(self):
        with self.assertRaises(ToolError):
            _extract_json("这里没有 JSON")
        with self.assertRaises(ToolError):
            _extract_json('{"conclusion": "看见"红色"杯子"}')


class OcrParseTest(unittest.TestCase):
    def test_json_fields(self):
        self.assertEqual(_parse_ocr_fields('{"fields": {"收件人": "张三", "电话": "13800001234"}}'),
                         {"收件人": "张三", "电话": "13800001234"})

    def test_plain_text_fallback(self):
        text = "快递面单\n收件人：张三\n电话：13800001234\n房间：厨房"
        self.assertEqual(_parse_ocr_fields(text),
                         {"收件人": "张三", "电话": "13800001234", "房间": "厨房"})

    def test_medicine_image_placeholder_is_ignored(self):
        with self.assertRaises(ToolError):
            _parse_ocr_fields("![image]()", doc_type="medicine")

    def test_markdown_medicine_heading_becomes_drug_name(self):
        text = "## 布洛芬缓释胶囊\n\n规格：0.3g\n\n用法用量：口服，一次1粒"
        self.assertEqual(_parse_ocr_fields(text, doc_type="medicine"),
                         {"药名": "布洛芬缓释胶囊", "规格": "0.3g",
                          "用法用量": "口服，一次1粒"})

    def test_markdown_plain_medicine_title_becomes_drug_name(self):
        text = "**布洛芬缓释胶囊**\n规格：0.3g"
        self.assertEqual(_parse_ocr_fields(text, doc_type="medicine"),
                         {"药名": "布洛芬缓释胶囊", "规格": "0.3g"})

    def test_medicine_picks_drug_name_over_stray_headings(self):
        text = ("# 坚持就是胜利!\n\n# 优五速®\n非布司他片\n\nSHANXI UNIVERSITY\n\n"
                "教授教授\n\n![image]()")
        self.assertEqual(_parse_ocr_fields(text, doc_type="medicine"),
                         {"药名": "非布司他片"})

    def test_unparseable_raises(self):
        with self.assertRaises(ToolError):
            _parse_ocr_fields("看不清")

    def test_ocr_extract_redacts_fallback_fields(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            frame_path = tmp / "frame.jpg"
            frame_path.write_bytes(b"\xff\xd8\xff\xd9")
            cloud = LLMCloud(_FakeClient("收件人：张三\n电话：13800001234\n房间：厨房"), ocr_model="MiniCPM-OCR-1.0")
            out = cloud.ocr_extract({"id": "f1", "path": str(frame_path)}, ["收件人", "电话", "房间"])
            self.assertTrue(out["redacted"])
            self.assertEqual(out["fields"], {"收件人": "张*", "电话": "138****1234", "房间": "厨房"})
            self.assertEqual(out["backend"], "llm")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class MedicineOcrTest(unittest.TestCase):
    def test_ocr_medicine_uses_med_prompt_and_parses_fields(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            frame_path = tmp / "box.jpg"
            frame_path.write_bytes(b"\xff\xd8\xff\xd9")
            content = ('{"fields": {"药名": "布洛芬缓释胶囊", "规格": "0.3g",'
                       ' "用法用量": "口服，一次1粒"}}')
            client = _FakeClient(content)
            cloud = LLMCloud(client, ocr_model="MiniCPM-OCR-1.0")
            out = cloud.ocr_extract({"id": "f1", "path": str(frame_path)},
                                    ["药名", "规格", "用法用量"], doc_type="medicine")
            self.assertIn("药盒标签识别器", client.calls[-1]["system"])
            self.assertIn("药盒", client.calls[-1]["question"])
            self.assertEqual(out["fields"], {"药名": "布洛芬缓释胶囊", "规格": "0.3g",
                                             "用法用量": "口服，一次1粒"})
            self.assertEqual(out["doc_type"], "medicine")
            self.assertTrue(out["redacted"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_ocr_medicine_crops_when_full_frame_returns_placeholder(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            from PIL import Image

            frame_path = tmp / "box.jpg"
            Image.new("RGB", (640, 480), (180, 180, 180)).save(frame_path, "JPEG")
            client = _StagedClient(["![image]()", "![image]()\n\n非布司他片"])
            cloud = LLMCloud(client, ocr_model="MiniCPM-OCR-1.0")
            out = cloud.ocr_extract({"id": "f1", "path": str(frame_path)},
                                    ["药名", "规格", "用法用量"], doc_type="medicine")
            self.assertEqual(out["fields"], {"药名": "非布司他片"})
            self.assertEqual(out.get("crop"), "中间")
            self.assertEqual(len(client.calls), 5)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_ocr_medicine_crop_overrides_garbage_full_frame(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            from PIL import Image

            frame_path = tmp / "box.jpg"
            Image.new("RGB", (640, 480), (180, 180, 180)).save(frame_path, "JPEG")
            client = _StagedClient(["# 户家", "非布司他", "非布司他", "## 非布司他片\n\n![image]()"])
            cloud = LLMCloud(client, ocr_model="MiniCPM-OCR-1.0")
            out = cloud.ocr_extract({"id": "f1", "path": str(frame_path)},
                                    ["药名", "规格", "用法用量"], doc_type="medicine")
            self.assertEqual(out["fields"], {"药名": "非布司他片"})
            self.assertEqual(out.get("crop"), "中带")
            self.assertEqual(len(client.calls), 5)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_ocr_medicine_keeps_full_frame_when_it_has_more_fields(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            from PIL import Image

            frame_path = tmp / "box.jpg"
            Image.new("RGB", (640, 480), (180, 180, 180)).save(frame_path, "JPEG")
            full = '{"fields": {"药名": "布洛芬缓释胶囊", "规格": "0.3g", "用法用量": "口服"}}'
            client = _StagedClient([full, "布洛芬缓释胶囊"])
            cloud = LLMCloud(client, ocr_model="MiniCPM-OCR-1.0")
            out = cloud.ocr_extract({"id": "f1", "path": str(frame_path)},
                                    ["药名", "规格", "用法用量"], doc_type="medicine")
            self.assertEqual(out["fields"], {"药名": "布洛芬缓释胶囊", "规格": "0.3g",
                                             "用法用量": "口服"})
            self.assertNotIn("crop", out)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_ocr_medicine_raises_when_all_crops_are_placeholders(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            from PIL import Image

            frame_path = tmp / "box.jpg"
            Image.new("RGB", (640, 480), (180, 180, 180)).save(frame_path, "JPEG")
            client = _StagedClient(["![image]()"])
            cloud = LLMCloud(client, ocr_model="MiniCPM-OCR-1.0")
            with self.assertRaises(ToolError):
                cloud.ocr_extract({"id": "f1", "path": str(frame_path)},
                                  ["药名", "规格", "用法用量"], doc_type="medicine")
            self.assertEqual(len(client.calls), 5)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class _StagedClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def chat_vision(self, question, images, model=None, system=""):
        self.calls.append((question, len(images)))
        content = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        return ChatResult(content=content, model=model or "")


_NEG = ('{"conclusion": "画面中没有剃须刀", "description": "无", "abnormal": false,'
        ' "confidence": 0.0, "inconclusive": false, "evidence": []}')
_HIT = ('{"conclusion": "左下角有电动剃须刀", "description": "位于左下角", "abnormal": false,'
        ' "confidence": 0.8, "inconclusive": false,'
        ' "evidence": [{"label": "电动剃须刀", "bbox": [0.1, 0.5, 0.3, 0.3]}]}')


def _make_frame(tmp):
    from PIL import Image
    path = tmp / "frame.jpg"
    Image.new("RGB", (640, 480), (200, 200, 200)).save(path)
    return {"id": "f1", "path": str(path), "preset": "home"}


class VisionRecheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_miss_triggers_corner_crop_and_maps_bbox_back(self):
        client = _StagedClient([_NEG, _HIT])
        cloud = LLMCloud(client, vision_model="MiniCPM-V-4.7-1B")
        out = cloud.vision_judge("有没有剃须刀？", [_make_frame(self.tmp)], evidence=True)
        self.assertEqual(len(client.calls), 5)
        self.assertIn("左下角附近裁出的局部放大图", client.calls[1][0])
        self.assertEqual(out["confidence"], 0.8)
        self.assertEqual(out["evidence"][0]["bbox"], [0.055, 0.725, 0.165, 0.165])
        self.assertEqual(out["evidence"][0]["label"], "电动剃须刀")
        self.assertEqual(out["evidence"][0]["frame_id"], "f1")
        self.assertEqual(out["recheck"]["hit"], True)
        self.assertEqual(out["recheck"]["region"], "左下角")
        self.assertEqual(out["recheck"]["regions_tried"],
                         ["左下角", "右下角", "左上角", "右上角"])

    def test_recheck_prefers_corner_matching_target_over_first_hit(self):
        white = ('{"conclusion": "左下角附近疑似白色容器，可能含红色药瓶",'
                 ' "description": "位于左下角", "abnormal": false,'
                 ' "confidence": 0.8, "inconclusive": false,'
                 ' "evidence": [{"label": "白色容器", "bbox": [0.1, 0.5, 0.3, 0.3]}]}')
        red = ('{"conclusion": "右上角有红色药瓶", "description": "位于右上角边缘",'
               ' "abnormal": false, "confidence": 0.7, "inconclusive": false,'
               ' "evidence": [{"label": "红色药瓶", "bbox": [0.2, 0.2, 0.4, 0.4]}]}')
        client = _StagedClient([_NEG, white, _NEG, _NEG, red])
        cloud = LLMCloud(client, vision_model="MiniCPM-V-4.7-1B")
        out = cloud.vision_judge("画面里有没有红色药瓶？在什么位置？",
                                 [_make_frame(self.tmp)], evidence=True)
        self.assertEqual(len(client.calls), 5)
        self.assertEqual(out["recheck"]["hit"], True)
        self.assertEqual(out["recheck"]["region"], "右上角")
        self.assertEqual(out["evidence"][0]["label"], "红色药瓶")
        self.assertEqual(out["evidence"][0]["bbox"], [0.56, 0.11, 0.22, 0.22])

    def test_all_four_corners_miss_keeps_original_conclusion(self):
        client = _StagedClient([_NEG])
        cloud = LLMCloud(client, vision_model="MiniCPM-V-4.7-1B")
        out = cloud.vision_judge("有没有剃须刀？", [_make_frame(self.tmp)], evidence=True)
        self.assertEqual(len(client.calls), 5)
        self.assertEqual(out["conclusion"], "画面中没有剃须刀")
        self.assertEqual(out["evidence"], [])
        self.assertEqual(out["recheck"],
                         {"triggered": True, "hit": False,
                          "regions_tried": ["左下角", "右下角", "左上角", "右上角"]})

    def test_existing_bbox_skips_recheck(self):
        client = _StagedClient([_HIT])
        cloud = LLMCloud(client, vision_model="MiniCPM-V-4.7-1B")
        out = cloud.vision_judge("有没有剃须刀？", [_make_frame(self.tmp)], evidence=True)
        self.assertEqual(len(client.calls), 1)
        self.assertNotIn("recheck", out)
        self.assertEqual(out["evidence"][0]["bbox"], [0.1, 0.5, 0.3, 0.3])

    def test_inconclusive_with_bbox_still_rechecks(self):
        unsure = ('{"conclusion": "不确定", "description": "被遮挡", "abnormal": false,'
                  ' "confidence": 0.3, "inconclusive": true,'
                  ' "evidence": [{"label": "疑似", "bbox": [0.2, 0.2, 0.1, 0.1]}]}')
        client = _StagedClient([unsure, _NEG])
        cloud = LLMCloud(client, vision_model="MiniCPM-V-4.7-1B")
        out = cloud.vision_judge("有没有剃须刀？", [_make_frame(self.tmp)], evidence=True)
        self.assertEqual(len(client.calls), 5)
        self.assertEqual(out["recheck"]["hit"], False)


if __name__ == "__main__":
    unittest.main()
