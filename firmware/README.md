# firmware/ · 端侧

端侧只做三件事：**看**（取帧 + 门控）、**动**（云台）、**被调用**（把身体能力暴露成 HTTP 工具）。
理解、规划、记忆都在 `agent/`。

| 文件 | 作用 | 状态 |
| --- | --- | --- |
| `gating.py` | 三路投票门控（帧差 / 端侧模型 / 声音+IMU），连续命中 + 冷却 + 误报自适应阈值 | PC 上有单测验证 |
| `ptz.py` | 软限位、50Hz 脉宽换算、梯形速度规划 | PC 上有单测验证 |
| `hal.py` | 硬件抽象层：`StubHAL`（假设备）/ `MaixHAL`（MaixPy v4） | StubHAL 已验证；**MaixHAL 未在板上验证** |
| `harness_server.py` | CPM Harness：把 HAL 暴露成 `/tool/*` 与 `/frames/*` | 协议已用真 HTTP 验证 |
| `main.py` | 端侧主循环：门控触发才取帧、写事件包、可选上传 | 用 StubHAL 验证过 |
| `config.json` | 板端配置（引脚、机位、门控阈值、帧目录） | 引脚与机位待板测校准 |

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
7. **语音与 IO**：`MaixHAL.speaker_speak` / `mic_listen` / `gpio_write` 目前抛 `HALNotReady`（MaixPy 音频与 GPIO SDK 待确认）。接上之前，Agent 侧会按「失败降级」处理：播报与确认走屏幕和通知，不静默失败。

## 已知未验证项

- `MaixHAL` 全部代码按 MaixPy v4 文档写（`camera.Camera` / `image.resize` / `to_format(FMT_GRAYSCALE)` / `to_bytes` / `pwm.PWM` / `pinmap.set_pin_function` / `display.Display`），**没有在实板上跑过**，首次上板以自检清单为准。
- 端侧轻量模型（`MaixHAL.detect`）恒返回 0，门控退化为「运动 + 声音/IMU」两路投票；模型部署属 W3。
- 端侧事件包写 `spool/events.jsonl`，配了 `upload_url` 会 POST 给 Agent 的接收端（PC 上 `python -m agent.cli ingest --port 8090`）；接收端已实现并有端侧→Agent 的 HTTP 回路测试，板上只需把 `upload_url` 与 token 填对。
