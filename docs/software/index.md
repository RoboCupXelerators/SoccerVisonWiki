# Software 总览

> 本页以 **2027-01-01 本地 `Software` main（`58e9900`）** 为公开摘要基线，并补充 **2026-12-22 philia 的 `feat/navigation-follow-expression` 分支（`c9f749a`；本地等价 cherry-pick `1aaa8d9`）**。当前主线已经推进到**函数级策略追踪、常驻托管服务与主板状态灯、速度曲线/直接物理轮速、连续 MLP 5.3、USART1 序号 + CRC16 串口协议、ArisuModel v2.2n**；曲线路径点是尚未合入的 philia 分支功能，下面会单独标明。涉及具体常量、协议或行为时，以仓库源码和实测记录为准。

`Software` 是 Xelerators 的**现场运行时 + 策略主仓库**：从串口/相机取数、定位、冻结世界状态、决策、技能执行到面板复盘都在这里闭环。

## 先看这几项新能力

| 能力 | 解决的问题 | 入口 |
|---|---|---|
| **策略追踪与函数时间线** | 左边看机器人/球怎么走，右边按函数调用区间定位；点轨迹跳到对应函数，选函数跳回对应走线 | [策略追踪与函数时间线](strategy-trace.md) |
| **托管运行时** | 串口、四路视觉和面板作为三项用户服务常驻；`xel-run` 预检并登记策略，新策略抢占旧控制权 | [托管运行时](managed-runtime.md) |
| **速度曲线与速度参数** | 区分请求、导航约束、下发轮速、实测速度；面板可预览/应用速度参数并给 token 授权 | [速度曲线与速度参数](speed-profile.md) |
| **连续 MLP 5.3** | 108 维当前观测 + 五个 114 维历史槽，匿名底盘池化，输出连续机体系运动与盘球/射门请求 | [MLP 连续策略](modules/mlp.md) |
| **直接物理轮速（无开环倍率）** | 轮速由 `vx/vy/wz` 按轮半径与底盘半径直接换算；Eleos 开环路径另有策略参数档 | [速度曲线与速度参数](speed-profile.md) |
| **主板状态灯与 PAGE 开关** | 绿 `O`/红 `C`/蓝 `L`/红蓝交替由串口所有者自动驱动，PAGE 键切换；`peripheral.showLED` 仍可覆盖 | [托管运行时](managed-runtime.md)、[上下位机通信](modules/communication.md) |
| **参数曲线路径点（philia 分支，未合并）** | `FollowExpression` 把受限参数表达式采样成场地位姿，安全规划后沿折线连续前视跟踪；中间采样点不停车 | [参数曲线路径点](follow-expression.md) |

!!! tip "第一次来，只想排一次故障"
    先读[调试与排障](debugging.md)；要查“这一拍为什么没走/为什么这样走”，直接看[策略追踪](strategy-trace.md)，并确认 `Trace.Native=true` 是否真的生效、`metadata.json` 的 `trace_mode.effective` 是什么。

## 仓库职责边界

| 范围 | Software 负责 | 不在本仓库 |
|---|---|---|
| 现场运行时 | `src/LunaPre/` 组合根与生命周期、传感器/世界模型、IL 与 SIM 后端 | Unity 物理/裁判模拟器、训练框架 |
| 技能与策略 | `src/Lsh-Macau.py`、`src/MLPStrategy.py`、`src/skills/`、`src/mlp/` | VNext 训练数据、奖励定义与模型训练 |
| 视觉 | 四路相机、Hailo/TensorRT 等后端、场地线定位、共享视觉服务、模型导出/校准工具 | 标注数据集生产、硬件电路/Firmware |
| 通信 | `IceLoongBits` 串口协议、LINK 帧、托管 UART 服务、队友观测 | 下位机固件（`Electronic-Design`） |
| 调试与面板 | 控制面板、`strategy_trace.py`、`trace_panel.py`、运行档案与离线 dump | 通用前端框架、本站 Wiki 生成器 |

相邻仓库与本 Wiki 的“事实来源”分工仍是：字节协议先看 `Electronic-Design`，模拟器先看 `SoccerSimulatorForXels`，训练侧看 VNext；Wiki 只做面向人的摘要并保留复现入口。

## 当前代码与运行环境

| 维度 | 当前事实（本地 main `58e9900`，2027-01-01） |
|---|---|
| 后端 | `RoboInfo.Bit` 取 `SIM` / `IL`；`ROBOCUPX_BITS` 可在运行时覆盖。ROS2/LD07/LD06 兼容运行时在 `legacy`，main 不安装或探测 ROS2 |
| 视觉硬件 | 支持 Pi 5（8 GB）+ Hailo-8 的 Hailo 路径，以及 Jetson Orin Nano Super 等的 TensorRT/Tuna 路径；`RoboInfo.Rec` 包括 `AI`、`TI`、`XV`、`SY`、`BB` |
| 视觉模型 | Jetson `TunaIntelligence` 默认 `ArisuModel_v2.2n.engine`（480×640、batch 4、FP16、内置 NMS；旧 1.2s/2.0n/2.1n 配置会迁移）；球门颜色用推理同一张原图确认，证据不足时发布空结果 |
| 串口 | IL 以 `Ports.IceLoongPort` 为准（如 `/dev/ttyUSB0`、`/dev/ttyTHS1`）；**USART1 序号 + TLV + CRC16 协议**（`Electronic-Design 61ac378`），上位机与固件必须同批切换 |
| 速度 | `Chassis.MaxWheelRPM` 默认 1000、`TractionWheelSlewRate` 6000、`TurnTranslationMinScale` 0.85；开环与速度环都发物理轮端 RPM，`Chassis.YawRateScale` 已移除（首次读取旧配置会备份为 `cfg.cache.json` 并清理） |
| 直接模式 | 仍保留：`python src/Lsh-Macau.py`、`python src/MLPStrategy.py`、`python src/control_panel.py`（SIM 和开发机） |
| 托管模式 | `xel-uart` + `xel-vision` + `xel-panel` 常驻，`xel-run <策略.py>` 启动/切换策略；控制权为显式接管 + 待恢复栈（不按时间过期，轮速/盘球轴仍 150 ms），单元样例默认 `--enable-motion`，面板在 `0.0.0.0:8080` |
| 曲线路径分支（非 main） | philia 的 `Software-follow-expression` 工作树在 `feat/navigation-follow-expression@c9f749a`；本地 API 快照在 `test/navigation-follow-expression@1aaa8d9`（同内容 cherry-pick，仅叠加 `navigation.py`、`skills/__init__.py`、新单测）。未合入 main，未接入 `Lsh-Macau.py` |
| 旧分支说明 | `fix/turn-with-ball-pi5`、`refactor/pi5-jetson-architecture` 的“当前分支”台词和 1066/1082 测试数字属于历史快照，不再当作 main 当前验收结论；新记录看 `Software/docs/reviews/` |

!!! warning "上位机与固件必须同批切换"
    当前 IL 协议是 `Electronic-Design 61ac378` 的 USART1 序号 + TLV + CRC16 帧，不再是旧的逐字节命令流；旧固件与新上位机互不相通（`HAND_SHAKE` 要单独发、应答必须按请求顺序回显同一 `seq`）。升级/回滚前备份 `src/ReasonData/data/`，并把上下位机一起切换。命令号与长度以[上下位机通信](modules/communication.md)和 `Electronic-Design` 的 `commands_zh-CN.md` 为准。

## 架构一眼看懂

`0.Base → 1.Perception → 2.WorldModel → 3.Decision → 4.Skills → 5.Actuation`，另有 **Composition 组合根**和跨层的运行/调试基础设施。`LunaPre/{__init__,runtime}.py` 在 import 时装配具体对象；`GetWorldState()` 返回只读快照。

| 层 | 主要目录/文件 | 职责 |
|---|---|---|
| 0.Base | `ReasonData/config.py`、`utils/coordinates.py`、`LunaPre/{field,state,ball}.py`、`strategy_trace.py` | 配置/日志/坐标、哨兵、几何、运行档案 |
| 1.Perception | `LunaPre/{sensor,vision_link,referee}.py`、`vision_utils/` | 相机与 Bits 观测、视觉定位、裁判状态 |
| 2.WorldModel | `LunaPre/{world_state,positions,peer_view}.py`、`skills/{navigation,shooting}.py` | 冻结世界快照；导航/射门等技能提供安全计算 |
| 3.Decision | `Lsh-Macau.py`、`MLPStrategy.py`、`mlp/` | 读 `WorldState` 选择技能或连续策略输出 |
| 4.Skills | `skills/`、`LunaPre/strategy_tools.py` | 锁球、绕球转、导航、射门、拦截、脱困等，可离线测试 |
| 5.Actuation | `LunaPre/{communication,peripherals,motion/}.py`、`utils/IceLoongBits.py` | 速度护栏、混控/限幅、盘球/踢球、串口与 LINK |
| Composition / Services | `LunaPre/{__init__,runtime}.py`、`utils/{uart_service,uart_client,managed_runtime}.py`、`tools/xel-run`、`control_panel.py` | 依赖注入、SIM/IL 选择、托管进程与面板 |

更细的依赖门禁、装配顺序与历史审计见[架构总览](architecture.md)和[目录地图](directory-map.md)。

## 一次决策的链路

1. `Sensor`/`VisionLink`/Bits/裁判更新本拍观测；`GetWorldState()` 冻结为只读快照。
2. 决策（`Lsh-Macau` 规则策略或 `MLPStrategy` + `PolicyController`）决定想要什么。MLP 5.3 每 20 ms 控制拍配对 `observe/act`，按 40 ms 绝对截止时间做一次决策，不补跑漏拍。
3. `ContinuousExecutor` 或技能层通过受保护接口输出：机体系速度经导航护栏 → 轮速分配/斜率/最大值 → 外设请求经许可与看门狗。
4. `strategy_trace` 记录 tick、原始观测、决策原因、输出报告；`Native=true` 时 VizTracer 记录函数调用和参数。面板可把轨迹与函数时间线双向定位。

## 实测与验收边界（不要把旧数字当承诺）

| 项目 | 记录与结论 |
|---|---|
| 追踪开销（Skemma/Jetson Orin Nano Super，2026-12-17） | 固定合成球轨迹、20 ms 周期、每模式预热 100 拍计 1000 拍。仅事件 P95 3.737 ms，对比关闭 3.313 ms（+0.424 ms）；**Native 无参数 P95 6.726 ms**；**Native 含参数 P50 26.080 ms、超期 100%**，只能暂停控制后诊断。详见[策略追踪](strategy-trace.md)与 `docs/reviews/issue96-skemma-trace.json` |
| 速度诊断（同机 2026-12-17） | 无反馈/有反馈诊断及预览三轮 p99 均 <0.5 ms 预算；只测 Python 函数调用，不含网络/浏览器/物理延迟。见[速度参数](speed-profile.md) |
| 托管模式 | 有串口只读、归零应答与四相机并跑的历史实测；**尚缺**完整台架下失联/强杀/裁判锁定/拔线的物理停车验收，不能把“上层撤权”当成硬件保证。见[托管运行时](managed-runtime.md) |
| MLP 5.3 | 单测覆盖合同、特征/记忆、执行器、队友链路和预检；仓库无训练权重，随机权重测试不证明比赛能力；需真实样本回放、完整控制链和目标机共载验证 |
| 视觉/模型导出 | 本地有 Tuna/TensorRT 导出、量化和实拍校准记录（issue #95）；数字只对相应输入尺寸、模型、设备和校准集成立，换模型或平台要重测 |
| FollowExpression（philia 分支） | 本地分支运行 25 项无硬件单测通过（2026-12-23）；测试用桩底盘/桩时钟，未看到实机验收或性能/跟踪误差记录；不能把单测当成已上车 |

旧页面里的 `1066 passed`、`1082 passed` 来自 12 月中旬之前的 Pi 5 分支提交说明，不是当前 main 或本 Wiki 重建时的验收数字；本 Wiki 不复制未重跑的测试总数。查询测试入口、环境依赖和已知失败边界见[测试与验收](testing.md)。

## 能力地图

| 能力 | 一句话 | 入口 |
|---|---|---|
| 策略追踪 | VizTracer 函数时间线 + 轨迹双向定位、显式 cause、事件-only 导航复盘、coredumpy | [策略追踪](strategy-trace.md) |
| 托管运行 | UART/视觉/面板常驻服务，`xel-run` 切换策略，显式接管 + 待恢复栈，轮速/盘球 150 ms 轴超时，MLP 预检 | [托管运行时](managed-runtime.md) |
| 速度参数 | 默认值单一来源、copy-on-write 参数快照、预览/应用、只读诊断 | [速度曲线与速度参数](speed-profile.md) |
| 参数曲线路径点（分支） | 受限表达式采样、终点 yaw、安全折线绕禁区、18 cm 前视/制动、2 s 无进展中止；仅 philia feature | [参数曲线路径点](follow-expression.md) |
| 策略 | `Lsh-Macau.py` 主策略：持球/追球/防守、二点球与顶牛、队友协作 | [策略与运行时](modules/strategy.md) |
| MLP | 连续中层策略 5.3.0：匿名底盘集合编码、时间槽、队友 16 字节扩展、连续动作 | [MLP 连续策略](modules/mlp.md) |
| 控制 | 机体系/场地系速度、轮速分配、护栏、速度环与运动安全链 | [运动控制](modules/control.md) |
| 技能 | 锁球、绕球转、导航、射门、拦截、防守、脱困、纯视觉边界 | [技能层](modules/skills.md) |
| 感知 | 四路相机、Hailo/Tuna 后端、纯视觉定位、共享视觉和标定 | [视觉与定位](modules/perception.md) |
| 通信 | IceLoongBits 协议、LINK、队友扩展、串口节拍/安全 | [上下位机通信](modules/communication.md) |
| 面板 | Web 控制台、速度曲线、视觉、标定、手控、策略追踪 | [控制面板](modules/panels.md) |

## 阅读入口

| 你是谁 | 推荐路线 |
|---|---|
| 新人 | [快速开始](quickstart.md) → [架构总览](architecture.md) → [目录地图](directory-map.md) → `examples/` 示例 |
| 策略/技能开发 | [策略与运行时](modules/strategy.md) → [技能层](modules/skills.md) → [MLP 连续策略](modules/mlp.md) → [测试与验收](testing.md) |
| 排障/赛后复盘 | [调试与排障](debugging.md) → [策略追踪与函数时间线](strategy-trace.md) → [控制面板](modules/panels.md) → [速度曲线与速度参数](speed-profile.md) |
| 写曲线/弧线路径 | [技能层](modules/skills.md) → [参数曲线路径点 FollowExpression](follow-expression.md) → [测试与验收](testing.md)；先确认目标机分支不是 main |
| 比赛维护 | [运维与发布](operations.md) → [托管运行时](managed-runtime.md) → [上下位机通信](modules/communication.md) → [版本记录](changelog.md) |

## 站点导航

| 页面 | 一句话 |
|---|---|
| [快速开始](quickstart.md) | 环境、首次启动、托管/直接入口、最小策略、常见错误 |
| [架构总览](architecture.md) | 分层契约、依赖门禁、运行时装配 |
| [目录地图](directory-map.md) | 目录、入口文件、新代码放哪、托管新增文件 |
| [策略追踪与函数时间线](strategy-trace.md) | 按函数走线：原生 VizTracer 时间线、轨迹双向定位、dump、开销、限制 |
| [托管运行时](managed-runtime.md) | 三服务、`xel-run`、控制权/授权/失效、安装回滚与验收边界 |
| [速度曲线与速度参数](speed-profile.md) | 参数单一来源、预览/应用、速度诊断与实测 |
| [参数曲线路径点（分支）](follow-expression.md) | `FollowExpression` 表达式语法、连续跟踪、安全中止、测试与合并状态 |
| 核心模块 | [视觉与定位](modules/perception.md) · [运动控制](modules/control.md) · [技能层](modules/skills.md) · [策略与运行时](modules/strategy.md) · [MLP 连续策略](modules/mlp.md) · [上下位机通信](modules/communication.md) · [控制面板](modules/panels.md) |
| [调试与排障](debugging.md) | 从症状到原因，先固定证据再改代码 |
| [测试与验收](testing.md) | 分层测试、门禁、仿真与真机验收、缺依赖时跳过什么 |
| [运维与发布](operations.md) | 配置、systemd、日志、发布、回滚、赛前检查 |
| [版本记录](changelog.md) | 历史版本与 main 最新开发线摘要 |

## 事实来源

| 主题 | 参考源（本地 Software 仓库） |
|---|---|
| 当前功能/部署总入口 | `README.md`（开头“研究与现场调试”）、`docs/MANAGED_RUNTIME.md`、`docs/SPEED_PROFILE.md`、`docs/STRATEGY_TRACE.md` |
| 追踪实现/接口 | `src/strategy_trace.py`、`src/trace_panel.py`、`src/panel_static/js/components/trace-bridge.js`、`src/tests/test_strategy_trace*.py` |
| MLP 5.3 | `src/mlp/README.md`、`src/mlp/contracts.py`、`inference.py`、`controller.py`、`skill_executor.py`、`src/MLPStrategy.py` |
| FollowExpression（分支） | `src/skills/navigation.py` 的 `compile_path_expression` / `FollowExpression`、`src/tests/test_navigation_follow_expression.py`；philia 分支 `c9f749a`，本地 `1aaa8d9` |
| 分层/目录 | `STRUCTURE.md`、`src/tests/test_architecture_layers.py` |
| 配置默认值/速度 | `src/ReasonData/config.py`、`src/ReasonData/speed_profile.py` |
| 实测记录 | `docs/reviews/issue96-skemma-trace.json`、`issue20-skemma.json`、`issue90-*`、`issue95-vision.md` |

!!! note "旧文档冲突怎么办"
    `Software/README.md` 仍保留旧 Pi 5 分支章节、旧合同 5.0.0 和未更新测试总数；`src/mlp/README.md`、`contracts.py` 与当前 `docs/` 更接近代码。遇到冲突：先看源码合同与配置默认值，再看该主题的最新评审记录，最后才引用旧发布说明。

继续阅读：[快速开始](quickstart.md) · [策略追踪与函数时间线](strategy-trace.md) · [参数曲线路径点（philia 分支）](follow-expression.md) · [架构总览](architecture.md)
