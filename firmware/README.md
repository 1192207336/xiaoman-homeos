# firmware/ · 端侧

端侧只做三件事：**看**（取帧 + 门控）、**动**（云台）、**被调用**（把身体能力暴露成 HTTP 工具）。
理解、规划、记忆都在 `agent/`。

## 板子的官方事实（2026-12-14 核对）

硬件基于 **Sipeed MaixCAM2**：爱芯元智 AX630C（2×Cortex-A53 + RISC-V E907，NPU 12.8 TOPS@INT4 / 3.2 TOPS@INT8）、32GB eMMC + TF 卡槽、8MP@30fps 摄像头、2.4 寸 **电容触摸屏** 640×480、双麦克风 + 板载功放 + 1W 扬声器、Wi-Fi 6 + 蓝牙 5.4、PMOD 20 IO（I2C/SPI/UART/ADC/PWM）、**六轴 IMU + RTC**、1/4 寸螺纹孔，系统 **Ubuntu 22.04 LTS (aarch64)**，完整兼容 MaixPy / MaixVision / MaixCDK / MaixHub。

已核对 MaixPy v4 官方 API 文档（wiki.sipeed.com/maixpy，2026-12-16）：`maix.camera` / `maix.image` / `maix.display` / `maix.audio`（`Recorder`、`Player`、`File`；注意 MaixCAM2 不支持 `mute` 与 `get_remaining_frames`）/ `maix.peripheral.pwm.PWM(id, freq, duty=0..100, enable)` / `maix.peripheral.pinmap` / `maix.peripheral.gpio` / `maix.touchscreen` / `maix.ext_dev.imu`（qmi8658）/ `maix.nn` 均在文档里，与 `MaixHAL` 的调用方式一致；剩下的只是上板实测。

两条直接影响这里的代码：

- 板上是完整 Linux + CPython，所以 `gating.py` 的 MicroPython 兼容写法只是历史约束，不是必需；
- 官方**出厂预装 Pose 检测与 YOLO**，`MaixHAL.detect()` 的第三路投票不必等自训模型，接预装算法即可；模型 API 也由官方开放，无需在设备上部署。


| 文件 | 作用 | 状态 |
| --- | --- | --- |
| `gating.py` | 三路投票门控（帧差 / 端侧模型 / 声音+IMU），连续命中 + 冷却 + 误报自适应阈值 | PC 上有单测验证 |
| `ptz.py` | 软限位、50Hz 脉宽换算、梯形速度规划 | PC 上有单测验证 |
| `hal.py` | 硬件抽象层：`StubHAL`（假设备）/ `MaixHAL`（MaixPy v4：摄像头、PWM 云台、屏幕、`maix.audio` 语音、IMU、`maix.nn` YOLO、GPIO、灯光网关） | StubHAL 已验证；MaixHAL 按官方 API 文档写并过假 maix 接线测试，**未在板上验证** |
| `harness_server.py` | 板端工具服务（device harness）：把 HAL 暴露成 `/tool/*`（含 `lamp/set`、`speaker/speak`、`mic/listen`）与 `/frames/*` | 协议已用真 HTTP 验证 |
| `main.py` | 端侧主循环：门控触发才取帧、写事件包、可选上传 | 用 StubHAL 验证过 |
| `config.json` | 板端配置（引脚、机位、门控阈值、帧目录、`upload_url`、灯光与语音端点、检测模型、GPIO 映射） | 入 `.gitignore`（会填 API key）；模板见 `config.example.json`，上板 `cp config.example.json config.json`；引脚、机位、端点与模型路径待板测确认 |

`MaixHAL` 的外部依赖都靠 `config.json` 开关，没配时明确报错或关闭那一路投票，不假装成功：

- **语音**：板子本身没有 TTS/ASR。`speaker_speak` 先调 `tts_url`（OpenAI 兼容 `/audio/speech`，模型默认 `VoxCPM2`）拿到 wav，再写进 `audio_dir` 用 `maix.audio.Player` 播；`mic_listen` 用 `maix.audio.Recorder` 录 16k 单声道 wav，再传 `asr_url`（`/audio/transcriptions`）。缺 `tts_url` / `asr_url` 时抛 `HALNotReady`（harness 回 501）。
- **门控三路**：`detect_model` 填 MUD 模型路径（`detect_backend` 选 `yolov5` / `yolo11` / `yolov8`，板上预装模型路径按实测填）；`imu_acc_threshold` 是加速度模长偏离 1g 的阈值；`sound_peak_threshold` 是 16bit PCM 峰值阈值。模型或传感器读不到时该路恒为 False/0，主循环不受影响。
- **灯光**：`lamp_gateway` 填局域网网关地址，`POST <gateway>/lamp/<lamp>/<state>`；未填抛 `HALNotReady`，Agent 侧降级。
- **GPIO**：`gpio_pins` 把工具层 pin 编号映射到板上丝印引脚（如 `{"3": "A19"}`）；未映射抛 `HALNotReady`。

## PC 上能直接跑的

```bash
# 端侧门控循环（假设备，跑 5 秒）
python -m firmware.main --stub --seconds 5

# 板端工具服务（假设备），Agent 用 device 后端连它
python -m firmware.harness_server --stub --port 8080

# 契约测试：Agent 的 DeviceBackend ↔ harness 的 HTTP 协议
python -m unittest discover -s tests -p "test_device_contract.py" -v
```

## 板到货后的自检清单

按顺序做，每步失败就停在前一步：

1. **系统与网络**：确认 MaixPy 版本（`python -c "import maix; print(maix.__version__)"`），连上 WiFi，记下板子 IP，填进 `config.json` 的 `base_url`。
2. **摄像头**：`from maix import camera; cam = camera.Camera(640, 480); img = cam.read(); img.save("/root/t.jpg")`，确认能存图。
3. **舵机**：先**不装云台**空转，确认两个通道都能动、方向与 `ptz.py` 的正方向一致（yaw 正向为右转、pitch 正向为抬头），再装云台。
   引脚与 PWM 通道按板子丝印核对：MaixCAM 上 WiFi 占用 SDIO1，官方文档提示 PWM4~9 不建议使用，`config.json` 里的 `yaw_pwm` / `pitch_pwm` 需要按实际可用通道改。
4. **限位与堵转**：把云台手动转到两端，记录实际角度，改 `config.json` 的 `presets` 与 `ptz.py` 的 `YAW_LIMIT` / `PITCH_LIMIT`，确认 `trapezoid_profile` 算出的时长够用（单次转动目标 1.5s 内到位）。
5. **门控**：跑 `python main.py --config config.json`，在镜头前晃手，确认 `spool/events.jsonl` 出现事件包且静止时不触发；按噪声底调 `gate.motion_threshold`。要让事件包直接进 Agent，把 `upload_url` 填成 `http://<PC>:8090/ingest`（PC 上先跑 `python -m agent.cli ingest --port 8090`），`token` 填与 Agent 侧 `ingest.token`、`device.token` 一致的值。
6. **Harness**：跑 `python harness_server.py --config config.json`，在 PC 上 `curl http://<板IP>:8080/health`，再用 `XIAOMAN_DEVICE_BACKEND=device XIAOMAN_DEVICE_ENDPOINT=http://<板IP>:8080 python -m agent.cli doctor` 确认 Agent 能连上。
7. **触摸屏与 IMU**：官方确认是电容触摸屏 + 六轴 IMU。先测 `maix.touchscreen` 能否拿到点击坐标——能拿到就把「确认/取消」做成真按钮，比只靠语音兜底可靠；再跑 `python -c "from maix import ext_dev; imu = ext_dev.imu.IMU('default'); print(imu.read())"` 看静止时加速度是否约 1g，按噪声底调 `imu_acc_threshold`。
8. **预装检测模型**：官方出厂预装 Pose / YOLO。在板上找到预装 YOLO 的 `.mud` 模型路径填进 `config.json` 的 `detect_model`（`detect_backend` 按模型类型选），跑通后 `MaixHAL.detect()` 即返回最高置信度，门控从两路投票升到三路（现在未配时恒返回 0）。
9. **灯光网关**：`config.json` 的 `lamp_gateway` 填局域网网关地址（米家 / Home Assistant / 红外桥，待定），约定 `POST <gateway>/lamp/<lamp>/<state>`。没填时 `lamp.set` 明确报 501 未接入，Agent 侧按失败降级，不会假装灯动了。
10. **语音与 IO**：填 `tts_url` / `tts_api_key` / `tts_model` 与 `asr_url` / `asr_api_key` / `asr_model`（官方 OpenAI 兼容端点，绑定设备后领额度）后，`speaker.speak` 与 `mic.listen` 即可走通；`gpio_pins` 按 PMOD 丝印填映射后 `gpio.write` 可用。未配置时对应工具抛 `HALNotReady`（harness 回 501），Agent 侧按「失败降级」处理：播报与确认走屏幕和通知，不静默失败。

## 已知未验证项

- `MaixHAL` 全部代码按 MaixPy v4 官方 API 文档写（`camera.Camera` / `image.resize` / `to_format(FMT_GRAYSCALE)` / `to_bytes` / `pwm.PWM` / `pinmap.set_pin_function` / `display.Display` / `audio.Recorder` / `audio.Player` / `ext_dev.imu.IMU` / `nn.YOLOv5` / `gpio.GPIO`），**没有在实板上跑过**，PC 上只有假 `maix` 包的接线测试（`tests/test_maix_hal.py`），首次上板以自检清单为准。此前引用的「WiFi 占 SDIO1、PWM4~9 不建议使用」是 MaixCAM 一代的说法，MaixCAM2 的可用 PWM 通道要按板子丝印与实测重新确认，`config.json` 里的 `yaw_pwm` / `pitch_pwm` 目前是占位值。
- 端侧 `detect()` 在未配 `detect_model` 时恒返回 0，门控为「运动 + 声音/IMU」两路投票；填上预装 YOLO 的模型路径即可补齐，自训与量化降为加分项。
- 板上 TTS/ASR 走 `tts_url` / `asr_url` 的 OpenAI 兼容端点；官方 API 的实际路径与模型名、以及能否返回 wav，绑定设备后要实测确认（`tts_format` 可改）。
- 端侧事件包写 `spool/events.jsonl`，配了 `upload_url` 会 POST 给 Agent 的接收端（PC 上 `python -m agent.cli ingest --port 8090`）；接收端已实现并有端侧→Agent 的 HTTP 回路测试，板上只需把 `upload_url` 与 token 填对。
