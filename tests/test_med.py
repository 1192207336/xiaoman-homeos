"""P0-2 药盒防误服闭环测试：规则核验、SQLite 用药日志、编排流程与降级。"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.config import Config  # noqa: E402
from agent.med import build_alert, build_card, normalize_rule, spoken_text, verify_medication  # noqa: E402
from agent.med_demo import run_med_check  # noqa: E402
from agent.memory import EventStore  # noqa: E402
from agent.tools.builtin import build_registry  # noqa: E402
from agent.tools.registry import ToolError  # noqa: E402


class MedRuleTest(unittest.TestCase):
    def test_generic_name_and_dose_match(self):
        out = verify_medication({"药名": "布洛芬缓释胶囊", "规格": "0.3g"},
                                {"name": "布洛芬", "dose": "0.3g"})
        self.assertEqual(out["verdict"], "match")
        self.assertTrue(out["dose_ok"])
        self.assertEqual(out["observed_name"], "布洛芬缓释胶囊")
        self.assertEqual(out["observed_dose"], "0.3g")

    def test_brand_alias_matches(self):
        out = verify_medication({"药名": "芬必得布洛芬缓释胶囊"}, "布洛芬")
        self.assertEqual(out["verdict"], "match")
        self.assertTrue(out["matched_alias"])

    def test_wrong_medicine_is_mismatch(self):
        out = verify_medication({"药名": "维生素C", "规格": "100mg"}, "布洛芬")
        self.assertEqual(out["verdict"], "mismatch")
        self.assertTrue(any("药名不符" in r for r in out["reasons"]))

    def test_empty_or_too_short_name_is_uncertain(self):
        self.assertEqual(verify_medication({}, "布洛芬")["verdict"], "uncertain")
        self.assertEqual(verify_medication({"药名": "布"}, "布洛芬")["verdict"], "uncertain")

    def test_required_dose_missing_turns_uncertain(self):
        out = verify_medication({"药名": "布洛芬缓释胶囊"}, {"name": "布洛芬", "dose": "0.3g"})
        self.assertEqual(out["verdict"], "uncertain")
        self.assertFalse(out["dose_ok"])
        self.assertTrue(any("剂量" in r for r in out["reasons"]))

    def test_dose_alias_matches_mg_equivalent(self):
        out = verify_medication({"药名": "布洛芬缓释胶囊", "规格": "300mg"},
                                {"name": "布洛芬", "dose": "0.3g",
                                 "dose_aliases": ["0.3g", "300mg"]})
        self.assertEqual(out["verdict"], "match")
        self.assertTrue(out["dose_ok"])

    def test_rule_normalization_merges_common_aliases(self):
        rule = normalize_rule({"name": "布洛芬", "aliases": "芬必得，布洛芬片"})
        self.assertIn("芬必得", rule["aliases"])
        self.assertIn("布洛芬缓释胶囊", rule["aliases"])
        self.assertEqual(rule["aliases"].count("芬必得"), 1)

    def test_cards_and_spoken_text(self):
        match = build_card({"verdict": "match", "expected": "布洛芬",
                            "observed_name": "布洛芬缓释胶囊", "observed_dose": "0.3g"})
        self.assertEqual(match["theme"], "ok")
        self.assertEqual(match["buttons"], ["已服药", "稍后提醒"])
        mismatch = build_card({"verdict": "mismatch", "expected": "布洛芬",
                               "observed_name": "维生素C", "observed_dose": ""})
        self.assertEqual(mismatch["theme"], "danger")
        self.assertEqual(mismatch["buttons"], [])
        self.assertIn("拿错", spoken_text({"verdict": "mismatch", "expected": "布洛芬",
                                          "observed_name": "维生素C"}))
        self.assertIn("不要服用", spoken_text({"verdict": "uncertain", "expected": "布洛芬",
                                              "observed_name": ""}))

    def test_build_alert_maps_red_yellow_and_green(self):
        mismatch = build_alert({"verdict": "mismatch", "expected": "布洛芬",
                                "observed_name": "维生素C"}, False)
        self.assertEqual((mismatch["color"], mismatch["level"]), ("red", "urgent"))
        self.assertIn("拿错药盒", mismatch["title"])
        self.assertIn("维生素C", mismatch["body"])
        self.assertIn("布洛芬", mismatch["body"])

        uncertain = build_alert({"verdict": "uncertain", "expected": "布洛芬",
                                 "observed_name": "", "reasons": ["没有识别到药名"]}, False)
        self.assertEqual((uncertain["color"], uncertain["level"]), ("red", "urgent"))
        self.assertIn("无法确认", uncertain["title"])
        self.assertIn("没有识别到药名", uncertain["body"])

        timeout = build_alert({"verdict": "match", "expected": "布洛芬",
                               "observed_name": "布洛芬缓释胶囊"}, False,
                              {"source": "timeout", "timed_out": True, "button": ""})
        self.assertEqual((timeout["color"], timeout["level"]), ("yellow", "warn"))
        self.assertIn("未确认服药", timeout["title"])
        self.assertIn("超时", timeout["body"])

        later = build_alert({"verdict": "match", "expected": "布洛芬",
                             "observed_name": "布洛芬缓释胶囊"}, False,
                            {"source": "touch", "timed_out": False, "button": "稍后提醒"})
        self.assertIn("稍后提醒", later["body"])

        self.assertIsNone(build_alert({"verdict": "match", "expected": "布洛芬",
                                       "observed_name": "布洛芬缓释胶囊"}, True))


class MedLogStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = EventStore(self.tmp / "events.db")

    def tearDown(self):
        self.store.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_add_read_list_and_privacy_cleanup(self):
        ts = datetime(2026, 12, 25, 8, 0, 0)
        eid = self.store.add(ts=ts, room="table", kind="med_mismatch",
                             summary="拿错药盒：识别到维生素C", entity="布洛芬",
                             frame_path="/tmp/f.jpg", ocr_text="药名=维生素C")
        mid = self.store.add_med_log(
            ts=ts, verdict="mismatch", expected="布洛芬", observed_name="维生素C",
            dose="100mg", rule={"name": "布洛芬"},
            ocr_fields={"药名": "维生素C", "规格": "100mg"}, confirmed=False,
            confirm_source="not_required", event_id=eid, frame_path="/tmp/f.jpg",
            spoken_text="拿错了，这是维生素C，不是布洛芬。请不要服用。", room="table")
        logs = self.store.med_logs()
        self.assertEqual(len(logs), 1)
        log = logs[0]
        self.assertEqual(log["id"], mid)
        self.assertEqual(log["verdict"], "mismatch")
        self.assertEqual(log["expected"], "布洛芬")
        self.assertEqual(log["observed_name"], "维生素C")
        self.assertEqual(log["ocr_fields"], {"药名": "维生素C", "规格": "100mg"})
        self.assertEqual(log["rule"], {"name": "布洛芬"})
        self.assertFalse(log["confirmed"])
        self.assertEqual(log["event_id"], eid)
        self.assertEqual(self.store.get_med_log(mid)["spoken_text"], log["spoken_text"])
        self.assertEqual(self.store.stats()["med_logs"], 1)

        self.store.delete_room("table")
        self.assertEqual(self.store.med_logs(), [])
        self.assertEqual(self.store.all(10), [])


class FakeBackend:
    def __init__(self, frame_path, ui_event=None):
        self.frame_path = frame_path
        self.ui_event = ui_event
        self.screens = []
        self.wavs = []
        self.speeches = []
        self.ui_calls = 0

    def camera_capture(self, preset, burst=1):
        return {"frames": [{"id": "f1", "path": self.frame_path, "preset": preset}],
                "preset": preset}

    def screen_show(self, title, body, buttons, image=None, bbox=None, label="",
                    theme="dark"):
        self.screens.append({"title": title, "body": body, "buttons": list(buttons),
                             "theme": theme, "image": image})
        return {"rendered": True, "image": bool(image), "theme": theme}

    def ui_wait_confirm(self, timeout=15.0, buttons=None, allow_imu=True):
        self.ui_calls += 1
        if self.ui_event is not None:
            return dict(self.ui_event)
        return {"confirmed": False, "source": "timeout", "button": "",
                "x": 0, "y": 0, "elapsed_s": 0.0, "timed_out": True}

    def speaker_play_wav(self, wav):
        self.wavs.append(bytes(wav))
        return {"ok": True, "bytes": len(wav), "mode": "voxcpm2_online"}

    def speaker_speak(self, text):
        self.speeches.append(text)
        return {"ok": True}


class FakeCloud:
    def __init__(self, fields=None, error="", tts_error=False):
        self.fields = fields or {}
        self.error = error
        self.tts_error = tts_error
        self.calls = []

    def ocr_extract(self, frame, fields, doc_type=""):
        self.calls.append({"frame": frame.get("id"), "fields": list(fields),
                           "doc_type": doc_type})
        if self.error:
            raise ToolError(self.error)
        return {"fields": dict(self.fields), "redacted": True, "confidence": 0.9,
                "backend": "fake", "doc_type": doc_type}

    def tts_synthesize(self, text):
        if self.tts_error:
            raise ToolError("语音合成失败: 离线")
        return b"RIFF\x00\x00\x00\x00WAVEfmt " + b"\x00" * 20


class MedDemoFlowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.frame = self.tmp / "frame.jpg"
        self.frame.write_bytes(b"\xff\xd8\xff\xd9")
        self.store = EventStore(self.tmp / "events.db")
        self.ts = datetime(2026, 12, 25, 8, 0, 0)

    def tearDown(self):
        self.store.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, backend, cloud, rule, **kw):
        return run_med_check(backend, cloud, self.store, rule,
                             now_fn=lambda: self.ts, preset="home",
                             confirm_timeout=5.0, **kw)

    def _notifications(self):
        path = self.tmp / "notifications.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()]

    def test_match_then_touch_confirm_writes_event_and_med_log(self):
        backend = FakeBackend(str(self.frame), ui_event={
            "confirmed": True, "source": "touch", "button": "已服药",
            "x": 80, "y": 420, "elapsed_s": 0.4, "timed_out": False})
        cloud = FakeCloud({"药名": "布洛芬缓释胶囊", "规格": "0.3g"})
        res = self._run(backend, cloud, {"name": "布洛芬", "dose": "0.3g"})

        self.assertEqual(cloud.calls[0]["doc_type"], "medicine")
        self.assertEqual(res["verification"]["verdict"], "match")
        self.assertTrue(res["confirmed"])
        self.assertEqual(backend.screens[0]["theme"], "ok")
        self.assertEqual(backend.screens[0]["buttons"], ["已服药", "稍后提醒"])
        self.assertTrue(any(s["title"] == "已记录服药" for s in backend.screens))
        self.assertTrue(backend.wavs)
        self.assertEqual(res["speak"]["mode"], "voxcpm2_online")
        self.assertIn("核对通过", res["speak"]["text"])

        logs = self.store.med_logs(5)
        self.assertEqual(len(logs), 1)
        self.assertTrue(logs[0]["confirmed"])
        self.assertEqual(logs[0]["confirm_source"], "touch")
        self.assertEqual(logs[0]["confirm_button"], "已服药")
        self.assertEqual(logs[0]["ocr_fields"]["药名"], "布洛芬缓释胶囊")
        self.assertEqual(logs[0]["rule"]["dose"], "0.3g")

        events = self.store.all(5)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].kind, "med")
        self.assertIn("已确认服药：布洛芬", events[0].summary)
        self.assertEqual(events[0].frame_path, str(self.frame))
        self.assertEqual(events[0].event_id, res["event_id"])

    def test_mismatch_shows_red_card_blocks_confirm_and_logs(self):
        backend = FakeBackend(str(self.frame), ui_event={"confirmed": True})
        cloud = FakeCloud({"药名": "维生素C", "规格": "100mg"})
        res = self._run(backend, cloud, "布洛芬")

        self.assertEqual(res["verification"]["verdict"], "mismatch")
        self.assertFalse(res["confirmed"])
        self.assertEqual(backend.ui_calls, 0)
        self.assertEqual(len(backend.screens), 1)
        self.assertEqual(backend.screens[0]["theme"], "danger")
        self.assertEqual(backend.screens[0]["buttons"], [])
        self.assertIn("拿错药盒", backend.screens[0]["title"])
        self.assertIn("请不要服用", res["speak"]["text"])
        self.assertIsNone(res["final_card"])

        logs = self.store.med_logs(5)
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0]["verdict"], "mismatch")
        self.assertFalse(logs[0]["confirmed"])
        self.assertEqual(logs[0]["confirm_source"], "not_required")
        events = self.store.all(5)
        self.assertEqual(events[0].kind, "med_mismatch")
        self.assertIn("维生素C", events[0].summary)

    def test_ocr_failure_fails_safe(self):
        backend = FakeBackend(str(self.frame))
        cloud = FakeCloud(error="OCR 模型调用失败: timeout")
        res = self._run(backend, cloud, "布洛芬")

        self.assertEqual(res["verification"]["verdict"], "uncertain")
        self.assertEqual(backend.ui_calls, 0)
        self.assertEqual(backend.screens[0]["theme"], "danger")
        self.assertIn("无法确认", backend.screens[0]["title"])
        self.assertIn("不要服用", res["speak"]["text"])
        self.assertIn("timeout", res["ocr"]["error"])
        events = self.store.all(5)
        self.assertEqual(events[0].kind, "med_uncertain")
        self.assertEqual(self.store.med_logs(5)[0]["ocr_fields"], {})

    def test_match_timeout_is_not_recorded_as_taken(self):
        backend = FakeBackend(str(self.frame))
        cloud = FakeCloud({"药名": "布洛芬缓释胶囊"})
        res = self._run(backend, cloud, "布洛芬")

        self.assertEqual(res["verification"]["verdict"], "match")
        self.assertFalse(res["confirmed"])
        self.assertTrue(res["confirm"]["timed_out"])
        self.assertEqual(backend.screens[-1]["theme"], "warn")
        self.assertEqual(backend.screens[-1]["title"], "未确认服药")
        events = self.store.all(5)
        self.assertEqual(events[0].kind, "med_unconfirmed")
        self.assertEqual(self.store.med_logs(5)[0]["confirm_source"], "timeout")
        self.assertFalse(self.store.med_logs(5)[0]["confirmed"])

    def test_tts_failure_falls_back_to_speaker(self):
        backend = FakeBackend(str(self.frame), ui_event={
            "confirmed": True, "source": "imu", "button": "已服药", "x": 0, "y": 0,
            "elapsed_s": 0.2, "timed_out": False})
        cloud = FakeCloud({"药名": "布洛芬缓释胶囊"}, tts_error=True)
        res = self._run(backend, cloud, "布洛芬")

        self.assertTrue(res["confirmed"])
        self.assertEqual(res["speak"]["mode"], "prerecorded")
        self.assertEqual(len(backend.wavs), 0)
        self.assertEqual(len(backend.speeches), 1)
        self.assertIn("核对通过", backend.speeches[0])
        self.assertEqual(self.store.med_logs(5)[0]["confirm_source"], "imu")

    def test_mismatch_pushes_red_alert(self):
        cfg = Config(data_dir=self.tmp)
        backend = FakeBackend(str(self.frame))
        cloud = FakeCloud({"药名": "非布司他片"})
        res = self._run(backend, cloud, "布洛芬", registry=build_registry(), config=cfg)

        self.assertEqual(res["alert"]["color"], "red")
        self.assertEqual(res["alert"]["level"], "urgent")
        self.assertTrue(res["alert"]["pushed"])
        notes = self._notifications()
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["level"], "urgent")
        self.assertIn("拿错药盒", notes[0]["title"])
        self.assertIn("非布司他片", notes[0]["body"])
        self.assertEqual(notes[0]["evidence"], ["f1"])

    def test_uncertain_pushes_red_alert(self):
        cfg = Config(data_dir=self.tmp)
        backend = FakeBackend(str(self.frame))
        cloud = FakeCloud(error="OCR 模型调用失败: timeout")
        res = self._run(backend, cloud, "布洛芬", registry=build_registry(), config=cfg)

        self.assertEqual(res["alert"]["color"], "red")
        notes = self._notifications()
        self.assertEqual(notes[0]["level"], "urgent")
        self.assertIn("无法确认", notes[0]["title"])

    def test_match_timeout_pushes_yellow_alert(self):
        cfg = Config(data_dir=self.tmp)
        backend = FakeBackend(str(self.frame))
        cloud = FakeCloud({"药名": "布洛芬缓释胶囊"})
        res = self._run(backend, cloud, "布洛芬", registry=build_registry(), config=cfg)

        self.assertEqual(res["alert"]["color"], "yellow")
        self.assertEqual(res["alert"]["level"], "warn")
        notes = self._notifications()
        self.assertEqual(notes[0]["level"], "warn")
        self.assertIn("未确认服药", notes[0]["title"])
        self.assertIn("超时", notes[0]["body"])

    def test_confirmed_match_does_not_push_alert(self):
        cfg = Config(data_dir=self.tmp)
        backend = FakeBackend(str(self.frame), ui_event={
            "confirmed": True, "source": "touch", "button": "已服药",
            "x": 80, "y": 420, "elapsed_s": 0.3, "timed_out": False})
        cloud = FakeCloud({"药名": "布洛芬缓释胶囊"})
        res = self._run(backend, cloud, "布洛芬", registry=build_registry(), config=cfg)

        self.assertIsNone(res["alert"])
        self.assertEqual(self._notifications(), [])


if __name__ == "__main__":
    unittest.main()
