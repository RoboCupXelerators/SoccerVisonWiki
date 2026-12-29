# 上下位机通信

上位机（Linux：策略/视觉/决策）与下位机（STM32 运动控制器）之间只有一条串口：
上位机按控制周期发送四轮 RPM、盘球功率，按需发送一次性弹射和显示请求，下位机回位姿（ESKF 五轴）、裁判解锁引脚、
盘球电流、电池电压，并转发队内链路数据。本页讲清 Bits 协议栈、60 Hz 生产节拍与 75/100 Hz
实测边界、安全机制和现场排查。默认配置的结论先行：**60 Hz 达标但没余量，75 Hz 可上真机，
100 Hz 不作为比赛默认值**。

!!! note "直接模式由 Bits 持串口；托管模式由 `xel-uart` 持串口"
    本页下面描述的是直接模式的 Bits 协议栈和命令线程。当前 main 新增托管模式：`xel-uart` 服务独占串口、创建 UART Unix socket，策略通过 `uart_client` 送新决策并受 150 ms 授权/失效规则约束，查询状态和相机轮询不续期。**不要让策略进程再直接打开串口与 `xel-uart` 抢设备。** 服务组成、控制权、订阅与回滚见[托管运行时](../managed-runtime.md)。

## 一页结论

| 项 | 值 | 代码/文档 |
| --- | --- | --- |
| 串口 | `/dev/iceloong`（udev 固定名）/ `/dev/ttyUSB0` / `/dev/ttyTHS1` | `Ports.IceLoongPort` |
| 波特率 / 帧格式 | `460800`、8N1 | `IceLoongBits(port, baudrate)` |
| 生产命令频率 | `Comm.CommandHz=60` | `ReasonData/config.py` |
| 队内链路轮询 | `Comm.LinkPollHz=30` | 同上 |
| 单次事务超时 | `LinkTimeoutS=0.01`，强制 ≤ 命令周期 80% | 同上 |
| 固件配套 | `Electronic-Design 7d1f986`（`RESET_POSE=0x02`、`GET_POSE=0x03` 五轴） | `README.md` |
| 安全开关 | `safety.json` 的 `MotionInhibit`，独立文件、不进 `config.json` | `ReasonData/config.py:ReadSafety` |
| 命令线程 | 独立 daemon 线程，串口唯一 owner | `IceLoongBits._SendUnitedCommandLoop` |

!!! note "通信层不决定比赛节奏"
    `Comm.CommandHz` 只提高**串口下发/位姿回传**频率，不会把策略 tick 提到 75/100 Hz。
    当前主策略 `TICK_S=0.02`（50 Hz）；要真正提高闭环频率，必须同时改策略 tick，
    并确认视觉/Hailo 耗时跟得上。

## 职责边界

| 侧 | 负责 | 不负责 |
| --- | --- | --- |
| 上位机（Linux） | 策略、视觉、定位仲裁、技能、速度规划、轮速混控、裁判语义、队内帧组装 | 电机换向/闭环、IMU 融合、电池采样、裁判硬件 |
| 下位机（STM32） | 四轮电机驱动、IMU/ESKF 位姿融合、裁判解锁引脚、盘球电流/电池电压 ADC、LINK 帧转发 | 视觉、战术、坐标语义 |
| 队内链路（ESP32 无线电，经下位机 LINK 命令转发） | 双机 10/16 字节帧收发、配对状态 | 语义/角色判断 |

因此"机器人方向反""定位漂了"优先看下位机电机映射与 ESKF；"追球反应慢"优先看上位机
视觉与策略；"两车不通信"看 ESP32 配对状态（`GetLinkStatus`），不是主串口。

## Bits 协议栈

`src/utils/IceLoongBits.py` 是 IL（IceLoong）后端；SIM 由 `utils/XeleratorSimBits.py`
提供同名接口。命令定义与固件 `protocol.c` 的 switch 分支逐项对应：

| 命令 | ID | 方向 | 应答 | 用途 |
| --- | --- | --- | --- | --- |
| `HAND_SHAKE` | `0x01` | ↑ | 1 字节 | 打开串口/固件复位后握手 |
| `RESET_POSE` | `0x02` | ↑ | 1 字节 | 请求重置 ESKF |
| `GET_POSE` | `0x03` | ↑ | 1+20 字节（5×float32） | 位姿 `x/y(mm) + yaw(deg) + vx/vy(mm/s)`；5 个 INF 表示未初始化 |
| `SET_WHEELS_SPEED` | `0x04` | ↑ | 1 字节 | 四轮 RPM（float32×4） |
| `KICK` | `0x05` | ↑ | 1 字节 | 球类机器人弹射请求，浮点导通时间（ms）；旧档位由上位机兼容 |
| `SET_DRIBBLE_SPEED` | `0x06` | ↑ | 1 字节 | 盘球功率 0–1 |
| `GET_REFEREE_UNLOCK_PIN` | `0x07` | ↑ | 1+1 字节 | 裁判解锁引脚 |
| `MORSE_PLAY` | `0x08` | ↑ | 1 字节 | 蜂鸣/摩斯提示 |
| `LINK_SEND` | `0x09` | ↑ | 1 字节 | 向队友发 Link 帧（可附带本机位姿） |
| `LINK_GET` | `0x0A` | ↑ | 变长（2+len） | 取队友最新 Link 帧（单独事务） |
| `LINK_STATUS` | `0x0B` | ↑ | 1+5 字节 | 配对状态 `pair_id/pair_state/answer_age_ms` |
| `GET_DRIBBLE_CURRENT` | `0x0C` | ↑ | 1+4 字节 | 盘球电流（A） |
| `GET_BATTERY_VOLTAGE` | `0x0D` | ↑ | 1+4 字节 | 电池电压（V） |
| `SHOW_ASCII` | `0x0F` | ↑ | 1 字节 | ASCII 单字符及 RGB 显示；应答 `0x8F` |
| `GET_MOTION_GATE` | `0x10` | ↑ | 1+1 字节 | 拿起/放下闸门状态（固件可选，默认不探测） |
| `GET_CAPABILITIES` | `0x11` | ↑ | 1+2 字节 | 能力位（bit1 = 支持 `0x10`） |

组帧要点：

- **复合帧**：多命令一次事务。请求以 `0x00` 开头，逐条拼接，末尾 `0x00` 收尾；
  应答逐条以 `命令ID | 0x80` 开头，长度由 `COMMAND_RESPONSE_LENGTHS` 校验。
- **短读容忍**：实测约 10% 的周期应答会被截断；解析器逐记录按 ID 走，尾部截断的记录
  整体丢弃，之前已对齐的记录（尤其 `GET_POSE`）仍然生效，未知 ID 立即停止。
- **事务超时**：`ExecuteCommands` 单次写读超时 0.05 s；`LINK_GET` 必须单独发，
  超时用 `link_response_timeout_s`（默认 10 ms，且 ≤ 周期 80%）。
- **异常恢复**：串口 I/O 异常 → 计数、关端口、重开、重新握手；命令线程不退出。
- **关闭**：`close()` 先补发零轮速/零盘球收尾帧，再 flush、关端口，之后禁止隐式重连。

### 弹射与 LED 接口（2026-12-29）

| 使用层 | 可调用接口 | 说明 |
| --- | --- | --- |
| 策略 / 外设 | `Peripherals.ShootBall(level=None, *, kick_time_ms=None, min_interval_s=0.0)` | 档位与显式毫秒参数互斥；许可、闸门和请求间隔检查仍生效 |
| 托管 UART | `Bits.Kick(power_level=None, *, kick_time_ms=None)` | 通过服务提交一次性请求，不续期 drive；返回服务接受状态，拒绝/失败不自动重发 |
| 直接 IL | `IceLoongBits.Kick(value=None, *, kick_time_ms=None)`、`IceLoongBits.SetKickTimeMs(kick_time_ms)` | 明确使用关键字避免旧整数档位歧义；后者为直接 IL 的默认值接口 |
| 旧档位 | `SetKickPowerLevel(power_level)` | 已有 1–4 档接口保留 |
| 模拟器 SIM | `XeleratorSimBits.Kick(power_level=None)` | 仍为四档；没有真实毫秒脉冲模型，不支持 `kick_time_ms` |
| LED 外设 | `Peripherals.showLED(ascii_char="", r=255, g=255, b=255)` | 单个可打印 ASCII 字符，RGB 通道整数；空字符串表示清屏 |
| LED 后端 | `ShowAscii(ascii_char, r, g, b)` | 直接 IL 与托管 UART 均有；收到下位机显示应答才返回 True，不申请或续期运动控制权 |

托管模式应优先使用已装配的 `peripheral`，不要重新打开串口。
弹射接口返回成功仅表示请求/协议层成功，不证明实际击球成功；LED 应答不证明可见显示效果。
不同分支的显示仲裁并不完全相同：比赛分支 `fix/turn-with-ball-pi5` 有呼吸灯、手动显示及故障显示优先级；main 不含这一仲裁。
接口依据 Software `e1395785`；比赛分支显示仲裁依据 `6f996593`。硬件使用必须与实际固件版本一致，本次更新只核对源码和离线 CI，未操作比赛机器。

### 队内链路（LINK）

`0x09/0x0A/0x0B` 是双机通信的物理通道，语义在 `LunaPre/communication.py`：

- 旧帧 10 字节：`[0x23, 识别ID, 角色, 状态, x+, y+, x-, y-, 备用, 0x42]`，
  坐标用"正负拆分"（`signed = positive - negative`，每分量 0~0xFF）；
- 扩展帧 16 字节：**前 10 字节保持完整旧帧**，后 6 字节带球位/球速/战术意图，
  未升级队友仍能无损解析前 10 字节；
- `pair_state`：`BOOT`（上电未配对）/`PAIRED`/`LOST`（配过但对端掉线），
  `pair_id=0` 表示未配对；`answer_age_ms=0xFFFF` 表示从未收到 ESP32 应答；
- 意图编码 `INTENT_*`：射门清走廊、要球、正在传球、顶牛、扑救、解围六种，
  `Lsh-Macau.py` 用它做双机协作。

!!! warning "队内链路注释与现状可能不一致（待验证）"
    `LunaPre/communication.py` 的类注释仍保留"真机 LINK 通道尚未适配、只验证了模拟器路径"
    的 TODO，但当前主策略已按 16 字节扩展帧工作。引用这段结论前，请以对应固件/ESP32
    版本的实机验收为准，不要仅凭注释判断真机不可用。

## 链路基准：60 Hz 生产配置

2026-12-03 在 `neikos`（Pi 5 Model B、Ubuntu、CH340）上直接运行生产命令线程测量，
`motion_inhibit=True`、轮速/盘球恒 0、四路相机未接入：

| 运行 | 实际周期 | late | 复合帧 RTT p50 / p95 / max | LINK_GET p50 / max |
| --- | --- | --- | --- | --- |
| 10 s | **59.90 Hz** | 1/600 | 4.55 / 8.91 / 18.32 ms | 2.97 / 11.97 ms |
| 6 s | 59.83 Hz | 1 次 >16.7 ms | 4.57 / 9.34 / 18.24 ms | 2.97 / 11.04 ms |
| 10 s 补丁默认值 | 59.80 Hz | 2/599 | 4.50 / 9.81 / 18.53 ms | 2.97 / 10.14 ms |

结论：60 Hz 已达标（59.8–59.9 Hz），但**没有余量**：复合帧 p50 4.5 ms + 每周期
`LINK_GET` 约 3 ms 已接近 16.7 ms 周期；偶发 17–18 ms 事务直接漏一拍。

### 75 / 100 / 120 Hz 实测

| 目标 | 配置 | 实际周期 | late | 结论 |
| --- | --- | --- | --- | --- |
| 75 Hz | 逐项去掉 flush、LINK 降到 30 Hz、慢变量 2 Hz、超时 10 ms | 73.4–74.5 Hz | 0.7–2.2% | 可上真机，非硬实时；最坏漏 1 拍 |
| 100 Hz | LINK 30 Hz + 慢变量 2 Hz + 超时 10 ms | 96–97 Hz | 3–4% | 平均达标但抖动大，**不作比赛默认** |
| 120 Hz | LINK 20 Hz + 慢变量 2 Hz + 超时 10 ms | 115.2 Hz | 4.1% | 平均能到，抖动不可接受 |

时延分解（75 Hz 预算 13.3 ms）：

1. 复合帧本身 2.5 ms（小帧）到 4.5 ms（带慢变量）；
2. `LINK_GET` 约 3 ms，原实现每周期一次、超时 50 ms——一次丢应答会吞 2–3 个 60 Hz 周期；
   对端约 20 Hz 发包，30 Hz 轮询已够，超时压到 10 ms；
3. 慢变量不是免费的：`GET_DRIBBLE_CURRENT` + `GET_BATTERY_VOLTAGE` 每周期查询让复合帧
   从 2.5 ms 涨到 4.5 ms；盘球电流是持球检测输入（`DRIBBLE_LOAD_ENGAGE_S=0.05`），
   不建议低于 30 Hz；
4. `flush()` 在 CH340 上只 0.2–0.4 ms，但在 Jetson `ttyTHS` 上单次约 10 ms
   （仓库 `link_latency_test.py` 记录），同一份代码可能因此掉到 20–40 Hz，所以默认关；
5. 剩余抖动来自 USB/固件，不来自 Python 调度：绑核、CPU 对比都没有改善；要把 100 Hz
   做稳，需要减少每周期事务数（固件把 LINK 数据并入复合帧应答，或独立 UART），
   而不是继续调 Python 参数。

!!! note "这些数字的边界"
    只测了 neikos（Pi 5 + CH340），philia/skemma（Jetson + `ttyTHS`）没有本次实测数据；
    测试时四路相机未接入，视觉/Hailo 负载下的 USB 抖动未覆盖；只跑 25 s 以内短时稳定段
    （`motion_inhibit` 有 30 s 看门狗），不是数小时稳定性验收，也不是比赛表现验收。

## 配置与调参

`Comm` 段（`src/ReasonData/data/config.json`，缺省值见 `ReasonData/config.py`）：

```json
"Comm": {
  "CommandHz": 60.0,
  "LinkPollHz": 30.0,
  "SlowPollHz": 0.0,
  "LinkTimeoutS": 0.01,
  "FlushAfterWrite": false
}
```

| 键 | 默认 | 调整建议 |
| --- | --- | --- |
| `CommandHz` | 60 | 生产保持 60；真机试 75 改这一项并复核 `late` |
| `LinkPollHz` | 30 | 对端约 20 Hz 发包，30 足够；`0` 恢复逐周期 |
| `SlowPollHz` | 0（逐周期） | 75/100 Hz 实验建议 30；盘球电流是持球输入，不建议更低 |
| `LinkTimeoutS` | 0.01 | 会被强制压在命令周期的 80% 内 |
| `FlushAfterWrite` | false | Jetson `ttyTHS` 上打开会显著拖慢；只有维护脚本需要"写完立刻关端口"时才开 |

老 `config.json` 没有 `Comm` 段时保持原行为（60 Hz、逐周期轮询、事务内 flush），
唯一变化是 `LINK_GET` 超时也被压在周期 80% 内。**不要直接**把 100 Hz 写进比赛配置。

## 安全机制

| 机制 | 触发 | 行为 |
| --- | --- | --- |
| 运动抑制 `MotionInhibit` | `safety.json` 显式开启（或构造参数） | 线上轮速强制 0、盘球强制 0、`KICK` 整条丢弃；进入时告警，30 s 看门狗到期强制 `os._exit(3)` |
| 指令超时 | 串口读超时/短读 | 单次事务超时 0.05 s；`LINK_GET` 单独超时；短读丢弃尾部记录但保留已对齐记录 |
| 航向突变拦截 | 相邻位姿 `dyaw ≥ 150°` | `Sensor` 拦截并判 `yaw_jump`，新航向场内稳定 0.8 s（视觉印证 0.25 s）才改认；`GetFreshYaw(max_age_s)` 仍按新鲜度返回 |
| 电池无效哨兵 | 电压 ≤ 1.0 V | 视为固件 ADC 未就绪，不更新 `battery_voltage`（避免把 0 V 当真实电压） |
| 拿放闸门 | `Motion.MotionGate.Enabled=True` 且 `0x11` 能力位支持 | 按 `PollHz=2` 轮询 `0x10`；未支持/超时对外为 `UNKNOWN`，绝不沿用旧 `GROUNDED` |
| 关闭收尾 | `close()` / `shutdown()` | 置零轮速/盘球、补发收尾帧、flush、关端口；之后禁止隐式重连 |
| 电机许可 | 裁判解锁引脚 + `Car.CanMove()` | 无许可时策略停车、关外设；通信层不绕过 |

`MotionInhibit` 是**台架/测试专用**开关，放在独立的 `safety.json` 是刻意的：
它会随仓库/配置传播到别的机器上，所以不能塞进 `config.json`。开启后 `KICK` 请求整条不发；浮点接口并不改变运动抑制规则。

## 复现与排查

### 复现基准

```bash
# 在机器人上，端口空闲、车架空或 motion_inhibit=True
PYTHONPATH=src venv/bin/python -m tools.comm_bench --seconds 25 \
  --rate 75 --noflush --link-interval 0.033 --slow-interval 0.033 --link-timeout 0.01
```

工具默认强制 `motion_inhibit=True`，轮速/盘球恒 0；`--seconds` 不要超过 25，
否则 30 s 看门狗会杀进程。工具会打印实际周期、late 计数与每类事务的 p50/p95/max。

队内链路延迟单独测（两台机器同时跑）：

```bash
python3 link_latency_test.py --rate 20 --seconds 30 --echo
```

Jetson 上串口完全不应答（但板子正常、进程没占用）通常是 `tegra_hsuart` 驱动卡死，
重配置端口即可恢复：

```bash
stty -F /dev/ttyTHS1 460800 cs8 -cstopb -parenb -crtscts clocal raw
```

### 失败排查表

| 现象 | 可能原因 | 排查 | 处理 |
| --- | --- | --- | --- |
| `Permission denied` 打开串口 | 用户不在 `dialout`、udev 规则未装 | `ls -l /dev/iceloong /dev/ttyUSB0`、`id` | `scripts/udev-gen.sh` 生成规则；`scripts/ensure_ttyTHS1_permissions.sh` 修权限 |
| 找不到端口 | 设备未枚举 / udev 没建固定名 | `lsusb`、`dmesg` | 查 CH340/CP210x 驱动（`install_ch340_driver.sh`）；用 `--port` 显式指定 |
| 帧全错/位姿全 INF | 波特率或固件版本不匹配 | 量 `460800`；读 `GET_POSE` 应答长度 | 上位机与固件必须配套（`Electronic-Design 7d1f986`） |
| 位姿解析出 0 或乱码 | 新旧协议混用 | 应答应为 `1+20` 字节 | 确认固件 `GET_POSE` 是 5 轴版本；旧固件不能混用 |
| 周期只有 20–40 Hz | Jetson 上事务内 `flush()` | 看 `Comm.FlushAfterWrite` | 默认关；用 `comm_bench --noflush` 复核 |
| 偶发 late / 漏拍 | USB/固件抖动、LINK 超时过大 | `late` 计数、复合帧 max | 降 `LinkPollHz`、压 `LinkTimeoutS`、慢变量降频；先看 max 再怀疑 Python |
| 队内看不到队友 | ESP32 未配对/掉线 | `Bits.GetLinkStatus()` 的 `pair_state`/`answer_age_ms` | `BOOT`=刚上电、`LOST`=对端掉线；检查 ESP32 供电与天线 |
| 弹射不发/连发白踢 | motion inhibit、电容未充电 | `GetMotionInhibit()`、调用间隔 | 核对许可状态、后端和请求间隔；保持现有运动保护 |
| 电池电压一直 `None` | 固件 ADC 未就绪（≤1.0 V 哨兵） | `GetBatteryVoltage()`、固件版本 | 等固件采样或升级固件；不要用 0 V 判断没电 |

!!! warning "协议版本必须成对切换"
    `README.md` 明确：`v9.0.0-rc.1` 之后 IceLoong 切到 `Electronic-Design 7d1f986` 协议，
    新版 `RESET_POSE=0x02`、`GET_POSE=0x03` 返回 **5 个 ESKF 状态值**，旧固件与新上位机
    无法混用。`docs/comm_link_benchmark.md` 里记录的新协议固件却是 `GET_POSE=0x04`、
    应答 `0x84 + 24 字节`，与本页代码里的 `0x03 + 20 字节` 不同——引用该报告的数字时
    先确认它对应的固件 revision（**待验证**）。升级/回滚前先备份 `src/ReasonData/data/`，
    上位机与固件一起切换。

## 延伸阅读

- 位姿如何被消费与校验：[运动控制](control.md)
- 视觉进程与策略进程的数据链路：[视觉与定位](perception.md)
- 面板如何显示链路/电池/延迟：[控制面板](panels.md)
- 现场部署与串口权限：[运维与发布](../operations.md)
