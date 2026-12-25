"""小满 HomeOS · Agent 端配置。

配置来源优先级：显式文件 > 环境变量 > 内置默认值。
零第三方依赖，只用标准库，方便在实验室 3090 和板子网关之间搬迁。
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"


@dataclass
class LLMConfig:
    """大脑后端。backend=scripted 时完全离线，用于无 key 演示与回归测试。"""

    backend: str = "scripted"  # scripted | openai_compat
    base_url: str = ""  # 例: https://api.example.com/v1
    api_key: str = ""
    model: str = ""  # 规划/工具调用模型，例 MiniCPM5-15B
    vision_model: str = ""  # 场景理解模型，例 MiniCPM-V 4.7
    ocr_model: str = ""  # 例 MiniCPM-OCR
    tts_model: str = "VoxCPM2"  # PC 代理语音合成模型（板端无法直连签名端点时由 PC 合成后下发）
    timeout: float = 60.0
    max_retries: int = 2
    temperature: float = 0.0
    # MAP 设备绑定目录（含 binding.json 与 device_p256.pem）；非空时用设备 key 做 P-256 请求签名，忽略 api_key
    map_state_dir: str = ""

    def map_state_path(self) -> Optional[Path]:
        if not self.map_state_dir:
            return None
        p = Path(self.map_state_dir).expanduser()
        return p if p.is_absolute() else ROOT / p


@dataclass
class DeviceConfig:
    """身体后端。sim=模拟器，device=真实松果 CAM（板端工具服务 HTTP）。"""

    backend: str = "sim"  # sim | device
    endpoint: str = ""  # 例: http://192.168.1.50:8080
    token: str = ""
    timeout: float = 10.0


@dataclass
class SafetyConfig:
    max_steps: int = 8  # 单任务最多 8 步
    max_step_retries: int = 2  # 单步失败重试不超过 2 次
    quiet_hours: str = "23:00-07:00"  # 静默时段，其间不主动播报
    daily_call_budget: int = 200  # 每日云端调用上限，超限切「仅本地告警」
    upload_ratio_target: float = 0.01  # 上传帧占比目标（<1% 全量视频）


@dataclass
class IngestConfig:
    """端侧事件包接收端。token 为空表示不校验，只适合本机联调。"""

    host: str = "127.0.0.1"
    port: int = 8090
    token: str = ""


@dataclass
class NotifyConfig:
    """手机推送通道。webhook_url 为空时只在本地写 data/notifications.jsonl。"""

    webhook_url: str = ""
    webhook_format: str = "generic"  # generic | ntfy | serverchan | wecom
    webhook_token: str = ""
    timeout: float = 5.0


@dataclass
class Config:
    llm: LLMConfig = field(default_factory=LLMConfig)
    device: DeviceConfig = field(default_factory=DeviceConfig)
    safety: SafetyConfig = field(default_factory=SafetyConfig)
    ingest: IngestConfig = field(default_factory=IngestConfig)
    notify: NotifyConfig = field(default_factory=NotifyConfig)
    data_dir: Path = DATA_DIR

    # ---- 派生路径 ----
    @property
    def frames_dir(self) -> Path:
        return self.data_dir / "frames"

    @property
    def runs_dir(self) -> Path:
        return self.data_dir / "runs"

    @property
    def skills_dir(self) -> Path:
        return self.data_dir / "skills"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "events.db"

    @property
    def notify_log(self) -> Path:
        return self.data_dir / "notifications.jsonl"

    @property
    def upload_log(self) -> Path:
        return self.data_dir / "uploads.jsonl"

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.frames_dir, self.runs_dir, self.skills_dir):
            d.mkdir(parents=True, exist_ok=True)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["data_dir"] = str(self.data_dir)
        return d

    # ---- 加载 ----
    @classmethod
    def load(cls, path: Optional[Path] = None) -> "Config":
        cfg = cls()
        p = Path(path) if path else ROOT / "config.json"
        if p.exists():
            raw = json.loads(p.read_text(encoding="utf-8"))
            for section, cls_ in (("llm", LLMConfig), ("device", DeviceConfig),
                                  ("safety", SafetyConfig), ("ingest", IngestConfig),
                                  ("notify", NotifyConfig)):
                if section in raw:
                    known = {f for f in cls_().__dict__}
                    setattr(cfg, section, cls_(**{k: v for k, v in raw[section].items() if k in known}))
            if "data_dir" in raw:
                cfg.data_dir = Path(raw["data_dir"]).expanduser()
        cfg._apply_env()
        return cfg

    def _apply_env(self) -> None:
        env = os.environ
        llm_map = {
            "XIAOMAN_LLM_BACKEND": "backend",
            "XIAOMAN_LLM_BASE_URL": "base_url",
            "XIAOMAN_LLM_API_KEY": "api_key",
            "XIAOMAN_LLM_MODEL": "model",
            "XIAOMAN_VISION_MODEL": "vision_model",
            "XIAOMAN_OCR_MODEL": "ocr_model",
            "XIAOMAN_TTS_MODEL": "tts_model",
            "XIAOMAN_MAP_STATE_DIR": "map_state_dir",
        }
        for key, attr in llm_map.items():
            if env.get(key):
                setattr(self.llm, attr, env[key])
        dev_map = {
            "XIAOMAN_DEVICE_BACKEND": "backend",
            "XIAOMAN_DEVICE_ENDPOINT": "endpoint",
            "XIAOMAN_DEVICE_TOKEN": "token",
        }
        for key, attr in dev_map.items():
            if env.get(key):
                setattr(self.device, attr, env[key])
        ingest_map = {
            "XIAOMAN_INGEST_HOST": "host",
            "XIAOMAN_INGEST_PORT": "port",
            "XIAOMAN_INGEST_TOKEN": "token",
        }
        for key, attr in ingest_map.items():
            if env.get(key):
                setattr(self.ingest, attr, int(env[key]) if attr == "port" else env[key])
        notify_map = {
            "XIAOMAN_NOTIFY_WEBHOOK_URL": "webhook_url",
            "XIAOMAN_NOTIFY_WEBHOOK_FORMAT": "webhook_format",
            "XIAOMAN_NOTIFY_WEBHOOK_TOKEN": "webhook_token",
            "XIAOMAN_NOTIFY_TIMEOUT": "timeout",
        }
        for key, attr in notify_map.items():
            if env.get(key):
                raw = env[key]
                setattr(self.notify, attr, float(raw) if attr == "timeout" else raw)
        if env.get("XIAOMAN_DATA_DIR"):
            self.data_dir = Path(env["XIAOMAN_DATA_DIR"]).expanduser()

    def validate(self) -> list:
        """返回问题列表；空列表表示配置可用。"""
        problems = []
        if self.llm.backend == "openai_compat":
            if not self.llm.base_url:
                problems.append("llm.backend=openai_compat 但未设置 llm.base_url（或 XIAOMAN_LLM_BASE_URL）")
            if not self.llm.model:
                problems.append("llm.backend=openai_compat 但未设置 llm.model（或 XIAOMAN_LLM_MODEL）")
            if self.llm.map_state_dir:
                state_dir = self.llm.map_state_path()
                binding_path = state_dir / "binding.json"
                key_path = state_dir / "device_p256.pem"
                if not binding_path.is_file():
                    problems.append("llm.map_state_dir 下缺少 binding.json：%s" % state_dir)
                else:
                    try:
                        raw = json.loads(binding_path.read_text(encoding="utf-8"))
                        b = raw.get("binding") if isinstance(raw.get("binding"), dict) else raw
                        if not isinstance(b, dict) or b.get("state") != "bound":
                            problems.append("设备绑定尚未完成（%s）" % binding_path)
                        elif not b.get("api_key"):
                            problems.append("binding.json 缺少 api_key：%s" % binding_path)
                    except (OSError, ValueError):
                        problems.append("binding.json 无法解析：%s" % binding_path)
                if not key_path.is_file():
                    problems.append("llm.map_state_dir 下缺少 device_p256.pem：%s" % state_dir)
        elif self.llm.backend != "scripted":
            problems.append("llm.backend 只支持 scripted | openai_compat，收到 %r" % self.llm.backend)
        if self.device.backend == "device" and not self.device.endpoint:
            problems.append("device.backend=device 但未设置 device.endpoint（或 XIAOMAN_DEVICE_ENDPOINT）")
        elif self.device.backend not in ("sim", "device"):
            problems.append("device.backend 只支持 sim | device，收到 %r" % self.device.backend)
        from .notify import FORMATS

        if self.notify.webhook_url:
            if not self.notify.webhook_url.startswith(("http://", "https://")):
                problems.append("notify.webhook_url 需以 http:// 或 https:// 开头")
            if self.notify.webhook_format not in FORMATS:
                problems.append("notify.webhook_format 只支持 %s，收到 %r"
                                % (" | ".join(FORMATS), self.notify.webhook_format))
            if self.notify.timeout <= 0:
                problems.append("notify.timeout 必须大于 0")
        return problems
