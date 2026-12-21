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

from agent.cloud import LLMCloud, _parse_ocr_fields  # noqa: E402
from agent.llm.base import ChatResult  # noqa: E402
from agent.tools.registry import ToolError  # noqa: E402


class _FakeClient:
    def __init__(self, content):
        self.content = content

    def chat_vision(self, question, images, model=None, system=""):
        return ChatResult(content=self.content, model=model or "")


class OcrParseTest(unittest.TestCase):
    def test_json_fields(self):
        self.assertEqual(_parse_ocr_fields('{"fields": {"收件人": "张三", "电话": "13800001234"}}'),
                         {"收件人": "张三", "电话": "13800001234"})

    def test_plain_text_fallback(self):
        text = "快递面单\n收件人：张三\n电话：13800001234\n房间：厨房"
        self.assertEqual(_parse_ocr_fields(text),
                         {"收件人": "张三", "电话": "13800001234", "房间": "厨房"})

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


if __name__ == "__main__":
    unittest.main()
