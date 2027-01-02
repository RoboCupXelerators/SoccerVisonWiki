# 上下位机通信

上位机（Linux：策略/视觉/决策）与下位机（STM32 运动控制器）之间只有一条串口：
上位机按控制周期发送四轮 RPM、盘球功率，按需发送一次性弹射和显示请求，下位机回位姿（ESKF 五轴）、裁判解锁引脚、
盘球电流、电池电压，并转发队内链路数据。本页讲清 Bits 协议栈、60 Hz 生产节拍与 75/100 Hz
实测边界、安全机制和现场排查。默认配置的结论先行：**60 Hz 达标但没余量，75 Hz 可上真机，
100 Hz 不作为比赛默认值**。

!!! note "直接模式由 Bits 持串口；托管模式由 `xel-uart` 持串口"
    本页下面描述的是直接模式的 Bits 协议栈和命令线程。当前 main 的托管模式：`xel-uart` 服务独占串口、创建 UART Unix socket，策略通过 `uart_client` 送新决策。控制权是**显式接管 + 待恢复栈**，授权不按空闲时间过期，只有轮速/盘球两个执行轴按 `ttl_s`（默认 150 ms）归零；查询状态和相机轮询不续期。串口掉线/裁判锁定失权且无人接管时，同一策略会自动重新登记。**不要让策略进程再直接打开串口与 `xel-uart` 抢设备。** 服务组成、控制权、订阅与回滚见[托管运行时](../managed-runtime.md)。

## 一页结论

| 项 | 值 | 代码/文档 |
| --- | --- | --- |
| 串口 | `/dev/iceloong`（udev 固定名）/ `/dev/ttyUSB0` / `/dev/ttyTHS1` | `Ports.IceLoongPort` |
| 波特率 / 帧格式 | `460800`、8N1 | `IceLoongBits(port, baudrate)` |
| 生产命令频率 | `Comm.CommandHz=60` | `ReasonData/config.py` |
| 队内链路轮询 | `Comm.LinkPollHz=30` | 同上 |
| 单次事务超时 | `LinkTimeoutS=0.01`，强制 ≤ 命令周期 80% | 同上 |
| 固件配套 | `Electronic-Design 61ac378`：USART1 序号 + TLV + CRC-16/CCITT-FALSE（`RESET_POSE=0x02`、`GET_POSE=0x03` 五轴） | `src/utils/iceloong_protocol.py`、`README.md` |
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
提供同名接口。线上帧格式由 `src/utils/iceloong_protocol.py` 实现，与 `Electronic-Design 61ac378`
的 `commands_zh-CN.md` 对应；`IceLoongBits` 只做命令语义、节拍和权限。

命令 ID 不变，但**线上应答改为逐 TLV 回显请求的命令号**，`cmd | 0x80` 只存在于 Python 返回元组：

| 命令 | ID | 应答载荷（TLV 值长度） | 用途 |
| --- | --- | --- | --- |
| `HAND_SHAKE` | `0x01` | 空 | 打开串口/固件复位后握手；**必须单独成帧** |
| `RESET_POSE` | `0x02` | 空 | 请求重置 ESKF |
| `GET_POSE` | `0x03` | 20 字节（5×float32） | 位姿 `x/y(mm) + yaw(deg) + vx/vy(mm/s)`；5 个 INF 表示未初始化 |
| `SET_WHEELS_SPEED` | `0x04` | 空 | 四轮 RPM（float32×4），必须是有限值 |
| `KICK` | `0x05` | 空 | 弹射导通时间（float32 ms）；旧 1–4 档由上位机映射为 8/10/11/50 ms |
| `SET_DRIBBLE_SPEED` | `0x06` | 空 | 盘球功率 0–1 |
| `GET_REFEREE_UNLOCK_PIN` | `0x07` | 1 字节（0/1） | 裁判解锁引脚 |
| `MORSE_PLAY` | `0x08` | 空 | 蜂鸣/摩斯提示，1..23 个可打印 ASCII |
| `LINK_SEND` | `0x09` | 空 | 向队友发 Link 帧（首字节标志位 0/1，可附带本机位姿，总长 ≤224） |
| `LINK_GET` | `0x0A` | 变长 | 取队友最新 Link 帧（单独事务） |
| `LINK_STATUS` | `0x0B` | 5 字节（`<HBH`） | 配对状态 `pair_id/pair_state/answer_age_ms`，`pair_state` 只允许 0/1/2 |
| `GET_DRIBBLE_CURRENT` | `0x0C` | 4 字节 float | 盘球电流（A） |
| `GET_BATTERY_VOLTAGE` | `0x0D` | 4 字节 float | 电池电压（V） |
| `GET_PAGE_COUNT` | `0x0E` | 1 字节 | 主板 PAGE 键上升沿计数（0..255 饱和、固件读后清零） |
| `SHOW_ASCII` | `0x0F` | 空（请求值 4 字节：字符+RGB） | 单字符点阵与 RGB 显示 |
| `GET_MOTION_GATE` | `0x10` | 1 字节 | 拿起/放下闸门状态（固件可选，默认不探测；`0x11` 能力位 0x0002 才轮询） |
| `GET_CAPABILITIES` | `0x11` | 2 字节（`<H`） | 能力位（bit1 = 支持 `0x10`） |

组帧要点（2026-12-30 换成 USART1 协议后）：

- **帧结构**：`类型(1B) + 载荷长度(2B ≤244) + seq(4B)` + TLV 载荷 + `CRC-16/CCITT-FALSE(2B)`，小端；类型 1=请求、2=应答、3=错误。载荷是连续 TLV：`cmd(1B) + 长度(1B) + 值`，长度 2..244。
- **序号与顺序**：应答必须回显请求的 `seq`，并**按请求顺序**返回同序 TLV；顺序不符、缺命令、长度不符、CRC 错都整帧丢弃（`unpack_frame`/`response` 抛 `ValueError`），错误帧解析成 `BoardError(code, offset)`。
- **复合帧**：多命令一次事务（`request()` 先把整批加入并预留最坏应答长度，超 244 字节直接拒绝）；重复命令 ID 拒绝。`HAND_SHAKE`、`LINK_GET` 必须单独发。
- **不重放**：超时的 `KICK`/`RESET_POSE` 不会再发一次；读取预算按 `seq` 跳过完整的过期帧，截断帧直接判失败。
- **事务超时**：控制复合帧预算由调度器当前拍推导（60/75 Hz 大约下个节拍加余量，最低 20 ms 地板）；普通查询和一次性动作仍是 0.05 s，`LINK_GET` 用 `link_response_timeout_s`（默认 10 ms，且 ≤ 周期 80%）。
- **异常恢复**：串口 I/O 异常（含 POSIX `tcflush` 抛出的 `termios.error`）→ 计数、关端口、重开、重新握手；命令线程不退出。重新打开时按需再探测 `GET_CAPABILITIES`。
- **关闭**：`close()` 先补发零轮速/零盘球收尾帧，再 flush、关端口，之后禁止隐式重连。

!!! warning "旧协议与新协议互不相通"
    `Electronic-Design 7d1f986` 及更早的“`0x00` 开头、`cmd|0x80` 结尾”逐字节协议已经不能配当前 `main`：新固件要求 CRC16 与序号，旧固件读不懂 TLV 帧。`docs/comm_link_benchmark.md` 里的历史基准都在旧协议下测得，只作当时记录；复测前先同步刷新主板固件。

### 主板状态灯与 PAGE（2026-12-30）

`xel-uart`（直连时是当前 LunaPre 运行时）作为串口所有者，用 `0x0F` 自动驱动点阵，不需要启动策略或打开面板：

| 显示 | 判断依据 |
| --- | --- |
| 绿色 `O` 呼吸（3 s 一轮） | 集线器在线且主板定位正常；不代表裁判已解锁，首次定位前 3 s 不亮 |
| 红色 `C` | 启动时缺 CameraHub（CH335F，`1a86:8094`）或被拔；托管模式还查四路采集与识别帧，任一 0.5 s 无新帧；恢复要四路与识别都持续更新 0.5 s |
| 蓝色 `L` | 主板持续报定位无效，或原始 x/y/航向三个数同时完全不变 0.5 s，或超出场地 30 cm 持续 0.5 s；恢复要有效位姿连续更新 0.5 s |
| 红蓝每秒交替 | 两类故障同时存在 |

- 状态灯默认开启；故障期间普通显示请求被拒绝，恢复后还原上一次成功设置的字符（默认绿色呼吸）。自动灯效每秒最多更新 20 次，随控制复合帧一起发，不额外占串口事务或运动权限。
- **PAGE 键切换自动状态灯**：按一下关闭、再按一下开启。串口所有者每拍最多读 5 次 `0x0E`，奇数差额才切换；不完整应答不切换、不重放缓存。关闭期间 `peripheral.showLED(...)` 可自定义显示；重启服务或直连进程后恢复默认开启。不要让别的程序同时读 PAGE 或跑手动 `doctor led`。
- 只读字段：`state.status_led_enabled`（开关）、`state.led_ack`（主板最近确认的 `[ASCII, R, G, B]`，未确认时为 `null`，不能证明灯珠实际发光）。
- **已知盲区**：`0x83`/`0x03` 只有融合位姿和速度，没有雷达扫描计数；雷达停转但惯导仍更新时上位机可能发现不了。串口静默时无法更新点阵，也不会因此判定雷达掉线。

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
main 自 `1ac46e5` 起也有呼吸灯、手动显示与故障显示优先级（见上一节），比赛分支 `fix/turn-with-ball-pi5` 的早期仲裁已被移植过来，两者不再有这一差异。
接口依据 Software `e1395785`（弹射/LED 门面）与 `1ac46e5`（状态灯）；硬件使用必须与实际固件版本一致，本次更新只核对源码和离线 CI，未操作比赛机器。

### 队内链路（LINK）

`0x09/0x0A/0x0B` 是双机通信的物理通道，语义在 `LunaPre/communication.py`：

- 旧帧 10 字节：`[0x23, 识别ID, 角色, 状态, x+, y+, x-, y-, 备用, 0x42]`，
  坐标用"正负拆分"（`signed = positive - negative`，每分量 0~0xFF）；
- 扩展帧 16 字节：**前 10 字节保持完整旧帧**，后 6 字节带球位/球速/战术意图，
  未升级队友仍能无损解析前 10 字节；
- `pair_state`：`BOOT`（上电未配对）/`PAIRED`/`LOST`（配过但对端掉线），
  `pair_id=0` 表示未配对；`answer_age_ms=0xFFFF` 表示从未收到 ESP32 应答；
- **位置未知**（#101）：四个坐标字节全为 `0xFF` 表示发送方不知道自己在哪（定位丢失或镜像时），解析得到
  `signed_xy=None`、`yaw_deg=None`，接收端不会把队友误认为站在 `(0, 0)`；旧版接收端照减法得到 `(0, 0)`，与原行为相同；
- 意图编码 `INTENT_*`：射门清走廊、要球、正在传球、顶牛、扑救、解围六种，
  `Lsh-Macau.py` 用它做双机协作。

托管模式下的队友链路（2026-12-25）：

- `xel-panel` 单元关闭 `XEL_AUTO_TEAM_LINK`。面板进程启动只读的 `PassiveTeamLink`：只 `Receive()` `xel-uart`
  快照里已经轮询到的 LINK 数据，恢复 `PeerOnline`、队友状态帧和队友位姿，**绝不发送 `LINK_SEND`，也不申请控制权**。
- 面板的 `/api/state.peer_link` 改走 `UartClient` 的缓存 getter（原来读不到 `link_*` 属性，全是 `None`），
  新增 `connected`：ESP32 报 `pair_state=1`、`pair_id≠0` 且 `answer_age_ms ≤ 500 ms` 为真；
  `online` 仍是严格的新鲜队友帧语义。双机已配对但暂无队友帧时状态栏显示「队友已连接」。
- 托管自动队友心跳过去靠 `CommandLine["LINK_SEND"]` 判断「策略已发帧」，但 `UartClient` 没有这个队列，
  心跳会覆盖策略的 16 字节扩展帧。现在 `uart_client.send_link_data` 成功时递增本地 `_link_send_seq`，
  `AutoTeamLink.Step` 看到序号变化就让出一个周期；直连 `IceLoongBits` 的 `CommandLine` 分支保持不变。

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
| 帧全错/位姿全 INF | 波特率或固件版本不匹配；新旧协议混用 | 看是否报 CRC/长度/`seq` 错误或 `BoardError(code, offset)` | 上位机与固件必须配套（`Electronic-Design 61ac378`）；CRC 错先查波特率与接线，`seq` 不匹配查是否有第二个进程在读写串口 |
| 位姿解析出 0 或乱码 | TLV 顺序或长度不符 | `GET_POSE` 应答值应为 20 字节（5×float） | 确认固件是 61ac378 的 USART1 协议；不要用旧固件或旧上位机混搭 |
| 灯一直亮红 `C` / 蓝 `L` | 四路帧或识别帧 0.5 s 无新帧；定位镜像或冻结 | `state.led_ack`、`/api/state` 的 `hailo`、`robot_pose_valid`、`raw pose` | 先看对应相机/识别/Hailo，再看主板位姿；按 PAGE 可临时关闭自动灯效 |
| 周期只有 20–40 Hz | Jetson 上事务内 `flush()` | 看 `Comm.FlushAfterWrite` | 默认关；用 `comm_bench --noflush` 复核 |
| 偶发 late / 漏拍 | USB/固件抖动、LINK 超时过大 | `late` 计数、复合帧 max | 降 `LinkPollHz`、压 `LinkTimeoutS`、慢变量降频；先看 max 再怀疑 Python |
| 队内看不到队友 | ESP32 未配对/掉线 | `Bits.GetLinkStatus()` 的 `pair_state`/`answer_age_ms` | `BOOT`=刚上电、`LOST`=对端掉线；检查 ESP32 供电与天线 |
| 弹射不发/连发白踢 | motion inhibit、电容未充电 | `GetMotionInhibit()`、调用间隔 | 核对许可状态、后端和请求间隔；保持现有运动保护 |
| 托管面板 `peer_link` 全空 / 队友已配对但显示缺失 | 旧版面板读不到 `UartClient` 的 `link_*` 属性 | `/api/state.peer_link.connected`、`pair_state`、`answer_age_ms` | 升级到含 `PassiveTeamLink` 的提交；`connected=true` 但无帧时显示「队友已连接」属正常 |
| 可选串口裁判行被拆成两次到达后漏掉 STOP | 旧版按整行 `readline()` 直接喂解码器（#106） | 裁判串口日志、`RefereeProvider` | 现会缓存半行并重试解码；单独到达的 `STOP` 不再丢 |
| 电池电压一直 `None` | 固件 ADC 未就绪（≤1.0 V 哨兵） | `GetBatteryVoltage()`、固件版本 | 等固件采样或升级固件；不要用 0 V 判断没电 |

!!! warning "协议版本必须成对切换"
    当前 `main` 的 IceLoong 协议是 `Electronic-Design 61ac378` 的 USART1 序号 + TLV + CRC16，
    `RESET_POSE=0x02`、`GET_POSE=0x03` 返 **5 个 ESKF 状态值（20 字节）**。`README.md`
    里的 `7d1f986` 是上一代逐字节协议，和当前代码不兼容；`docs/comm_link_benchmark.md`
    的吞吐/时延数字也是在旧协议下测的，换协议后没有重测（**待验证**）。升级/回滚前先备份
    `src/ReasonData/data/`，上位机与固件一起切换。

## 延伸阅读

- 位姿如何被消费与校验：[运动控制](control.md)
- 视觉进程与策略进程的数据链路：[视觉与定位](perception.md)
- 面板如何显示链路/电池/延迟：[控制面板](panels.md)
- 现场部署与串口权限：[运维与发布](../operations.md)
