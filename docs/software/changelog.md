# 版本记录

Software 仓库采用 **Keep a Changelog 1.1.0 + SemVer 2.0.0**：`CHANGELOG.md` 记录所有正式版与明确标注的分支预发布，`docs/releases/` 存每个版本的发布说明与使用指南。本页按版本线整理每个版本的 2–4 条重点、当前五层架构预发布（`v9.0.0-rc.1`）的破坏性变化，以及 2026 年 9–10 月的阶段更新摘要，最后说明怎么读、怎么新增一条版本记录。

!!! warning "版本线不能跨分支直接比较"
    `v9.0.0-rc.1` 来自 `refactor/pi5-jetson-architecture` 分支；`v8.2.0-rc.1` 是 `fix/acceptance-20261101` 验收分支的预发布，两者**互不为祖先**。旧 `fix/turn-with-ball-pi5` 的 README 验证数字也不是任何 release tag 的验收结论。本 Wiki 以 `main@58e9900`（2027-01-01）为基线，另外收录 philia 的 `feat/navigation-follow-expression@c9f749a`（本地 cherry-pick `1aaa8d9`）未合并功能；两段分开列出。引用版本结论前先确认分支和 tag。

## main 开发线摘要（2026-12-25 → 2027-01-01，`58e9900`）

依旧**没有新版本 tag**；`Software/CHANGELOG.md` 仍记在 `[Unreleased]`。这一段以“换协议 + 去开环倍率 + 视觉/定位对齐”为主，改动集中在赛场行为，验收几乎全部来自离线单测。

| 主题 | 变更 | 验证/边界 |
|---|---|---|
| 串口协议换 USART1（`f4c3825`、`7306d35`、`151824b`） | 新编解码层 `src/utils/iceloong_protocol.py` 对齐 `Electronic-Design 61ac378`：帧 = 类型 + 长度 + `seq` + TLV 载荷 + CRC-16/CCITT-FALSE，长度 2..244；`HAND_SHAKE` 必须单独发；应答按请求顺序校验并回显同一 `seq`，错误帧给 `BoardError(code, offset)`；Python 侧元组仍用 `cmd \| 0x80` 标签。超时的 `KICK`/`RESET_POSE` 绝不重放；POSIX `tcflush` 断连走串口故障重连路径 | 单测与 PTY 夹具；未在真固件上做兼容验收，上下位机必须同批切换。详见[上下位机通信](modules/communication.md) |
| 主板状态灯与 PAGE 键（`1ac46e5`、`62f3546`、`1b78040`、`5edeb45`） | 串口所有者自动驱动 `0x0F` 点阵：绿 `O` 呼吸=集线器在线且定位正常，红 `C`=CameraHub/四路帧或识别帧 >0.5 s 无新帧，蓝 `L`=定位无效/原始三元组重复 0.5 s/场外 30 cm，红蓝交替=两者同时；PAGE（`0x0E` 读后清零）奇数次关闭、偶数次开启；`state.status_led_enabled`、`state.led_ack` 可查；`ShootBall(kick_time_ms)` / `peripheral.showLED` 沿用 | 只在源码与离线测试核对，未在比赛机器上看实际灯效；蓝灯不能发现“雷达停转但惯导仍在更新”的情况 |
| 速度：直接物理轮端 RPM（`e720762`、`58e9900`） | 取消开环 1.3 倍率与 `Chassis.YawRateScale`，`vx/vy/wz` 按轮半径 `r` 与底盘半径 `R` 直接换算（纯前进 `\|vx\|×60/(2πr)`，纯转向 `\|wz\|×R/(6r)` RPM）；首次读旧配置会备份 `cfg.cache.json` 并删掉失效项；Eleos IL 开环另有 `use_eleos_open_loop()` 参数档（MLP/Pos2Pos/LockBallSlip/Lsh-Macau） | 迁移表与换算只是稳态估算，混合运动仍受转向降速/斜坡/上限影响；Eleos 新参数基于取消倍率前的响应推算，**未做真车复测** |
| 视觉后端与球门判色（`56b95f2`、`4399f5a`、`36c1663`） | Jetson `TunaIntelligence` 默认 `ArisuModel_v2.2n.engine`（480×640、batch 4、FP16、内置 NMS；1.2s/2.0n/2.1n 配置迁移）；球门颜色改由同帧原图 `goal_color.confirm_goal_color` 确认，证据不足发布空结果；球宽与上切线矛盾时不再当成遮挡 | 模型只给字节数/SHA-256 与构建环境（Philia Orin Nano Super、TensorRT 10.3.0.30、CUDA 12.5），无新精度/召回数字 |
| 视觉与位姿对齐（`7f7a0be`、`8da1465`、`bb9b3a5`、`b57d192`） | 球投影按采集时间在 `GetPoseAt` 的单调位姿历史里插值（`Calibration/BallPoseDelayMs.txt` 可选 0–100 ms，默认 0，不改变观测新鲜度）；多相机同时刻未裁剪观测按方差融合；子像素球心保留、横向运动模糊不再把距离拉短；`GoalBBoxUpdate` 与原始诊断同批原子发布，面板拿到原始球坐标与四路 letterbox 坐标 | 单测 + `test_ipm_enhancements`；未做真机标定复核，`BallPoseDelayMs` 默认 0 表示未校准 |
| 定位与航向恢复（#120、#126、#127、#130/#131、#113、#109） | 新增 `utils/yaw_continuity.py` 的 `YawContinuityGate`：相差 ≥150° 的航向要连续 0.8 s 一致才改认；丢位姿后的残余镜像必须“回到原位且同向”才算恢复，恢复未决时 `GetPose()` 返回 `None` 且不把原始航向当视觉先验；航向重复 0.5 s 只判“疑似冻结”，已确认裁判停车时不再误判 ESKF 停摆；航向来自同源 IMU 时视觉位姿不再自证；导航与推算诊断共用同一速度上限 | 单测覆盖 post-gap、vision-only、referee stop；真机雷达停转/镜像尚未验收。详见[运动控制](modules/control.md)、[视觉与定位](modules/perception.md) |
| 锁球、带球转向与面板（#148、#109、#114/#116/#118） | LockBall 加入 `vx ≤ sqrt(v_end² + 2a·dist)` 刹车曲线、偏心限速、腮部退让、`HOLD_INDEX_RATIO=0.55` 与实时空载基线；`orbit_turn` 消除慢速瞄准死区与前漂；`LockBallSlip` 用曝光后转角重排追球历史、横移限幅；托管新增 `strategy_retry_pending`（首次 selected acquire 遇 `stop_unconfirmed`/`referee_locked` 可保留待申请）、面板状态栏区分裁判锁定与“未持权”、手控 token 瞬时错误死锁修复；`xel-run` 在 MLP 预检前声明策略入口以恢复默认运行档案（#96） | 参数来自 Eleos 实车遥测和 10 轮扫描，多数未再上车；平台相关只到单测与 `web/control_panel` 前端测试 |
| 文档与 CI | `README.md` 默认中文（英文版单独文件，`2db86bd`、`ba1b193`）；CI 在 Python 3.11 和 3.12 跑离线测试（`598f63b`）；速度换算与 Eleos 策略参数写进 `docs/SPEED_PROFILE.md` | 文档改动不影响运行时；CI 只跑离线用例 |

快速入口：[上下位机通信](modules/communication.md) · [托管运行时](managed-runtime.md) · [速度曲线与速度参数](speed-profile.md) · [视觉与定位](modules/perception.md) · [技能层](modules/skills.md) · [控制面板](modules/panels.md)。

## main 开发线摘要（2026-12-24 → 2026-12-25，`2e74ed5`）

这段改动同样**没有新版本 tag**；`Software` 的 `CHANGELOG.md` 仍把这些放在 `[Unreleased]`。

| 主题 | 变更 | 验证/边界 |
|---|---|---|
| 托管串口控制权：显式接管 + 待恢复栈（#90，12-25） | 授权不再按空闲时间过期，仅轮速/盘球轴仍 `ttl_s=150 ms`；`select_strategy` 只登记不换权，显式 `acquire` 在停车 ACK 后接管并把前任压栈；不再按启动 tick/连接号排序、不发 SIGTERM；面板被接管保留启用状态和令牌并可「拿回控制权」；安全撤权清空待恢复栈 | 单测覆盖接管/恢复/失效；台架物理停车验收仍待补。详见[托管运行时](managed-runtime.md) |
| 串口掉线/裁判锁定自动恢复；掉线提示与遥测 | 同一策略持权时因 `serial_lost`/`health_fault`/`control_ack_stale`/`drive_failed`/`client_disconnected`/`referee_locked` 失权，条件恢复且无人接管会自动重新登记（车会自己重新动）；`UsbWatch` 报出摄像头/CH340/hub 掉线，视觉快照 `hailo` 字段报掉线/重连/恢复；Hailo 关闭卡死 3 s 退出视觉进程、重扫失败立刻重绑 host；`xel-uart` 写 24 h 滚动遥测 `log/uart/` | 串口恢复、USB/Hailo 提示均只在假设备/单测验证；真 Hailo 与拔线场景未验收 |
| 托管单元默认值与面板 | `xel-uart` 样例默认 `--enable-motion`；`xel-panel` 默认监听 `0.0.0.0:8080`（局域网/可改回 loopback）；概览页新增 `xel-vision`/`xel-uart` 重启/停止（`GET /api/services`、`POST /api/services/<id>/<restart|stop>`）；直连 Python 策略在托管 socket 存在时自动接入并登记 | 面板无网络身份认证，仅供可信网络；服务控件仅在托管运行模式可用 |
| 视觉模型与数据 | Jetson `TunaIntelligence` 默认升级到 `ArisuModel_v2.0n.engine`（480×640、batch 4、FP16、内置 NMS），旧 1.2s TensorRT 文件移出仓库；数据集录制修复持续写入（#102），新增 `DatasetRecordStrategyOnly` 只在策略持权时录；SY 仿真视觉按相机独立取流（#104） | 模型数字见 Skemma 12-24 记录，未做精度/召回验收；策略所有权门控未在真机长跑 |
| 通信与队友链路 | 托管面板用只读 `PassiveTeamLink` 恢复 `PeerOnline`/队友位姿，`peer_link.connected` 区分「已配对」与「在线」；托管自动心跳遇策略 `LINK_SEND` 让出一个周期；定位丢失/镜像广播未知位置 `0xFF*4`（#101）；串口裁判半行不丢 STOP（#106） | 依赖 ESP32 配对状态与 LINK 快照；单测与直连/托管平价测试通过 |
| 技能、MLP 与面板安全 | 带球转向（#109，未上真车）：每拍续发盘球功率、6° 偏差恢复修正、停车锁存过期、出脚提前量用 0.1 s 航向差；`Dribble(1.0)` 改为满功率；只看到球门框也算前方遮挡（#105）；面板追球测试/盘球标定须先启用手控（#103），删除从不写数据的 `/api/recording/*`、`/api/sessions*`（#107）；MLP 执行器转向上限 180→360 °/s，`HEADING_RANGE_DEG` 60→120，契约哈希改变需重训 | MLP 旧权重被拒；带球转向清单标注未上真车；盘球标定需重做 |
| 运行时与清理 | `managed_runtime.uart_socket_path()` 在默认 socket 存活时自动接入 `xel-uart`（含交互式 `from LunaPre import *`）；直连冲突给出可执行提示；删除 `configs/` 快照目录；`xel-run` 启动的任意目录策略自动录运行档案（`status` 分 `completed`/`interrupted`/`crashed`）；托管策略档案新增 `MotionPermission.*`/`UartService.<op>` 事件；追踪调用栈按文件名缓存（x86 容器事件 P95 增量 2.649→0.518 ms） | 新追踪基准未在目标机复测；`main` 合并后在 macOS SIM 跑 837 通过/13 跳过 |

快速入口：[托管运行时](managed-runtime.md) · [策略追踪与函数时间线](strategy-trace.md) · [视觉与定位](modules/perception.md) · [控制面板](modules/panels.md) · [MLP 连续策略](modules/mlp.md) · [上下位机通信](modules/communication.md)。

!!! note "API 数据的来源"
    `docs/api/api_data.json` 是**混合快照**（2027-01-02 重建，`source.commit=58e9900`，304 个符号）：主体由 `main@58e9900` 生成；`FollowExpression`、`StopFollowExpression`、`compile_path_expression`、`Navigation._abort_follow` 4 个符号只存在于 philia 的 `feat/navigation-follow-expression@c9f749a`（本地 cherry-pick `1aaa8d9`），按原样保留并单独标注 `source.commit=1aaa8d9`；`Peripherals.ShootBall`、`Peripherals.showLED`、`IceLoongBits.{Kick,SetKickPowerLevel,SetKickTimeMs,ShowAscii}`、`XeleratorSimBits.Kick`、`uart_client.{kick,show_ascii}` 带 `source.commit=e1395785` 与 `bound_interface=true`，页面会提示“请使用已装配对象”。**不要整文件直接覆盖**：直接用 `tools/build_api_data.py --software ../Software` 会丢掉分支的 4 个符号与 `uart_client.{kick,show_ascii}` 两个覆盖页（`docs-check` 工作流会校验这两个页面），要重生成时请把保留项合并回去。

## main 开发线摘要（2026-12-13 → 2026-12-21，`2c50e45`）

这段改动**尚无新版本 tag**，不是正式发布；下列只列可从本地源码/评审记录复核的能力与边界。

| 主题 | 变更 | 验证/边界 |
|---|---|---|
| 策略追踪：函数时间线（#96） | `strategy_trace` 两入口共用开关解析；`Trace.Enabled=true` 默认只记事件，`Native=false`、`NativeArgs=false`；Native 用 VizTracer 1.1.1 原装 Perfetto v52；左侧雷达轨迹与右侧函数区间双向定位；新增 `navigation_calls(events, metadata)` 按显式 `cause_id` 复盘事件-only 的 `Pos2Pos`/`velocity_guard`；运行中 checkpoint 只登记并等 step 边界 | Skemma 固定合成球轨迹实测（2026-12-17）：仅事件 P95 3.737 ms vs 关闭 3.313 ms；Native 无参数 P95 6.726 ms；Native 含参数 P50 26.080 ms、超期 100%；不够独立实机验收。详见[策略追踪](strategy-trace.md) |
| 托管运行时与服务（#90） | `xel-uart` / `xel-vision` / `xel-panel` 三项用户服务；`xel-run` 预检、登记和切换策略；当时为 150 ms 授权/有效期、新策略优先（**12-25 已改为显式接管 + 待恢复栈，见上节**）；手控 token 分页；MLP `STRATEGY_PREFLIGHT="mlp-policy"` 在 import 前只读校验 5.3 权重 | 有只读/归零应答和四相机并跑记录；失联/强杀/裁判锁定/拔线的最终物理停车仍需台架独立验收。详见[托管运行时](managed-runtime.md) |
| 速度曲线与参数（#20） | 默认只来自 `DEFAULT_CONFIG`，类型/单位/域统一校验；`Car` 私有 COW 参数快照；预览/应用 API 与只读 `GetVelocityDiagnostics()`；轮速上限/转向降速/饱和/斜率等统一 | Orin Nano Super 上诊断/预览 p99 低于 0.5 ms 预算（函数调用计时，不含网络/绘制/物理）。详见[速度曲线与速度参数](speed-profile.md) |
| 连续 MLP 5.0 → 5.3 | 合同升到 **5.3.0**：108 维当前观测 + 五个 114 维时间槽 + 6 位动作掩码，匿名三底盘集合编码、历史对齐、ESP32 队友观测/共享球/传球要球；动作从 4 模式离散技能改为连续运动 + 盘球/踢球请求 | 仓库不附带权重，缺权重直接失败；测试是随机权重/模拟执行器，不证明比赛能力。详见[MLP 连续策略](modules/mlp.md) |
| 视觉/模型导出（#95） | 新增 TensorRT 静态 FP16 引擎导出/验证、Torch/CUDA 回退覆盖、实拍校准与延迟/精度记录 | 数字只对相应模型、输入、设备和校准集成立；须按目标机重测。见本地 `docs/reviews/issue95-vision.md` |
| 其他 | 共享视觉/串口状态独立于策略生命周期；Lsh-Macau 追自由球路径、射门选窗口等在 12-18/19 多次调整 | 单测通过不等于实车表现；本地 CHANGELOG `[Unreleased]` 已注明未上车/未跑模拟器对战 |

快速入口：[策略追踪与函数时间线](strategy-trace.md) · [托管运行时](managed-runtime.md) · [速度曲线与速度参数](speed-profile.md) · [MLP 连续策略](modules/mlp.md) · [Software 总览](index.md)。

## philia 分支功能：参数曲线路径点（2026-12-22，未合入 main）

philia 的 `Software-follow-expression` 工作树在分支 `feat/navigation-follow-expression` 的 `c9f749a` 新增连续路径跟踪，本地等价 cherry-pick 为 `test/navigation-follow-expression@1aaa8d9`。提交只改 `src/skills/navigation.py`、`src/skills/__init__.py`，并新增 `src/tests/test_navigation_follow_expression.py`；与 philia 的三个文件 blob 完全一致。

- **新增 `compile_path_expression(expression, domain, *, samples=65, variable="t")`**：用受限 AST 求值安全地把 `[x_cm, y_cm]` / `[x_cm, y_cm, yaw_deg]` 参数表达式等间隔采样成场地位姿；支持常见数学函数与四则/幂运算，禁止属性、下标、lambda、条件、未知调用；`samples` 2..1024，要求两端点且路径有移动。
- **新增 `Navigation.FollowExpression(...)` / `StopFollowExpression()`**：首拍从当前位置经安全折线规划到所有采样点，之后每拍按累计弧长取前视点（最多 18 cm）、按剩余距离制动，调用 `FieldMoveVector` 连续跟踪；正常途中不因每个采样点停车，仅终点位置+yaw 同时到窗返回 `True`。支持显式 `speed_mps`（默认 1.0，封顶 1.45 m/s）与 `final_yaw`。
- **安全边界**：采样点在禁区直接拒绝；相邻采样点间按现有导航图绕行禁区；前视线遇阻会依次缩短（1、0.5、0.25、0.125 倍）否则 `no_safe_lookahead`；无位姿、无许可、重锚停稳、进入禁区或 2 s 内进展不足 1 cm 会停车并丢弃路线。`Pos2Pos` 会丢弃表达式状态，`StopFollowExpression` 显式停车取消。
- **验证**：本地 `src/tests/test_navigation_follow_expression.py` **25 passed**（2026-12-23，隔离数据目录与空闲示意端口）；测试使用桩底盘/桩时钟，未覆盖实车控制链、轮速限制/定位延迟/跟踪误差，也不证明已部署到 philia 的比赛策略。该分支没有修改 `Lsh-Macau.py`，没有增补正式文档/性能验收；详见[参数曲线路径点](follow-expression.md)。

快速入口：[参数曲线路径点 FollowExpression](follow-expression.md)。

## 版本线总览

| 版本 | 日期 | 类型 | 来源分支 | 一句话重点 |
| --- | --- | --- | --- | --- |
| `v1.0.0` | 2026-10-21 | 正式版（首个按规范整理） | `main` | 三维相机模型 + AprilTag 外参、控制面板 2.0、场地线视觉定位 |
| `v8-20261023` | 2026-10-23 | 正式版（日期标签） | `main` | 过渡版本，使用日期标签，无独立发布说明 |
| `v8.1.0-rc.1` | 2026-10-24 | 预发布 | `feature/strategy-trace-panel` | 策略追踪、轨迹回放与运行现场 dump |
| `v8.1.0-rc.2` | 2026-10-29 | 预发布 | `main@99335a8` + 修复 | Trace 配置、原始位姿记录、坏帧速度反馈修复 |
| `v8.1.0` | 2026-11-01 | 正式版 | `main` | 盘球功率曲线、面板采集、禁区速度守卫、新 IL 协议 |
| `v9.0.0-rc.1` | 2026-12-03 | 架构预发布 | `refactor/pi5-jetson-architecture` | 五层架构切换、只读 WorldModel、`src/skills/` 与示例 |

## 各版本重点

### v1.0.0（2026-10-21）

首个按 Keep a Changelog / SemVer 整理的正式发布，覆盖 `main` 上 178 个提交、186 个文件（`+29,047 / −25,662` 行）。三条主线：

- **三维相机模型 + AprilTag 外参**：`vision_utils/camera_model.py` 用 fisheye 内参和每路 `CamPosRobotCM` / `CamRotRobot` 把像素射线与地面求交；新增一键外参标定（自转 → 采集 → 求解 → 验收 → 原子写入）。
- **控制面板 2.0**：前端重写为原生 ES modules（`core/`、`components/`、`pages/`，无构建步骤、无 CDN），标定页升级为「内参 → AprilTag 外参 → 校验」三步向导。
- **场地线视觉定位 / 数据集录制 / 底盘速度反馈**：新增 `vision_pose`（四路白线/中圈提取 + Gauss–Newton 跟踪 + 全局重定位）、四路原始帧数据集录制，以及共享视觉 `SharedVisionClient`。
- **语义收敛**：射击窗口、坠球点、敌我分类、零速/运动抑制收敛到单一实现，并补齐标定与回放评测工具链。

### v8.1.0-rc.1（2026-10-24）

开发调试用预发布，核心是「把现场带回电脑」：

- 每次策略运行生成独立档案：函数调用/参数/返回值、显式判断因果、原始观测、日志和源码快照。
- Control Panel 策略追踪页：复用雷达场地显示自身/球/其他底盘轨迹，与原生 VizTracer 双向定位。
- 手动保存/正常退出/异常时保存 `scene.coredumpy`，支持 `.xeltrace.zip` 导入导出与离线 CLI 查看。
- 同批包含 #18 修复：统一策略阶段/总 deadline 与进展检测，`Hyperion.U_Shoot` 改为逐 tick 状态机。

### v8.1.0-rc.2（2026-10-29）

- `Trace.Enabled` / `Trace.Native` 配置、视觉与下位机原始位姿记录、回放分层与时间窗口、运动许可边沿事件。
- IL 命令号变化，必须配套固件；运动抑制独立到 `safety.json`，默认 30 秒后结束进程。
- 为规避 VizTracer 原生崩溃，暂停通用返回值采集，保留参数、观测和显式结果。
- 修复空对手列表导致策略启动崩溃、停止期间视觉重启、位姿跳变无限抑制、禁区脱困目标仍在禁区等问题。

### v8.1.0（2026-11-01）

- 控制面板「盘球数据」页：实时电流/球距、带载与空转采集、连续自动采集、一键分析出 HTML/PNG/JSON。
- 盘球功率曲线：拿到球后按秒提升，`Motion.LockBall.Points` 多点折线，面板可拖点编辑、mtime 热更新。
- 禁区速度守卫：直接速度命令在补偿/限幅后仍受 `constrain_robot_velocity` 约束。
- IL 协议新增 `RESET_POSE`，原命令整体后移一位，旧固件/新上位机不可混用。

### v9.0.0-rc.1（2026-12-03）

架构预发布，把决策层 / 技能层 / 执行层正式拆开。它**不是正式版本，也不建议直接用于比赛**：没有真实机器人运动、四相机并发、数小时 USB 稳定性或 Unity 闭环验收，示例和单测只证明 API/时序分支正确。详见下一节。

## v9.0.0-rc.1 的五层架构与运行时变化

| 层 | 主要模块 | 关键变化 |
| --- | --- | --- |
| 0.Base | `ReasonData/`、`strategy_trace.py`、`utils/coordinates` 等 | 坐标/哨兵纯函数集中到共享模块 |
| 1.Perception | `vision_utils/`、`LunaPre/{sensor,vision_link,referee}.py` | 感知只消费位姿输入，视觉/定位是独立进程 |
| 2.WorldModel | `LunaPre/{world_state,positions,peer_view}.py` | `Positions` 只读化；`GetWorldState()` 每拍返回不可变快照 |
| 3.Decision | `Lsh-Macau.py` 等策略 | 决策不再自己动底盘/外设 |
| 4.Skills | `src/skills/`、`LunaPre/strategy_tools.py` | 技能不 import `LunaPre`，可离线测试 |
| 5.Actuation | `LunaPre/{communication,peripherals}.py`、`LunaPre/motion/`、Bits 适配 | 执行与驱动边界 |
| Composition | `LunaPre/{__init__,runtime}.py` | `build_skill_assembly()` 统一装配 |

破坏性接口变化（策略作者必读）：

| 旧写法 | 新写法 |
| --- | --- |
| `from BasicFuc import lockball` | `build_skill_assembly().lockball`（或组合根导出的实时句柄） |
| `UnitedPosition.Pos2Pos(target)` | `navigation.Pos2Pos(target)` / `Navigate2(target)` |
| `UnitedPosition.Move2Path(...)` | `navigation.Move2Path(...)` |
| `UnitedPosition.RestrictedArea()` | `navigation.RestrictedArea()` |
| `UnitedPosition.ShootWindow(...)` / `CanShoot(...)` | `shooting.ShootWindow(...)` / `shooting.CanShoot(...)` |
| 策略里自己 `new LockBall(...)` | 由 `build_skill_assembly()` 注入 |

运行时与配置同时发生了变化：

- **配置只落盘覆盖项**：内存用 `Preference.DEFAULT_CONFIG` 补齐，磁盘只保留与默认值不同的键；模板外旧键会被清掉，迁移前配置保留为 `cfg.cache.json`。
- **LunaPre 仍在 import 时急切初始化** SIM/IL 运行时并绑定真实对象；测试/离线工具应直接 import `skills.*` 或基础模块，避免启动运行时。
- **Comm 配置段**：`CommandHz` 默认 60 Hz，`LINK_GET` 默认 30 Hz、阻塞上限 10 ms、默认不 `flush()`；实测记录见 `docs/comm_link_benchmark.md`。
- **部署**：`deploy/systemd/` 提供每机 `main.service` 与安装脚本，`src/main.py` 由各机本地提供。
- **移除**：旧策略入口 `Hyperion`、`MLPStrategy`、`Czy.*` 等；`src/BasicFuc.py`、`src/LunaPre/navigation.py` 等重复实现；纠偏/补偿类可调参数与 `XEL_*` 纠偏环境变量。

!!! note "预发布不等于实机可用"
    v9.0.0-rc.1 的验证结果：架构 + WorldState/技能/示例组 `82 passed`；本机全量 `1048 passed, 2 failed, 9 skipped`（2 项失败是 macOS pty 资源耗尽）；前端 `46 passed`；**Unity 闭环 / 真机 / 长稳未执行**。升级前需备份 `src/ReasonData/data/`，并让上位机与 IceLoong 固件协议一起切换。

## 2026 年 9–10 月阶段更新摘要

完整过程见团队日志。下面只保留与 Software 版本演进直接相关的节点：

| 时间 | 主题 | 结果 |
| --- | --- | --- |
| 9 月上旬 | 入口与规则 | Atlas 策略与测试补齐；模拟器 RCJA profile 成为可选项；串口命令循环恢复到 50 Hz，合并控制循环提到 60 Hz |
| 9 月中旬 | 模拟器像比赛环境 | 修并行实例端口、球替换连带重置、非法 camera slot；启动器改为向上找工程 `.venv`，避免解释器版本导致策略进程秒退 |
| 9 月下旬 | 澳洲赛前 | `strategy_real_australia.py` 接入；16 字节 Team Link 与单机自动接管；「球在哪」与「有没有持球」拆开（`RobotBallPos` 不再折入持球哨兵） |
| 9 月底—10 月初 | 比赛周与物理 | 现场策略与锁球反复调参后回退固定功率；模拟器 `df.0.1a` 改为胶囊接触 + 有限力矩盘球模型，物理步长 1.25 ms |
| 10 月上旬 | 相机事故 | 面板与策略各起一套视觉 → 抢相机/GPU → 过热 → batch 不匹配 → 四路全灭；「视觉只能有一套」成为硬约束 |
| 10 月中旬 | 拆 LunaPre | `positions.py` 从三千多行拆到约 1051 行，分出 `field` / `ball` / `shooting` / `navigation` / `vision_link` 等；删除记录包装与死代码 |
| 10 月中下旬 | 标定与射门 | 已知尺寸测距取代地面平面主测距；射门窗口改为几何链；敌我分类拆成检测层 + 身份层；`Pos2Pos` 改后台执行 |
| 10 月底 | 版本整理 | v1.0.0 发布，随后 v8.1.0-rc.1 / rc.2 / v8.1.0 进入策略追踪与盘球工具链 |

相关团队页：

- [2026-09 技术大更新总览](../team/log/2026-09-07_主要技术大更新总览.md)：main/legacy 分工、Bits 边界、OTA、PPO 课程学习、评估链路。
- [2026 年 9—10 月 Software 与模拟器工作日志](../team/log/2026-10-19_Software与模拟器工作日志.md)：按周记录相机事故、拆 LunaPre、标定/射门、模拟器物理与未完成 issue。
- [2025-2026 六期日志技术总览](../team/log/2025-2026六期日志技术总览.md)：六期演进背景（视觉硬件、树莓派 5、通信与策略路线）。

## 如何读 CHANGELOG

`CHANGELOG.md` 按 Keep a Changelog 组织，顶部是 `[Unreleased]`，下面按版本倒序。每个版本用固定小节：

| 小节 | 读什么 |
| --- | --- |
| `Added` | 新增能力、配置段、工具；判断「这个功能从哪版开始有」 |
| `Changed` | 行为/接口/默认值变化；升级前最需要看的一节 |
| `Performance` | 实测数字与测量条件；注意区分测试机与目标机 |
| `Fixed` | 缺陷修复；对照 issue 与验证方式 |
| `Removed` | 删除的入口、模块、参数；迁移前先确认替代路径 |

版本号规则（SemVer）：

| 变更 | 版本位 | 例子 |
| --- | --- | --- |
| 不兼容的运行时/接口/配置变更 | MAJOR | 删除旧策略入口、改射门契约 |
| 向后兼容的新功能 | MINOR | 新增视觉定位、数据集录制 |
| 向后兼容的修复/性能/文档 | PATCH | 修裁切框测距、修面板初始化 |
| 预发布 | `-rc.N` | `v8.1.0-rc.1`，不在比赛中使用 |

读法建议：**先看 `[Unreleased]` 和最新正式版的 `Changed` / `Removed`，再看预发布**。正式版发布说明必须包含「兼容性与升级说明 + 已知问题 + 验证结果」；预发布说明会明确写「未完成实机验收」，不要拿预发布的能力清单当现场承诺。

!!! tip "版本号只升不降"
    版本号只升不降；回滚用 git 回退，不重发同号。发布说明里的「回滚」小节写的是运行时/配置步骤，不等于重新打 tag。

## 如何新增一条版本记录

发布规范要求两条线一起写：`CHANGELOG.md` 的一条版本记录，以及 `docs/releases/` 下的发布说明 + 使用指南。步骤：

1. **定版本号**：按 SemVer 判断 MAJOR/MINOR/PATCH；开发分支用 `-rc.N`。
2. **搬 `[Unreleased]`**：把 `CHANGELOG.md` 的 `[Unreleased]` 内容移到新版本标题下，补日期与来源说明。
3. **写发布说明**：`docs/releases/vX.Y.Z.md` 必须包含版本与范围、概述、Added/Changed/Performance/Fixed/Removed、兼容性与升级、已知问题与限制、验证结果、变更注释、贡献者。
4. **写使用指南**：`docs/releases/vX.Y.Z-usage.md`，覆盖环境/启动、配置、标定、视觉定位、数据集录制、面板字段、工具命令、测试验收、故障排查、升级回滚。
5. **更新索引**：在 `docs/releases/README.md` 的版本表里加一行，写清类型与状态。
6. **记录验证**：写出实际执行的命令、`passed/failed/skipped` 数量、未做的验证；环境导致的失败要单独标注。
7. **发布**：提交文档、打 annotated tag、推 tag 与分支；GitHub Release 正文至少保留「重点特性 / 升级说明 / 已知问题 / 验证」四节。

一条版本记录的骨架（照抄后改成实际内容）：

```markdown
## [8.1.0] - 2026-11-01

### Added
- 控制面板「盘球数据」页：实时电流/球距、采集与一键分析。

### Changed
- IL 协议命令号后移，必须配套固件 `MainBoardFirmware`。

### Fixed
- 盘球功率固定 0.3 导致接近/持球功率不足。

### Removed
- 无。
```

!!! warning "发布说明不能只贴 commit 列表"
    自动生成的 commit 列表不解释「为什么改、影响谁、怎么升级」。至少补齐兼容性与升级步骤、已知问题、验证结果三节；把「未做的验证」写出来比隐藏它更有用。

## 版本口径与易混淆点

| 容易混淆 | 事实 |
| --- | --- |
| 当前 main（`2c50e45`）与旧 README 数字 | README 里 1066/1082 等是旧 `fix/turn-with-ball-pi5` 分支的自测记录，不是任何 release tag 或当前 main 重跑的验收结论 |
| `v8-20261023` | 日期标签的正式版，没有独立发布说明文件，不要与 `v8.1.0` 混为同一版 |
| `v8.2.0-rc.1` | `fix/acceptance-20261101` 分支的预发布，与 `v9.0.0-rc.1` 互不为祖先 |
| `v9.0.0-rc.1` 与 MLP | 该预发布 CHANGELOG 写明移除 `src/mlp/` 与 `MLPStrategy.py`；当前 main 包含这两者且合同已为 **5.3.0**（连续策略，不是旧的 4 模式实现），两条分支的结论不要互套 |
| `legacy` 分支 | ROS2 / LD07/LD06 / 旧 DM2325 兼容运行时单独维护，不跟随本版本号 |
| 预发布验证数字 | 只对当时的代码/机器成立；不能作为正式版验收依据 |

**说明**：本页历史版本条目保持原文；新增“main 开发线摘要”对应 `main@2c50e45`（2026-12-21），“philia 分支功能”对应 `feat/navigation-follow-expression@c9f749a`（本地 `1aaa8d9`，2026-12-22），两者都没有新 tag，不冒充正式发布。旧 release、main 与功能分支的关系以 `git log` 和 tag 为准。

## 延伸阅读

- [架构总览](architecture.md)：五层架构与 `v9.0.0-rc.1` 的结构对应。
- [测试与验收](testing.md)：各版本的验证命令与预期量级。
- [调试与排障](debugging.md)：版本升级后行为不对时先查什么。
- [运维与发布](operations.md)：systemd 部署、协议配套与回滚。
- 团队日志：[2026-09 技术大更新总览](../team/log/2026-09-07_主要技术大更新总览.md)、[2026 年 9—10 月工作日志](../team/log/2026-10-19_Software与模拟器工作日志.md)、[2025-2026 六期技术总览](../team/log/2025-2026六期日志技术总览.md)。
