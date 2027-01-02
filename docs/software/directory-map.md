# 目录地图

> 本页回答三个问题：**每个目录放什么、哪个文件是真正会被启动/导入的入口、新代码应该放哪里**。
> 目录职责以当前分支实际目录为准；`Software/STRUCTURE.md` 是参考快照，个别历史条目可能已经过时。

## 顶层目录

| 目录 / 文件 | 职责 | 入口或代表文件 |
| --- | --- | --- |
| `src/` | 机器人运行代码、策略、视觉、配置、测试 | `src/Lsh-Macau.py`、`src/LunaPre/`、`src/skills/` |
| `scripts/` | 可重复运行的部署、驱动、标定、真机探针、模型导出脚本 | `setup_env_auto.sh`、`install_system_service.sh`、`probe_*.py` |
| `docs/` | 仓库内维护文档：接口语义、发布说明、审计、评审 | `interface_semantics.md`、`releases/`、`reviews/` |
| `examples/` | 五层架构新人教程与可运行示例（**不属于生产模块**） | `examples/README.md`、`07_offline_skills.py` |
| `config/` | 硬件几何/标定等静态描述（单数） | `chassis_geometry.json` |
| `deploy/` | 直接模式的每机 systemd 单元，以及托管模式的 `xel-uart/xel-vision/xel-panel` 用户单元 | `deploy/systemd/README.md`、`install.sh`、`<robot>/main.service`、`managed/xel-*.service` |
| `Tools/` | 标定验收、性能/射程评测、现场验收工具与历史标定数据 | `Tools/calibration_check/`、`Tools/field_acceptance/` |
| `web/` | 控制面板入口页、前端测试与资源目录 | 当前实际 JS/CSS 在 `src/panel_static/`；`web/control_panel/tests/` 仍有测试 |
| `Records/` | 本地运行/采样/对局记录，**不是代码入口** | `Records/`（被 `.gitignore` 忽略） |
| `log/` | 本地运行日志、运行档案 | `log/YYYYMM.log`、`log/runs/<RUN_ID>/` |
| `venv/` | 一键脚本创建的 Python 环境（被忽略） | `venv/bin/python` |
| 根目录文档 | README、结构、入门、变更 | `README.md`、`STRUCTURE.md`、`GETTING_STARTED.md`、`CHANGELOG.md`、`AGENT.md` |

根目录还有 `requirements.txt`（核心运行时依赖）、`pytest.ini`（`testpaths = src/tests`、`pythonpath = src`、`addopts = -v`）、`setup_env_auto_windows.bat`（Windows 辅助脚本）。

!!! warning "以下目录/文件不进版本库"
    `venv/`、`log/`、`Records/`、`src/ReasonData/data/`（含 `config.json`、标定、盘球标定、运行日志）、`src/logs/`、`src/ROS2_Nodes/`、`src/main.py`、`src/test.py` 都被 `.gitignore` 忽略。它们只属于某台机器，**不要为了“方便同步”强行提交**；原 `configs/` 快照目录已删除，现场配置只保留各机器 `data/config.json`，需要共享的代码放 `src/`。

## `src/` 子目录

| 子目录 / 文件 | 层级 | 职责 | 入口文件 |
| --- | --- | --- | --- |
| `LunaPre/` | Composition + 0/1/2/5 | 组合根、只读 WorldModel、感知适配、执行适配 | `__init__.py`（对外门面）、`runtime.py`（装配） |
| `skills/` | 4.Skills | 锁球、绕球转、导航、射门、拦截、防守、溜边等可注入技能 | `__init__.py`（`__all__` + live handle）、`assembly.py`、`context.py` |
| `vision_utils/` | 1.Perception | 相机采集、视觉后端、球门判色、场地线定位、共享视觉、模型导出/校准工具 | `Vision.py`、`shared_vision.py`、`PreProcess.py`、`field_localize_worker.py`、`goal_color.py`、`frame_capture.py`、`camera_model.py` |
| `mlp/` | 3.Decision | **连续策略 5.3.0** 契约、108 维观测编码与时间槽、确定性记忆、NumPy 推理、`ContinuousExecutor`、队友链路 | `inference.py`、`features.py`、`skill_executor.py`、`controller.py`、`contracts.py` |
| `ROS2_Nodes/` | 无（本地） | 本地 ROS2 SDK 构建/安装树，被忽略；主线不使用 ROS2 | 空目录，非入口 |
| `utils/` | 0.Base + 5.Actuation + Tools | Bits 适配、USART1 编解码、坐标/预测纯函数、航向连续性门、运动闸门、执行追踪、托管 UART 服务/客户端/控制/遥测、USB 掉线提示、共享视觉客户端、仿真端口/回放 | `IceLoongBits.py`、`iceloong_protocol.py`、`uart_service.py`、`uart_client.py`、`uart_control.py`、`uart_telemetry.py`、`uart_cycle_diag.py`、`usb_watch.py`、`managed_runtime.py`、`motion_gate.py`、`yaw_continuity.py`、`coordinates.py` |
| `tests/` | 非生产 | pytest 回归与分层门禁 | `conftest.py`（统一 `ROBOCUPX_BITS=SIM`）、`test_architecture_layers.py` |
| `tools/` | Tools | `xel-run` 策略入口、只读 MLP 预检、串口/速度/追踪基准、托管视觉 | `xel-run`、`run_strategy.py`、`comm_bench.py`、`velocity_bench.py`、`trace_bench.py`、`managed_vision.py` |
| `ReasonData/` | 0.Base | 配置 schema/读写、日志、LINK 共享常量、速度参数校验、盘球曲线、Eleos 参数档选择、运行数据目录 | `config.py`（唯一默认值真源）、`speed_profile.py`、`skill_profile.py`、`team_protocol.py` |
| `panel_static/` | 面板前端 | 控制面板实际装配的 JS/CSS，原生 ES modules；含概览页托管服务控件 | `js/pages/{overview,vision,control,calibration,trace,settings}.js`、`js/components/{trace-bridge,service-control,statusbar}.js` |
| `strategy_trace.py` | 0.Base | 运行档案：VizTracer 轨迹、观测、日志、coredumpy | `python -m strategy_trace run <script>` |
| `control_panel.py` | Tools | Web 控制面板后端 | `python src/control_panel.py` |
| `Lsh-Macau.py` | 3.Decision | 当前比赛主策略（双机强协作） | `python src/Lsh-Macau.py` |
| `MLPStrategy.py` | 3.Decision | MLP 连续策略上机入口（合同 5.3.0） | `python src/MLPStrategy.py`（需要 `mlp_policy.npz`；无权重不启动） |

`src/` 根目录还有其他文件，按用途区分：

| 文件 | 用途 |
| --- | --- |
| `diagnose.py` | 现场诊断 CLI：`--info`、`--pose`、`--act`、`--tools` |
| `trace_panel.py` | 控制面板“策略追踪”的后端 |
| `flick_shot.py`（原 `raoqiutest.py`）、`team_pass_test.py` | 专项测试策略；两者也在分层门禁的 `STRATEGIES` 名单里。外部脚本若写死旧路径 `src/raoqiutest.py` 需同步改 |
| `models/ArisuModel_v2.2n.{engine,pt}` | Jetson 默认推理模型（480×640、batch 4、FP16、内置 NMS）；`v2.0n`/`v2.1n` 引擎仍在目录里供回退 |
| `.gitignore` 新增 `src/CZY.*`、`src/Lsh-*` | 个人/机器本地策略文件不入库 |
| `obit.new.py` | 单文件部署副本，被显式排除在分层 DAG 之外（测试里叫 `DEPLOYMENT_COPIES`） |
| `STRATEGY_CODE_STYLE.md` | 策略代码风格约定，写策略前先读 |
| `main.py` | **仓库不跟踪**，由每台机器人本地提供；systemd 单元真正启动的就是它 |
| `test.py` | 本机调试脚本，被忽略，不是 pytest 入口 |

!!! note "STRUCTURE.md 与实际目录的差异"
    `Software/STRUCTURE.md` 仍列出 `obit.updated.py`、`Macau.offence.py`、`Macou.defence2.py` 等文件，但当前分支 `src/` 根目录已没有它们（比赛入口收敛到 `Lsh-Macau.py`）。判断“文件是否存在”永远以当前分支的 `ls src/` 为准；判断“某文件属于哪层”以 `test_architecture_layers.py` 的 `MODULE_LAYERS` 为准。

## 关键入口文件

| 入口 | 由谁启动 | 它 import 什么 | 说明 |
| --- | --- | --- | --- |
| `src/main.py` | `main.service`（systemd） | 由各机器本地文件决定，通常是某个策略入口 | 仓库不提供；`deploy/systemd/install.sh` 安装前会做“只编译不执行”的语法检查 |
| `src/Lsh-Macau.py` | 手动运行，或经 `main.py` | `LunaPre`、`skills`、`strategy_trace`、`ReasonData.team_protocol` | 当前主策略；`__main__` 里启动视觉、进入 20 ms 循环、`finally` 安全停机 |
| `src/MLPStrategy.py` | 手动运行 | `LunaPre`、`mlp`、`strategy_trace` | 加载 `.npz` 权重（`XEL_MLP_MODEL` 或默认 `ReasonData/data/mlp_policy.npz`）；模型缺失/合同不符会直接报错，不启动 |
| `src/control_panel.py` | 手动 / SSH | `vision_utils`、`trace_panel`；`--no-runtime` 时不初始化 `LunaPre` | 默认 `0.0.0.0:8080`；与策略抢串口/相机，不能同时跑 |
| `src/diagnose.py` | 手动 | 通过 `LunaPre` 初始化运行时 | `--act` 会动，真机必须架空 |
| `python -m strategy_trace` | 手动（在 `src` 下） | `strategy_trace` | `list/show/export/import/run`；不连机器人即可查看/导入 `.xeltrace.zip`，旧 `tools.review` 已移除 |
| `xel-run <策略.py>` | 托管服务已安装的机器人 | `run_strategy` → 托管 UART/视觉/面板 | 预检并登记策略；控制权由首拍显式申请接管（不撤旧授权、不发 SIGTERM）；不用于 SIM/未安装服务的直接模式 |
| `python -m tools.comm_bench` | 手动 | `IceLoongBits` | 运动抑制下的串口节拍/时延实测，串口必须空闲 |
| `pytest` | CI/本地 | `src/tests/` | 入口是 `pytest.ini` 的 `testpaths` + `pythonpath` |

运行时的导入链可以粗略记成：

```text
main.py / Lsh-Macau.py
  └─ import LunaPre            → LunaPre/__init__.py 急切绑定 runtime
       └─ LunaPre/runtime.py   → 选 SIM/IL、建 Bits/Car/Peripheral/Sensor 等
       └─ build_skill_assembly → skills/ 装配锁球/绕球/导航/射门
  └─ UnitedPosition.GetWorldState() → LunaPre/world_state.py 冻结快照
```

## 新代码放哪里

| 你要做的事 | 放哪里 | 同时要改什么 |
| --- | --- | --- |
| 新增一种视觉后端 | `src/vision_utils/` | 在 `vision_utils/__init__.py` 的后端注册表登记；补 `src/tests/test_vision_*.py` 风格的测试 |
| 新增一个可复用技能 | `src/skills/<name>.py` | 在 `src/skills/__init__.py` 的 `__all__` 导出公共类/函数；需要实时句柄时在 `LunaPre/__init__.py::build_skill_assembly` 装配；**不要 import LunaPre** |
| 新增一个策略入口 | `src/<strategy>.py` | 加入 `src/tests/test_architecture_layers.py` 的 `STRATEGIES`；补一个 `test_<strategy>.py`；systemd/`main.py` 指向它 |
| 新增配置默认值 | `src/ReasonData/config.py` 的 `DEFAULT_CONFIG` | 不要手改 `config.json`（它只存覆盖项）；跑 `test_reason_data_config.py` |
| 新增一次性运维/真机探针 | `scripts/` | 补 `scripts/README.md`；真机探针要写明会独占相机/串口 |
| 新增单元测试 | `src/tests/` | 用 `pytest.ini` 的 `pythonpath=src`，不要重复 `sys.path` 引导 |
| 新增标定/性能验收工具 | `Tools/` | 补对应 `README.md` 或说明 |
| 新增仓库内技术文档 | `docs/` | 发布说明放 `docs/releases/`；审计/评审放 `docs/reviews/` |
| 更新公开 Wiki | 本仓库（`SoccerVisonWiki/docs/software/`） | 与 Software 仓库的代码改动一起更新对应页面 |
| 改硬件几何/运动学 | 代码在 `src/skills/`、`src/utils/`；静态描述在 `config/chassis_geometry.json` | 同步 `docs/nonorthogonal_*.md` 推导与测试 |

## `docs/` 里有什么

`docs/` 是仓库内维护文档，和公开 Wiki 分工不同（见下节）。当前主要文件：

| 文件 / 目录 | 内容 |
| --- | --- |
| `interface_semantics.md` | 坐标、位姿、哨兵、预测接口的**语义契约**，策略/MLP 的真相来源 |
| `field_line_localization.md` | 场地线纯视觉定位原理与配置 |
| `STRATEGY_TRACE.md` | 按函数走线的运行档案、Native/事件开关、双向定位、离线 dump、事件-only 导航复盘、开销实测 |
| `MANAGED_RUNTIME.md` | 三服务托管、`xel-run`、控制权/授权/失效、安装与回滚、待验收边界 |
| `SPEED_PROFILE.md` | 速度曲线/参数的单一来源、预览与应用、四层诊断、`GetVelocityDiagnostics` |
| `ARCHITECTURE_AUDIT.md` | 五层契约审计、已解决问题、保留接口、验证边界 |
| `CAMERA_STABLE_PATHS.md` | USB 相机稳定路径与单路重连 |
| `SELF_MASK.md` | 自车车体静态遮罩 |
| `KAISER_PANELS.md` | 控制面板字段与页面说明 |
| `MULTI_ROBOT_SCRIMMAGE.md` | 多机 Unity 联调（1v1/2v2）流程 |
| `SIMULATOR_ACCEPTANCE.md` | 模拟器验收与运动响应采样 |
| `comm_link_benchmark.md` | 通信链路实测记录 |
| `nonorthogonal_chassis_geometry.md`、`nonorthogonal_kinematics_derivation.md` | 非正交底盘几何与运动学推导 |
| `releases/` | 版本发布说明、使用说明与发布规范 |
| `reviews/` | PR/issue 评审、复现与验证记录（含测试清理、死代码审计等） |

## 文件放置约定

| 约定 | 说明 |
| --- | --- |
| 生产模块只放 `src/` | `src/` 下除 `tests/`、`tools/`、本地脚本与被显式排除的部署副本外，Python 文件都受分层门禁约束；新增文件要先在 `MODULE_LAYERS`/`PACKAGE_LAYERS` 登记层归属 |
| 测试只放 `src/tests/` | 平台检查/真机工具脚本放 `src/tools/`，标定/性能工具放 `Tools/`，一次性运维放 `scripts/` |
| 不在仓库里放大文件 | 数据集、标定 `.npz`、视频、日志不入库；模型按 `src/vision_utils/models/` 的既有部署约定或现场路径管理 |
| 命名跟随现有习惯 | 策略入口用 `src/<策略名>.py`；技能用 `src/skills/<snake_case>.py`；测试用 `test_<模块>.py` |
| 文档跟着代码走 | 改 API/配置/协议时，同步改 `docs/` 下对应文档与本 Wiki 页面；不要只留 comment |

## 与团队知识库的分工

| 内容 | 放 `Software/docs/` | 放本 Wiki（`SoccerVisonWiki`） |
| --- | --- | --- |
| 发布说明、使用说明、版本索引 | ✅ 唯一来源 | 摘要 + 链接入口（`changelog.md`） |
| 架构审计、评审、复现报告 | ✅ 原始记录 | 提炼成公开的架构/排障页面 |
| 接口语义、协议细节 | ✅ 精确契约 | 面向新人的简化说明 |
| 赛季日志、团队规范、机械/视觉进阶 | ❌ | ✅ |
| 标定数据集、运行日志、本机配置 | ❌（本地 `src/ReasonData/data/`） | ❌ |

!!! note "Wiki 不替代代码注释"
    Wiki 适合写“为什么”和“怎么用”；函数签名、默认值、枚举值这类会随代码变化的内容，以代码和 `docs/interface_semantics.md` 为准，Wiki 只做索引与示例。

## 常见误区

| 误区 | 事实 |
| --- | --- |
| “`src/ReasonData/data/` 也是代码，随手提交方便同步” | 它是本机运行数据（配置、标定、盘球标定、日志），被 `.gitignore` 忽略；`configs/` 快照目录已删除，不要跨机器 scp 覆盖专属项 |
| “`scripts/` 是运行时模块目录” | 它是**一次性/可重复的运维脚本**，不被生产代码 import；生产代码不要依赖 `scripts/` 下的任何东西 |
| “`docs/` 和 Wiki 是同一份内容” | `docs/` 是仓库内审计/发布/评审的原始记录；Wiki 是面向公开读者的简化与索引。改代码后两边都要更新，但不要双写大段原文 |
| “`examples/` 是生产代码，可以作为依赖” | 示例是教学材料，不参与分层 AST 门禁，也不保证 API 稳定性；生产代码只 import `src/` |
| “`STRUCTURE.md` 是权威目录列表” | 它是快照，可能与当前分支不一致；以实际目录 + `test_architecture_layers.py` 的层表为准 |
| “`src/ROS2_Nodes/` 里是 ROS2 主线代码” | 它被 `.gitignore` 忽略、当前为空；ROS2/LD07/DM2325 在 `legacy` 分支 |
| “`configs/` 和 `config/` 是一回事” | 不是（且 `configs/` 已删除）：`config/` 是硬件几何等静态描述（如 `chassis_geometry.json`）；现场配置只保留各机器 `src/ReasonData/data/config.json` |
| “`venv/` 提交上去就能固定依赖版本” | `venv/` 被忽略且与平台绑定；依赖版本用 `requirements*.txt` 固定，环境用一键脚本重建 |

## 一条改动走一遍目录

以“给追球加一条避让逻辑”为例，比较规范的做法是：

1. **找层**：避让属于动作，放 `src/skills/`（例如 `navigation.py` 或 `ball_approach.py`），不要写进策略文件；
2. **找接口**：技能只能通过 `SkillWorld`/`SkillContext` 拿观测和命令，不能 import `LunaPre`；
3. **找测试**：在 `src/tests/` 里补注入假世界的用例（参考 `test_navigation_*.py` / `test_skills_layer.py`）；
4. **接装配**：如果需要新句柄，在 `src/skills/__init__.py` 的 `__all__` 导出，并在 `LunaPre/__init__.py::build_skill_assembly` 装配；
5. **跑门禁**：`python -m pytest src/tests/test_architecture_layers.py src/tests/test_skills_layer.py -q`；
6. **更新文档**：`docs/` 对应说明 + 本 Wiki 的技能/调试页面。

!!! tip "找文件的最短路径"
    先按“层”想：配置/常量 → `ReasonData` 或 `LunaPre/{ball,field,state}.py`；视觉 → `vision_utils/`；世界状态 → `LunaPre/{positions,world_state}.py`；动作 → `skills/`；决策 → `src/Lsh-Macau.py` 或 `mlp/`；执行 → `LunaPre/motion|communication|peripherals`；工具 → `src/tools/`、`Tools/`、`scripts/`。

## 参考源

| 主题 | 参考源 |
| --- | --- |
| 顶层与 `src/` 结构、`examples/`、`scripts/`、`docs/` 清单 | `Software/STRUCTURE.md` |
| 代码结构与快速导航 | `Software/README.md` |
| 各目录实际内容 | `Software/src/`、`Software/docs/`、`Software/scripts/` 当前分支 |
| 部署与入口 | `Software/deploy/systemd/README.md` |
| 分层归属 | `Software/src/tests/test_architecture_layers.py` |

继续阅读：[架构总览](architecture.md) · [快速开始](quickstart.md) · [运维与发布](operations.md)
