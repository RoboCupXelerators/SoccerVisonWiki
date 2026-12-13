# Software 总览

> `Software` 是 Xelerators 的**现场运行时 + 策略主仓库**：一台机器人在比赛现场从串口/相机取数、定位、控制、技能调用、策略决策到面板复盘的整条链路都在这里。
> 本页只回答“这个仓库管什么、当前分支改了什么、实测到什么程度、该从哪读起”；模块级细节见各模块页。

## 仓库职责边界

一句话：**Software 决定“机器人在场上怎么踢”**，从 Bits/相机输入到轮速与踢球输出，中间每一层都在本仓库内闭环。

| 范围 | 本仓库负责 | 不负责（在别的仓库） |
| --- | --- | --- |
| 现场运行时 | `src/LunaPre/` 组合根、SIM/IL 后端选择、运行时生命周期与安全停机 | Unity 场景、物理与裁判模拟 |
| 策略与技能 | `src/Lsh-Macau.py`、`src/MLPStrategy.py`、`src/skills/` | 训练框架与策略训练数据生产 |
| 视觉接入与定位 | `src/vision_utils/` 四路相机、检测/融合、场地线定位、共享视觉服务 | 视觉模型的训练与数据集标注流水线 |
| 通信 | `src/LunaPre/communication.py`（LINK 编解码/队友链路）、`src/utils/IceLoongBits.py`（IL 串口） | 下位机固件与 LINK 帧的字节实现 |
| 面板与复盘 | `src/control_panel.py`、`src/trace_panel.py`、`web/control_panel/`、`src/strategy_trace.py` | 站点前端框架本身 |

与相邻仓库的关系按“事实来源”划分，不要跨仓库猜协议：

| 相邻仓库 | 关系 |
| --- | --- |
| `Electronic-Design` | 下位机固件与 LINK/主板协议的**事实来源**；字节布局、帧长、CRC 以固件源码为准 |
| `SoccerSimulatorForXels` | Unity 模拟器场景与 `XelUdpBridge` 端口；SIM 模式下 Software 是它的客户端 |
| `Xelerator-Simulator-VNext` | 训练与仿真验证侧；MLP 策略的 `.npz` 权重由 VNext 训练后导出 |
| 机械/结构仓库 | 云台、运球器、轮组等结构件；Software 侧只保留 `config/chassis_geometry.json` 等几何描述与运动学推导文档 |
| 本 Wiki（`SoccerVisonWiki`） | 公开知识沉淀；仓库内 `docs/` 保存审计、发布与评审原始记录 |

本仓库的“非目标”同样重要，不要在这里重复造轮子：

- 不维护 Unity 场景与物理参数（在 `SoccerSimulatorForXels` / `Xelerator-Simulator-VNext`）；
- 不实现下位机协议字节（在 `Electronic-Design` 固件）；协议改动先改固件，再改上位机；
- 不做模型训练与数据标注（训练侧仓库），只负责加载推理与上机执行；
- 不收录机械图纸与加工参数（机械仓库），只保留软件侧几何常量与运动学推导。

!!! tip "第一次读这套文档"
    按 `快速开始 → 架构总览 → 目录地图` 的顺序读：[快速开始](quickstart.md) 跑通一次，[架构总览](architecture.md) 建立五层心智模型，[目录地图](directory-map.md) 再定位代码。不要一上来逐行读 `Lsh-Macau.py`（约 1800 行）。

## 硬件与分支边界

当前主推实车是 **Raspberry Pi 5（8 GB）+ Hailo-8**，全闭环纯视觉竞赛场景；Jetson 路径保留但只作为兼容边界维护。

| 维度 | 边界 |
| --- | --- |
| 主推实车硬件 | Raspberry Pi 5（8 GB）+ Hailo-8（`RoboInfo.Rec="AI"`，Hailo 后端） |
| 兼容平台 | Jetson Nano / Orin 系列（TensorRT / Tuna 后端，`Rec="TI"`）；`scripts/setup_env_auto.sh` 自动分流两条安装路径 |
| 后端开关 | `RoboInfo.Bit` 只接受 `SIM` / `IL`；`ROBOCUPX_BITS` 可在运行时覆盖。DM2325、ArisuBits、ROS2/LD07 不在当前主线 |
| 视觉后端 | `RoboInfo.Rec`：`AI`（Hailo）、`TI`（TensorRT）、`XV`（Unity）、`SY`/`BB`（SIM/色块兜底） |
| 串口 | IL 走 Bits；Jetson 常见 `/dev/ttyTHS1`，Pi 5 + CH340 常见 `/dev/ttyUSB0`，以现场 udev 与 `Ports.IceLoongPort` 为准 |
| 场地几何 | `Field.Long`/`Field.Short` 默认 243/182 cm（含墙），白线比赛区约 219×158 cm（`AGENT.md`）；门线与禁区几何在 `src/skills/goal_geometry.py`、`src/LunaPre/field.py` |

| 分支 | 定位 | 关键事实 |
| --- | --- | --- |
| `main` | IceLoong（`IL`）+ Unity（`SIM`）主线 | 统一 Bits 位姿；不再安装/探测 ROS2，无原生串口雷达驱动 |
| `legacy` | 兼容运行时 | 保留 ROS2 `/scan`、LD07/LD06、DM2325 及相关测试与现场工具 |
| `refactor/pi5-jetson-architecture` | 五层架构预发布线 | `v9.0.0-rc.1`（2026-12-03）从这个分支发布 |
| `fix/turn-with-ball-pi5` | **当前分支** | 在五层严格 DAG（+ 5.Actuation/组合根）上完成 Pi5+Hailo、纯视觉定位与协议稳健性、MLP 高层技能等现场改造 |

!!! warning "上位机与固件必须同批切换"
    当前分支适配的是 `Electronic-Design` 的较新协议（关机清零执行器、`IsESKFReady()`、`GetFreshYaw()`、电池无效哨兵、单槽相机热重开等）。升级或回滚时必须**同时**切换上位机与下位机固件，不能只动一边；命令映射的具体数值以固件与 `CHANGELOG.md` 为准，不在本页硬编码。

## 当前分支的五大改造

当前分支 `fix/turn-with-ball-pi5` 的改动可以压缩成五块（完整描述见 `Software/README.md` 开头）：

| # | 改造 | 做了什么 | 主要落点 |
| --- | --- | --- | --- |
| 1 | 五层严格 DAG 融合 | 即 **0.Base → 1.Perception → 2.WorldModel → 3.Decision → 4.Skills** 五层严格 DAG，另加 **5.Actuation** 执行适配层与 **Composition** 组合根（`LunaPre/__init__.py`、`runtime.py`）；消除 `Sensor → runtime` 反向依赖；删除 `BasicFuc.py` 等废弃门面；`LEGACY_EDGES == set()` 零历史例外 | `src/LunaPre/`、`src/skills/`、`src/tests/test_architecture_layers.py` |
| 2 | 纯视觉定位与协议稳健性 | 纯视觉模式禁止读雷达 `(x, y)`，只以新鲜 IMU 航向 + 球门锚点消歧 180°；丢球防抖、15 cm 滞回分工、前向 ±48° 扫描、`ShootBall(min_interval_s=0.2)` 防连发 | `vision_utils/field_localizer.py`、`LunaPre/sensor.py`、`src/Lsh-Macau.py` |
| 3 | Pi 5 + Hailo 专属优化 | 核隔离：`control` 进程绑 Core {0,1}，定位子进程绑 Core {2,3}；BLAS/OpenCV 单线程化；4 槽位共享内存；同帧节流；Hailo ROI 局部精炼 | `vision_utils/pi5_runtime.py`、`field_localize_worker.py`、`ArisuIntelligence.py` |
| 4 | 全套实测验证 | 本地单测、VNext 20 秒 2v2 全拟真、真车 `philia` 全量验收与长稳，数据见下节 | `Software/README.md` §4 |
| 5 | MLP 高层技能 + 双层记忆 | `src/mlp/` 与 `src/MLPStrategy.py` 位于 3.Decision；从 `WorldState` 取观测，输出高层技能经 `HighLevelSkillExecutor` 调度到技能层 | `src/mlp/`、`src/MLPStrategy.py` |

## 关键实测数据

!!! note "当前分支实测，会随代码变化"
    下表中的数字来自 `Software/README.md` 记录的当前分支实测，不是长期承诺。换代码、换机器、换标定后必须重测；引用到海报/答辩前请附上复现命令与提交号。

| 验证项 | 环境 / 条件 | 结果 |
| --- | --- | --- |
| 本地全量 pytest | macOS arm64，`ROBOCUPX_BITS=SIM PYTHONPATH=src pytest src/tests -k "not fresh_interpreter" -q` | **1066 passed, 10 skipped, 2 deselected** |
| 控制面板前端 | `node --test web/control_panel/tests/*.mjs` | **46 passed, 0 failed** |
| VNext 2v2 全拟真 | 20 s，`full` 保真、`real` 相机、成像开启 | `exit=0`、`reason="duration"`、`warnings=[0]*7`、两台 `software.log` 0 errors |
| 仿真视觉位姿 | 同上，robot1 / robot2 | 有效率均 **944/944（100%）**；XY 中位误差 **2.21 cm / 0.32 cm**，P95 **13.76 cm / 11.30 cm** |
| 真车全量 pytest | `philia`（Pi 5 8G + Hailo-8），全量无过滤 | **1082 passed, 5 skipped, 1 deselected（0 failed）** |
| 四路定位微基准 | Cortex-A76，30 帧离屏，4 路 640×480 SHM | `mean = 14.05 ms`（p50 14.01 / p95 14.42 / max 15.20）；`ROI_REFINE mean = 0.21 ms` |
| 串口安全基准 | `tools.comm_bench --seconds 15 --rate 75`，motion inhibit | 空载超时节拍 **14.99 Hz**、composite p50 **50.20 ms**、`LINK_GET` p50 **10.15 ms** |
| 服务长稳 | `lsh-macau.service` 实车连续运行 41+ 分钟 | 零重启零异常；温度 **67.5 °C**、内存 **663/7937 MiB**、`/dev/shm` **3.6 MB** |
| 进程亲和与耗时 | 同上，PID 采样 | `Lsh-Macau` → Core {0,1}，CPU 7.8%；`Vision` → Core {0,1}，CPU 94.7%，Hailo Infer **17.61 ms**，约 **100.3 inf/s**；`FieldLocalizeWorker` → Core {2,3}，CPU 47.1% |

这些数据能说明：**架构门禁、API 契约、仿真闭环和单机长稳在记录条件下通过**。它不能说明：四相机并发数小时 USB 稳定性、所有场地的定位精度、以及比赛负载下的表现 —— 这些仍要按现场流程验收。

复现顺序（完整说明见[测试与验收](testing.md)与[快速开始](quickstart.md)）：

```bash
cd Software && source venv/bin/activate
python -m pytest src/tests -q -ra                      # 全量
python -m pytest src/tests/test_architecture_layers.py -q
node --test web/control_panel/tests/*.mjs
PYTHONPATH=src venv/bin/python -m tools.comm_bench --seconds 15 --rate 75
```

## 一次控制周期里发生什么

以 `Lsh-Macau.py` 的 20 ms 控制循环为例（`TICK_S = 0.02`），一个 tick 大致分六步：

| 步骤 | 谁做 | 产物 |
| --- | --- | --- |
| 1 取数 | 1.Perception（`Sensor`/`VisionLink`/`referee`）与 Bits | 位姿、球、球门、底盘、裁判、队友原始观测 |
| 2 冻结世界 | 2.WorldModel（`UnitedPosition.GetWorldState()`） | 一份只读 `WorldState`；本拍后续判断都基于它 |
| 3 决策 | 3.Decision（`Lsh-Macau.py` 或 MLP 策略） | 选择分支：追球/持球/防守/脱困/传球/射门 |
| 4 技能 | 4.Skills（`lockball`/`turn_to_with_ball`/`navigation`/`shooting` 等） | 速度意图、射门窗口、盘球功率 |
| 5 执行 | 5.Actuation（`chassis`/`peripheral`/`Communication`） | 轮速、盘球、踢球、LINK 广播 |
| 6 记录 | `strategy_trace` | 本拍事件与耗时写进 `log/runs/<RUN_ID>/` |

关键点：**同一拍只读一份快照**。策略里不要在一次决策中反复调用 `FieldRobotPose()`/`RobotBallPos()` 再自己拼世界状态——用 `GetWorldState()` 拿冻结快照，既省重复查询，也避免“半拍新半拍旧”的观测。

## 残余风险与未验收项

以下条目来自 v9.0.0-rc.1 的“已知问题”与当前分支的边界；落实前不要写进对外宣传。

| 风险 / 未完成项 | 现状 | 建议 |
| --- | --- | --- |
| 纯视觉定位频率口径 | README 标题写“15 Hz 纯视觉定位”，但 `Vision.FieldLocalizeHz` 默认 5.0，`configs/*.json` 也是 5.0 | 以现场实测日志为准；统一口径前不要引用 15 Hz 这个数字（待站方核实） |
| MLP 权重缺失 | `src/MLPStrategy.py` 在模型缺失/合同不符时直接报错退出，没有规则兜底；README §5 的“自动回退 RuleFallbackPolicy”与代码不一致 | 上机前单独准备 `.npz`；把 `Lsh-Macau.py` 作为备用策略独立运行 |
| MLP 合同版本 | README §5 写合同 3.1.0 / 8 个高层技能 / 6 维连续参数；`src/mlp/contracts.py` 已是 4.1.0（4 模式 / 4 连续参数 / 64 维 = 50 + 14） | 以代码与 `src/mlp/README.md` 为准，发布说明需同步 |
| 四相机长稳 / 比赛负载 | 现有数据来自单机 41+ 分钟与 20 秒仿真；数小时 USB、四相机并发、完整比赛未验收 | 赛前按运维 checklist 做长稳与温度记录 |
| 场地 / 光线泛化 | 定位精度依赖标定与场地线；不同场地/灯光未做系统评估 | 换场地重新标定并跑 `Tools/field_acceptance/vision_pose_check.py` |
| 配置自定义键 | 模板外键会被精简落盘清掉 | 先改 `DEFAULT_CONFIG`，升级前备份 `src/ReasonData/data/` |

## 能力地图

每个能力一句话，点链接进对应模块页：

| 能力 | 一句话 | 模块页 |
| --- | --- | --- |
| 视觉 | 四路 USB 相机经 Hailo/TensorRT/YOLO/Blob 后端出球、门、底盘观测，支持共享视觉快照与单路热重连 | [视觉与定位](modules/perception.md) |
| 定位 | Bits 位姿为主，可选场地线纯视觉定位（`PoseSource=bits/vision/vision-only`），与 IMU 航向、球门锚点、像素防出界护栏协同 | [视觉与定位](modules/perception.md) |
| 控制 | 四轮非正交底盘混控、轮速限幅/滤波、场地系/机体系速度原语与禁区速度护栏 | [运动控制](modules/control.md) |
| 技能 | 锁球、绕球转、导航到点/路径、射门窗口、拦截、防守、溜边等可注入、可离线测试的动作 | [技能层](modules/skills.md) |
| 策略 | `Lsh-Macau.py` 双机强协作主策略：持球/丢球分支、角色互补、二点球与传球；`LunaPre` 组合根负责装配 | [策略与运行时](modules/strategy.md) |
| MLP | 纯 NumPy 中层策略：`WorldState` 观测 → 双层记忆 → 网络输出高层模式与连续参数 → 技能执行器 | [MLP 高层策略](modules/mlp.md) |
| 通信 | LINK 编解码与心跳、裁判盒语义、队友扩展帧、下位机串口节拍与运动抑制 | [上下位机通信](modules/communication.md) |
| 面板 | Web 控制面板：概览/视觉/手动控制/标定/策略追踪/设置，以及离线复盘入口 | [控制面板](modules/panels.md) |

## 阅读入口

| 你是谁 | 推荐路线 | 目标 |
| --- | --- | --- |
| 新人 | [快速开始](quickstart.md) → [架构总览](architecture.md) → [目录地图](directory-map.md) → 跑 `examples/` 7 个示例 | 能独立启动策略、看懂一次控制周期、知道改哪个目录 |
| 策略/技能开发 | [架构总览](architecture.md) → [策略与运行时](modules/strategy.md) → [技能层](modules/skills.md) → [MLP 高层策略](modules/mlp.md) → [测试与验收](testing.md) | 能在不碰硬件的前提下写技能并跑门禁 |
| 比赛维护 | [运维与发布](operations.md) → [上下位机通信](modules/communication.md) → [控制面板](modules/panels.md) → [调试与排障](debugging.md) → [版本记录](changelog.md) | 能部署服务、看日志、定位现场故障、安全回滚 |

## 站点内导航

| 页面 | 一句话 |
| --- | --- |
| [快速开始](quickstart.md) | 环境、首次启动、最小策略、常见错误 |
| [架构总览](architecture.md) | 分层契约、门禁、运行时组装、历史审计 |
| [目录地图](directory-map.md) | 顶层/`src` 目录、入口文件、新代码放哪 |
| [视觉与定位](modules/perception.md) | 相机、检测、场地线定位、标定与数据录制 |
| [运动控制](modules/control.md) | 底盘混控、速度原语、运动闸门与安全护栏 |
| [技能层](modules/skills.md) | 锁球、绕球转、导航、射门、拦截、防守 |
| [策略与运行时](modules/strategy.md) | `LunaPre` 组合根、`WorldState`、`Lsh-Macau` |
| [MLP 高层策略](modules/mlp.md) | 观测/动作契约、双层记忆、NumPy 推理 |
| [上下位机通信](modules/communication.md) | LINK 帧、裁判、队友链路、串口节拍 |
| [控制面板](modules/panels.md) | 面板页面、手动控制、标定、策略追踪 |
| [调试与排障](debugging.md) | 从症状到原因的排查路径 |
| [测试与验收](testing.md) | 测试分层、门禁、仿真与真机验收 |
| [运维与发布](operations.md) | 配置、systemd、日志、发布、checklist |
| [版本记录](changelog.md) | 版本节点与变更摘要 |

!!! warning "旧文档与当前分支的差异"
    - `Software/README.md` 与 `v9.0.0-rc.1` 发布说明仍提到 `test_base_layer_boundaries.py`，该文件已在 2026-12-04 的测试清理中删除（规则并入 `test_architecture_layers.py`）。
    - `Software/STRUCTURE.md` 是某一时刻的快照，个别条目（如旧策略入口）可能已不在当前分支；以当前分支的 `src/` 实际目录和分层门禁为准。
    - 团队知识库中部分“软件总览”文章写于 `main` 早期（惰性代理、`offence.py`/`defence.py` 入口），与当前分支的急切初始化 + 五层 DAG 不同；两者冲突时以 Software 页和代码为准。

## 事实来源

本页内容取自以下源文件，改动时请以源文件为准：

| 主题 | 参考源 |
| --- | --- |
| 仓库定位、本分支五大改造、实测数据 | `Software/README.md` |
| 目录与运行时分层契约 | `Software/STRUCTURE.md` |
| 五层门禁、历史审计、已解决问题 | `Software/docs/ARCHITECTURE_AUDIT.md`、`Software/src/tests/test_architecture_layers.py` |
| 新架构发布说明与迁移 | `Software/docs/releases/v9.0.0-rc.1.md`、`-usage.md` |
| 接口与坐标语义 | `Software/docs/interface_semantics.md`、`Software/GETTING_STARTED.md` |
| 配置默认值 | `Software/src/ReasonData/config.py` |

继续阅读：[快速开始](quickstart.md) · [架构总览](architecture.md) · [目录地图](directory-map.md)
