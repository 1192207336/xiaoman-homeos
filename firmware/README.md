# firmware/ · 端侧

端侧只做三件事：**看**（取帧 + 门控）、**动**（云台 + 底盘）、**被调用**（把身体能力暴露成 HTTP 工具）。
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
| `chassis.py` | TB6612FNG 差速底盘：方向脚电平表、PWM 限幅、双侧红外 0.05s 轮询、启动前/行进中遇障急停、`finally` 断电停车 | PC 上单测与模拟器验证；**实板底盘硬件未装**（配件在途），到货后按第 11 步核对 |
| `hal.py` | 硬件抽象层：`StubHAL`（假设备）/ `MaixHAL`（MaixPy v4：摄像头、PWM 云台、屏幕（板上思源黑体中文字体）、`maix.audio` 语音、IMU、`maix.nn` YOLO、GPIO、灯光网关、TB6612/红外底盘；内部用 RLock 串行化硬件访问，供门控线程与 HTTP 服务共用） | StubHAL 已验证；MaixHAL **2026-12-21 在实板实测**：摄像头、屏幕中文、PWM 通道、音频通路、IMU、预装 YOLO 已通；物理舵机方向/限位待现场确认；底盘驱动仅假 maix 测试通过 |
| `harness_server.py` | 板端工具服务（device harness）：把 HAL 暴露成 `/tool/*`（含 `/tool/chassis/move`、`lamp/set`、`speaker/speak`、`mic/listen`）与 `/frames/*`；`screen/show` 可带 `image`（帧 URL/文件名）与归一化 `bbox`，在真实帧上画红框；加 `--with-gate` 时同进程后台跑门控循环（推荐，一块板只起一个进程），并提供 `GET /gate/stats` 查门控统计 | 协议已在 PC 与**实板**验证：`/health`、`/gate/stats`、`/tool/screen/show`（文字卡 + 原图红框 `bbox_px`）、`/tool/ptz/goto`、`/tool/camera/capture` 返回 200；`/tool/chassis/move` 已在假设备契约测试验证，未配置的语音/灯/GPIO/底盘回 501 |
| `main.py` | 端侧主循环（仅门控）：门控触发才取帧、写事件包、可选上传；板上要同时提供工具服务时用 `harness_server.py --with-gate`，**不要和 `main.py` 开两个进程** | 用 StubHAL 验证过；实板门控待镜头画面正常后实测 |
| `config.json` | 板端配置（引脚、机位、门控阈值、帧目录、`upload_url`、灯光与语音端点、预录语音、检测模型、GPIO 映射、屏幕字体、`chassis` 底盘与红外引脚/限幅） | 入 `.gitignore`（会填 API key）；模板见 `config.example.json`，已按实板填好 `base_url`（`http://10.102.168.1:8080`）、舵机 `B2/PWM4`、`B3/PWM5`、`detect_model=/root/models/yolo11n.mud`；`chassis` 段为空，等配件到货填丝印；上板 `cp config.example.json config.json` |

`MaixHAL` 的外部依赖都靠 `config.json` 开关，没配时明确报错或关闭那一路投票，不假装成功：

- **语音**：板子本身没有 TTS/ASR。`speaker_speak` 配了 `tts_url` 就走 OpenAI 兼容 `/audio/speech`（模型默认 `VoxCPM2`）拿 wav，写进 `audio_dir` 后用 `maix.audio.Player` 播；**未配 `tts_url` 时**用 `prerecorded_tts` 预录映射兜底（内置「提醒你：该吃药了。」→ `med_reminder.wav`），依次在 `audio_assets_dir`（默认 `hal.py` 同级 `assets/`）与 `audio_dir` 查找；把 `firmware/assets/med_reminder.wav` 拷到板子 `/root/audio/` 即可离线播提醒，响应里 `mode=prerecorded`。`mic_listen` 用 `maix.audio.Recorder` 录 16k 单声道 wav，再传 `asr_url`（`/audio/transcriptions`）。`tts_url` / `asr_url` 都没配且无匹配预录音频时抛 `HALNotReady`（harness 回 501）。
- **门控三路**：`detect_model` 填 MUD 模型路径（`detect_backend` 选 `yolov5` / `yolo11` / `yolov8`，板上预装模型路径按实测填）；`imu_acc_threshold` 是加速度模长偏离 1g 的阈值；`sound_peak_threshold` 是 16bit PCM 峰值阈值。模型或传感器读不到时该路恒为 False/0，主循环不受影响。
- **灯光**：`lamp_gateway` 填局域网网关地址，`POST <gateway>/lamp/<lamp>/<state>`；未填抛 `HALNotReady`，Agent 侧降级。
- **GPIO**：`gpio_pins` 把工具层 pin 编号映射到板上丝印引脚（如 `{"3": "A19"}`）；未映射抛 `HALNotReady`。
- **底盘与避障急停**：`chassis` 段填 TB6612 的 `ain1/ain2/bin1/bin2`（GPIO 丝印名）、`pwma_pin/pwma_pwm`、`pwmb_pin/pwmb_pwm`（PWM 通道不能和云台 B2/PWM4、B3/PWM5 冲突，否则初始化直接报错）、可选 `stby`、红外 `ir_left/ir_right`（默认低电平触发，`ir_active_low: false` 可反转）、`pwm_freq`（默认 1000Hz）与 `max_speed/max_duration_s/max_backward_s`。只填电机不填红外时，前进/转向默认 `HALNotReady` 拒绝执行，除非显式 `allow_no_obstacle_sensor: true`；`stop` 在电机已配置时始终可用。初始化是懒加载，未填 `chassis` 不影响 `MaixHAL` 其他功能。
- **屏幕中文**：`screen_font` 默认 `/maixapp/share/font/SourceHanSansCN-Regular.otf`（板上系统自带思源黑体），`screen_font_size` 默认 24；文件不存在或加载失败时退回默认英文字体，不阻断显示。

## PC 上能直接跑的

```bash
# 端侧门控循环（假设备，跑 5 秒）
python -m firmware.main --stub --seconds 5

# 板端工具服务（假设备），Agent 用 device 后端连它；--with-gate 同时跑门控循环
python -m firmware.harness_server --stub --port 8080 --with-gate

# 契约测试：Agent 的 DeviceBackend ↔ harness 的 HTTP 协议
python -m unittest discover -s tests -p "test_device_contract.py" -v

# 底盘：TB6612 驱动、模拟器位姿/避障、工具边界（含假 maix 接线）
python -m unittest discover -s tests -p "test_chassis.py" -v
python -m unittest discover -s tests -p "test_maix_hal.py" -v
python -m agent.cli move forward --speed 0.4 --duration 0.4   # 模拟器 CLI 小步前进
```

## 板到货后的自检清单

2026-12-21 第一轮实板记录（MaixCAM2，USB NCM 网口 `10.102.168.1`，SSH `root@10.102.168.1`）：系统/网络、摄像头出帧、屏幕中文、PWM 通道、触摸设备、IMU、预装 YOLO、音频通路与 HTTP harness 已实测；板子已于当天下午通过 PC 移动热点连上外网（`/boot/wifi.sta` + `wifi.ssid` + `wifi.pass` 持久化，`wlan0` 取 `192.168.137.x`）。

按顺序做，每步失败就停在前一步：

1. **系统与网络**：✅ 已核对：主名 `maixcam2-943c`、Ubuntu 22.04 LTS (aarch64)、Python 3.13.2、MaixPy **4.12.6**。通过 USB 网卡（PC 侧 `10.102.168.100/24`）SSH 到 `10.102.168.1`，`base_url` 已填 `http://10.102.168.1:8080`。**外网**：✅ 已通过 PC 移动热点连上外网（`wlan0` 经 `192.168.137.1` 出网；2026-12-25 当前仅 USB 网络在线，板侧 `usb0 10.102.167.1` / `usb1 10.102.168.1`，PC 侧对应 `10.102.167.101` / `10.102.168.100`，SSH 走 `10.102.168.1`）；**MAP 设备绑定已完成**（2026-12-21，绑定文件在 `/root/.config/modelbest/`），Agent 侧已接设备 P-256 请求签名并实测对话/视觉/OCR；板端 TTS/ASR 仍需把签名或可用 key 接到 `tts_url` / `asr_url`。
2. **摄像头与屏幕**：摄像头能出 640×480 RGB888 帧（`capture_size` 匹配）。**注意**：拿到板子先取下镜头保护膜——未取下时自动增益/曝光打满（`luma≈6`），画面只有彩色噪声。屏幕 `display.Display()` 在系统 `launcher.service` 运行时抛 `VO init failed`；跑我们程序前先 `systemctl stop launcher`（拍完/跑完用 `systemctl start launcher` 恢复桌面）。中文思源黑体加载与渲染已核对。
3. **舵机**：官方 MaixCAM2 的 `face_tracking` 示例用 **B2→PWM4**（水平）与 **B3→PWM5**（俯仰）；`config.json` 已改成这两个通道，`MaixHAL` 上电停在 home 中位 1500µs（7.5%）。通道在板上启动正常；**实际舵机方向与是否装云台需现场确认**（yaw 正向为右转、pitch 正向为抬头），限位按实际机械行程再改 `ptz.py` 的 `YAW_LIMIT` / `PITCH_LIMIT` 与 `presets`。
4. **限位与堵转**：把云台手动转到两端，记录实际角度，改 `config.json` 的 `presets` 与 `ptz.py` 限位，确认单次转动 1.5s 内到位。
5. **门控**：镜头画面正常后先单独跑 `python3 main.py --config config.json`，在镜头前晃手，确认 `spool/events.jsonl` 出现事件包且静止时不触发；按噪声底调 `gate.motion_threshold`、`sound_peak_threshold`（实测环境噪声峰值约 430–530，当前阈值 6000）。验证完先停掉，再跑第 6 步（同一块板不要同时开着两个进程）。要把事件包直接进 Agent，把板端 `upload_url` 持久填成 `http://<PC>:18090/ingest`（2026-12-25 已填 `http://10.102.168.100:18090/ingest`，`base_url` 同步改为 `http://10.102.168.1:8080`；PC 上先跑 `XIAOMAN_DEVICE_BACKEND=device XIAOMAN_DEVICE_ENDPOINT=http://10.102.168.1:8080 python -m agent.cli --config config.json ingest --host 10.102.168.100 --port 18090 --device-endpoint http://10.102.168.1:8080`（前两个环境变量必带，或把 PC config 的 `device.backend` 设为 `device`；否则接收端告警播报走模拟后端、不会下发到板子；`--host 0.0.0.0` 也可但会把无鉴权接收端暴露到所有网卡，联调优先绑 USB 网卡地址；端口 8090 可能被系统占用，改用 18090），`token` 与 Agent 侧一致；Agent 拉帧会用 `--device-endpoint` 改写帧地址，板端 `base_url` 过期也能拉。**诚实统计**：`--with-gate` 时 `GET /gate/stats` 返回 `frames_checked`（检查帧数）、`passed`（达到通过条件帧数）、`blocked`、`triggered`（触发次数）、`uploads`（触发事件包数，不等同上传帧数）、`route_hits`（motion/model/sound/imu 分路命中次数）、`last`（最后一次判定）、`upload_url_configured`、`pending_uploads`（待传队列长度）、`upload_ok`（首次上传成功数）、`upload_failed`（首次上传+补传失败次数）、`upload_retried`（补传送达数）、`running`、`elapsed_s`；没加 `--with-gate` 时 `enabled=false` 且计数为 0，不伪造。2026-12-25 实板（预览 `yolo11n`，镜头前静止桌面，`interval_s=0.2`）：3.2 秒检查 15 帧、`passed=0`、`triggered=0`，`route_hits.model=7` 但只有单路命中，被门控挡下未上传。
6. **Harness（+门控）**：✅ 已测：板上 `systemctl stop launcher` 后 `cd /root/xiaoman && python3 harness_server.py --config config.json --with-gate`，PC 上 `GET /health` 返回 `{"ok": true, "hal": "MaixHAL"}`；`/tool/screen/show`（中文、`theme=ok|warn|danger`、底部大按钮）、`/tool/ui/wait_confirm`（触摸/IMU/超时）、`/tool/speaker/play_wav`、`/tool/ptz/goto`、`/tool/camera/capture`、`/frames/<name>` 正常；未配置的 `mic/listen`、`speaker/speak`、`lamp/set`、`gpio/write` 返回 501。连通性：`XIAOMAN_DEVICE_BACKEND=device XIAOMAN_DEVICE_ENDPOINT=http://10.102.168.1:8080 python -m agent.cli doctor`。
7. **触摸屏与 IMU**：触摸设备 `/dev/input/event1` 已找到；`MaixHAL` 用 `maix.touchscreen.TouchScreen().read()` 读 `[x,y,pressed]`，2026-12-25 实板点按左半「已服药」返回 `(126,442)`、`source=touch`，空闲 1s 正常超时，等待前有 `ui_settle_s` 防残留。IMU 驱动是 **LSM6DSOW**（不是 qmi8658），`read()` 返加速度单位 **m/s²**（静止约 `[-0.05, 2.14, 9.62]`，模长≈9.85）；`MaixHAL.imu_event()` 与 `ui_wait_confirm` 已按 9.80665 归一到 g 再和阈值比；2026-12-25 晚实板确认：右键「稍后提醒」`source=touch` `button=稍后提醒` `(495,391)` 2.94s；IMU 轻敲 `source=imu` `confirmed=true` `acc_delta=0.336g` 13.35s；音量 20 下 `speaker.speak` 经 VoxCPM2 实播 `muted=false`。
8. **预装检测模型**：`/root/models/yolo11n.mud`（`detect_backend: yolo11`）与 `/root/models/yolov5s.mud`（`yolov5`）均已加载并跑通 `detect()`；`config.json` 默认已填 `yolo11n.mud`。`detect()` 返回的 `Objects` 可 `len()` 与索引迭代（不可切片）；模型约 640×480 输入。
9. **灯光网关**：`config.json` 的 `lamp_gateway` 填局域网网关地址（米家 / Home Assistant / 红外桥，待定），约定 `POST <gateway>/lamp/<lamp>/<state>`。没填时 `lamp.set` 明确报 501 未接入，Agent 侧按失败降级，不会假装灯动了。
10. **语音与 IO**：实板核对：① MaixCAM2 音频输入全进程只能初始化一次（重复 `audio.Recorder` 会报 `Busy: ai has been initialized`），因此 `sound_event` 与 `mic_listen` 共用同一个非阻塞 `Recorder`，`mic_listen` 把 PCM 攒够后手动写 WAV；② 非阻塞 `record(100)` 前 1–2 次返回空字节，之后每 100ms 返回 3200 字节；③ `audio.Player(path=wav).play()` 对合法 WAV 返回 `ERR_NONE`（用 440Hz 测试音验证）；④ `tts_url` / `tts_api_key` / `tts_model` 与 `asr_url` / `asr_api_key` / `asr_model` 按官方 OpenAI 兼容端点填好后即可走通，未配置时回 501 并由 Agent 降级；⑤ `gpio_pins` 按 PMOD 丝印填映射后 `gpio.write` 可用；⑥ 音量由 `audio_volume`（0–100，默认 50）控制，设为 0 时跳过 `audio.Player.play()` 并返回 `muted: true`（静音开发用）；2026-12-25 宿舍开发期板端配置临时为 0，彩排/实拍前改回 50 并重启 harness。
11. **底盘（配件到货后）**：先把车轮架空，按 TB6612 模块和红外避障模块丝印填 `chassis` 段：方向脚 `ain1/ain2/bin1/bin2`、PWM `pwma_pin/pwma_pwm/pwmb_pin/pwmb_pwm`、可选 `stby`、红外 `ir_left/ir_right`。电机与舵机不要抢同一块 5V 小电流电源：TB6612 的 VM 接电机电源（常见 6V 电池盒）、VCC 接 3.3V 逻辑、与板子共地，PWM 通道避开云台的 4/5。上电先跑 `python -m agent.cli move forward --speed 0.3 --duration 0.2`（或直接 `POST /tool/chassis/move`）核对车轮转向；若方向相反，对调该侧 `ain1/ain2` 或 `bin1/bin2`。再用手挡红外：默认遮挡输出低电平（`ir_active_low: true`），确认障碍时 `blocked=true` 且车轮立即停；若一直报障或一直不报，先改 `ir_active_low` 或核对丝印。可先设 `allow_no_obstacle_sensor: true` 只测电机，但正式演示前必须装回红外并实测避障距离与停车，最后跑场景 7 和 `test_device_contract.py` 复验。

## 已知未验证项

- 实板已验证：`camera.Camera`（640×480 RGB888）、`image.resize`+`format()`+`to_format`、`image.load_font` 中文、`image.Color.from_rgb`、`draw_string`、`display.Display`（停 launcher 后）、`pwm.PWM`+`pinmap.set_pin_function`（B2/PWM4、B3/PWM5）、`audio.Recorder`（非阻塞 PCM + 路径写 WAV）、`audio.Player(path=wav).play()`、`ext_dev.imu.IMU('default')`（LSM6DSOW）、`maix.touchscreen.TouchScreen().read()`、`nn.YOLO11` / `nn.YOLOv5`、`harness_server --with-gate`。2026-12-25 又实测：主题卡（`ok/warn/danger`）+ 底部大按钮、`ui/wait_confirm` 触摸左半确认与超时、右键「稍后提醒」与 IMU 轻敲现场确认、PC 代理 VoxCPM2 WAV 经 `speaker/play_wav`/`speaker.speak` 在音量 20 播放（`muted=false`）。`tests/test_maix_hal.py` 41 项假 maix 接线测试（含底盘 GPIO/PWM/红外与通道冲突、预录语音兜底、主题卡与触摸/IMU 确认）+ 全套 332 项单测通过；底盘驱动仅在假 maix 与模拟器验证，实板 TB6612/红外接线待后续。
- 仍待现场确认：舵机实际方向/行程/限位（B2、B3 对应的机械轴）、右半「稍后提醒」与 IMU 轻敲手势、板端原生 TTS/ASR 实际路径与模型名、PMOD 丝印与 `gpio_pins` 映射、灯光网关、门控阈值在真实场景下的取值、底盘方向脚与 PWM 通道、电机极性、红外极性与避障距离、实际停车延迟；镜头膜已取、左键触摸与 VoxCPM2 播放已实测。
- `--with-gate` 单进程模式与 RLock 串行化在实板上已启动并正常响应工具调用；「云台转动时门控不抢帧」还要在镜头正常后重点观察。
- 端侧事件包写 `spool/events.jsonl`，配了 `upload_url` 会 POST 给 Agent 的接收端（PC 上 `python -m agent.cli ingest --port 8090`）；接收端已实现并有端侧→Agent 的 HTTP 回路测试，板上只需把 `upload_url` 与 token 填对（板子到 PC 的 USB 网关是 `10.102.168.100`）。POST 失败的事件包进入 `spool/pending.jsonl` 待传队列，主循环按 `upload_retry_s`（默认 5 秒，可配）FIFO 补传；有积压时新事件包排在队尾，重启后继续补传且不重复写 spool；队列为空自动删除，坏行跳过，相关计数在 `GET /gate/stats` 的 `pending_uploads/upload_ok/upload_failed/upload_retried`；`tests/test_spool_retry.py` 5 项。2026-12-25 已同步到板端并重启 harness，`/gate/stats` 可见上述 4 个新字段；同日用板端 StubHAL 模拟触发脚本 + PC 真实接收端（`python -m agent.cli --config config.json ingest --host 0.0.0.0 --port 18090 --device-endpoint http://<板IP>:8080`）实测：即时上传成功 1 次，接收端离线时 POST 超时入 `pending.jsonl`，接收端恢复后板端空闲循环自动补传成功并删除队列，Agent 落 2 条接收记录与 2 条通知；2026-12-25 已将板端 `/root/xiaoman/config.json` 持久配置为 `upload_url=http://10.102.168.100:18090/ingest`、`base_url=http://10.102.168.1:8080`（备份 `/root/xiaoman/config.json.bak-20261225-upload`），重启 harness 后 `GET /gate/stats` 返回 `upload_url_configured: true`、`pending_uploads: 0`；板端到 PC `10.102.168.100:18090` 实测 POST 返回 200；2026-12-25 晚线下验收：用户同意开声后把 `audio_volume` 改为 20（备份 `config.json.bak-20261225-audio`）并重启 harness；真实门控触发 4 次（`triggered=4`、`uploads=4`，日志出现 `reasons: ['model']` 命中，`route_hits.model` 升至 110）；接收端离线期间 2 个事件包入 `pending.jsonl`，启动接收端后自动补传成功（`upload_retried=2`、`pending_uploads=0`）；PC `data/ingest.jsonl` 共 6 条（3 条 normal/info + 3 条 alert/urgent，真实 MiniCPM-V 复核与通知）；接收端用 `XIAOMAN_DEVICE_BACKEND=device` 重启后 `speaker.speak` 实测 `mode=voxcpm2_online`、`muted=false`（音量 20）；旧版备份 `/root/xiaoman/main.py.bak-20261225`。
