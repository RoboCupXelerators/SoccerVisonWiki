# 测试与验收

这套测试体系分四挡：**静态门禁**证明分层与依赖方向没有被破坏，**单元/集成测试**证明契约与时序分支，**前端 `node --test`** 证明面板逻辑，**模拟器与实机验收**证明机器人在世界上真的按预期动。前两挡在任意开发机可跑，后两挡必须绑定 Unity、树莓派/Jetson 或整机环境。本页给命令、预期量级和提交前检查清单。

!!! note "预期数字是「量级」不是承诺"
    各版本发布说明里的 `passed` / `skipped` 数量会随分支、依赖和硬件变化。本页表格保留分支/版本的**历史记录**，其中 `1066 passed` / `1082 passed` 是 12 月中旬之前 Pi 5 分支提交说明的数字，不是本地 main `58e9900` 或本次 Wiki 更新的重跑结果。判断是否通过看 **failed 为 0** 和 `skipped` 的原因，不要拿旧版本的精确数字卡当前分支。

## 测试分层

| 层 | 证明什么 | 代表入口 | 在哪跑 |
| --- | --- | --- | --- |
| 架构门禁 | 五层 DAG 无环、无跨层 import、决策/技能不 import 驱动；`LEGACY_EDGES == set()` | `src/tests/test_architecture_layers.py` | 任意开发机（纯 AST，不启动运行时） |
| 世界模型门禁 | `WorldState` 语义、provider 注入；Base 层边界由 `test_architecture_layers.py` 的静态扫描覆盖（独立文件 `test_base_layer_boundaries.py` 已在 2026-12-04 清理中删除，README 仍引用，待更新） | `test_world_state_and_dag.py` + `test_architecture_layers.py` | 任意开发机（`ROBOCUPX_BITS=SIM`） |
| 单元/集成 | 视觉、位姿、导航、锁球、射门、通信、面板后端的契约与回归 | `src/tests/test_*.py` | 开发机；少数需要相机/串口/依赖 |
| 技能层独立解释器 | 每个 `skills/*.py` 在不 import `LunaPre` / `vision_utils` / 驱动的情况下可导入 | `test_skills_layer.py::test_every_skill_imports_in_a_fresh_interpreter_without_lunapre` | 任意开发机（子进程 `-I`） |
| 控制面板前端 | 前端纯逻辑、路由、手动控制、轨迹桥 | `web/control_panel/tests/*.test.mjs` | 任意装 Node 的开发机（无构建步骤） |
| 模拟器验收 | Unity 连接、运动响应、锁球抓取、四档弹射 | `docs/SIMULATOR_ACCEPTANCE.md` 的脚本 | 装了 Unity + 模拟器仓库的机器 |
| 实机验收 | 全量 pytest、串口安全基准、连续运行资源观察 | `venv/bin/python -m pytest`、`tools.comm_bench`、`systemctl --user status` | 目标机器人（Pi 5 / Jetson）+ 串口 + 相机 |

## 命令速查

先激活项目环境（在 `Software/` 下）：

```bash
source venv/bin/activate
```

全量 Python（`pytest.ini` 已设置 `testpaths=src/tests`、`pythonpath=src`）：

```bash
python3 -m pytest src/tests -q
```

架构 + 世界模型 + 策略入口最小验收：

```bash
python3 -m pytest src/tests/test_architecture_layers.py \
    src/tests/test_world_state_and_dag.py src/tests/test_skills_layer.py \
    src/tests/test_software_entrypoints.py src/tests/test_lsh_macau.py -q
```

已知插件不兼容时的固定跑法（venv 的 anyio 与 pytest 不兼容）：

```bash
cd src && PYTHONPATH=. PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
    ../../venv/bin/python -m pytest -q tests
```

控制面板前端：

```bash
node --test 'web/control_panel/tests/*.test.mjs'
```

当前 main 新功能的专项回归（`Software/` 下）：

```bash
# 追踪：Native/事件开关、每拍编号、外部导航事件复盘、bench、只读面板
python -m pytest src/tests/test_strategy_trace.py src/tests/test_strategy_trace_modes.py \
  src/tests/test_strategy_trace_ticks.py src/tests/test_navigation_event_replay.py \
  src/tests/test_trace_bench.py src/tests/test_trace_panel.py -q

# 连续 MLP 5.3：控制器/执行器/特征、队友链路、只读预检、分层
ROBOCUPX_BITS=SIM PYTHONPATH=src python -m pytest src/tests/test_mlp_high_level.py \
  src/tests/test_mlp_team_link.py src/tests/test_mlp_preflight.py \
  src/tests/test_architecture_layers.py -q

# 速度曲线/参数与面板
python -m pytest src/tests/test_speed_profile.py src/tests/test_panel_speed_profile.py -q
node --test web/control_panel/tests/velocity.test.mjs

# philia follow-expression 分支（未合入 main）：曲线路径点
python -m pytest src/tests/test_navigation_follow_expression.py -q   # 分支实测 25 passed（桩底盘）

# 托管串口/视觉/策略控制权（可用本机回环/桩；不要在有真实策略时跑）
python -m pytest src/tests/test_managed_runtime.py src/tests/test_managed_startup.py \
  src/tests/test_strategy_handoff.py src/tests/test_managed_prior.py \
  src/tests/test_uart_fault_recovery.py -q
```

无硬件时优先做语法检查，而不是拉起运行时：

```bash
python -B -m py_compile src/LunaPre/positions.py src/LunaPre/runtime.py src/LunaPre/sensor.py
```

`pytest.ini` 只有三件事：`testpaths = src/tests`、`pythonpath = src`、`addopts = -v`；没有自定义 marker 注册。`conftest.py` 会强制 `XEL_AUTO_TEAM_LINK=0`、默认 `ROBOCUPX_BITS=SIM`，并把 `Settings.Vision` 的三个部署相关开关固定为测试值——所以单元测试不会打开真实设备或后台 LINK 线程。

## 架构门禁：五层 DAG 怎么被测出来

`test_architecture_layers.py` 用 AST 扫描 `src/` 的生产模块（包含函数内延迟 import），把每个模块映射到层：

| 层 | 主要模块 |
| --- | --- |
| 0.Base | `ReasonData/`、`strategy_trace.py`、`utils/{coordinates,permission_pids,XeleratorSimPorts,XeleratorReplay}.py`、`LunaPre/{ball,field,state}.py` |
| 1.Perception | `vision_utils/`、`LunaPre/{sensor,vision_link,referee}.py` |
| 2.WorldModel | `LunaPre/{world_state,positions,peer_view}.py` |
| 3.Decision | `Lsh-Macau.py`、`MLPStrategy.py`、`raoqiutest.py`、`team_pass_test.py`、`mlp/` |
| 4.Skills | `src/skills/`、`LunaPre/strategy_tools.py` |
| 5.Actuation | `LunaPre/{communication,peripherals}.py`、`LunaPre/motion/`、`utils/{IceLoongBits,XeleratorSimBits,motion_gate,...}.py` |
| Composition / Tools | `LunaPre/{__init__,runtime}.py`、`control_panel.py`、`diagnose.py`、`trace_panel.py` |

四条测试分别断言：每个生产模块都有层归属、import 图无环、import 只允许「本层 + 允许的下层」、Decision/Skills 不 import 驱动（Bits、相机、`pyserial`）。`src/obit.new.py` / `src/obit.updated.py` 是单文件部署副本，显式排除在 DAG 之外；`main.py` / `test.py` 等 gitignored 本地脚本也不参与。

门禁的边界要说清楚：**AST 门禁能防跨层 import，不能证明运行时行为、线程安全或实机时序正确。** 它过了只代表「架构没被写坏」，不代表「机器人能踢」。

## 单元、技能层与前端

| 测试面 | 关键约束 | 说明 |
| --- | --- | --- |
| 技能契约 | `test_skills_layer.py` | 校验 `skills/__init__.py` 的 `__all__`、`TYPE_CHECKING` re-export 与实时句柄一致；`from skills import *` 不启动运行时 |
| 技能独立解释器 | `subprocess.run([sys.executable, "-I", "-c", ...])` | 断言导入全部技能后 `sys.modules` 里没有 `LunaPre`、`vision_utils`、`utils.IceLoongBits`；这是「技能层可离线测试」的硬证据 |
| 入口与生命周期 | `test_software_entrypoints.py` | LunaPre 入口、运行时初始化、退出清理 |
| 控制面板后端 | `test_control_panel_*.py` | 手动控制、权限门控、串口守卫、静态资源与性能、空闲生命周期 |
| 前端纯逻辑 | `web/control_panel/tests/*.test.mjs` | 直接 import `core/` 模块，不依赖浏览器；覆盖 trace、manual、velocity、surround、statusbar 等 |
| 策略追踪 | `test_strategy_trace.py`、`test_strategy_trace_modes.py`、`test_strategy_trace_ticks.py`、`test_trace_panel.py`、`test_navigation_event_replay.py` | 开关优先级与降级、同拍编号/显式 cause、只读接口/导入导出、事件-only 导航复盘 |
| MLP 5.3 / 托管 | `test_mlp_high_level.py`、`test_mlp_team_link.py`、`test_mlp_preflight.py`、`test_managed_runtime.py`、`test_managed_startup.py`、`test_strategy_handoff.py` | 5.3 合同与执行器、队友年龄门、预检失败保留旧授权、三服务/令牌/抢占语义 |
| 速度曲线/参数 | `test_speed_profile.py`、`test_panel_speed_profile.py`、`web/control_panel/tests/velocity.test.mjs` | 默认值/类型域、预览/应用、COW 快照、诊断与前端曲线 |
| 参数曲线路径点（philia 分支） | `test_navigation_follow_expression.py` | 受限表达式采样/拒绝 unsafe 语法、连续跟踪不停中间点、禁区绕行、终点 yaw、无进展中止、停止；桩底盘不等于实车验收 |

前端测试不需要构建：用 `node --test` 直接跑 8 个 `.mjs` 文件。`README.md` §4 记录的最新结果是 `46 passed, 0 failed`；v9.0.0-rc.1 发布说明也记录 `46 passed`，v8.1.0 时期是 `38 passed`。

## 预期结果量级

同一套命令在不同机器/分支上的记录：

| 场景 | 命令 / 条件 | 记录结果 |
| --- | --- | --- |
| 开发机全量（历史 Pi 5 分支记录，非当前 main） | macOS arm64，`ROBOCUPX_BITS=SIM PYTHONPATH=src pytest src/tests -k "not fresh_interpreter" -q` | `1066 passed, 10 skipped, 2 deselected` |
| 真机全量（历史 Pi 5 分支记录，非当前 main） | Pi 5 + Hailo，含独立解释器隔离与 `hailo_platform` | `1082 passed, 5 skipped, 1 deselected`，`0 failed` |
| 架构 + WorldState/技能/示例组 | v9.0.0-rc.1 发布说明 | `82 passed`（含 3 项示例 smoke） |
| v9.0.0-rc.1 全量 | macOS，默认排除 camera | `1048 passed, 2 failed, 9 skipped, 1 deselected`；2 failed 是 macOS `pty` 资源耗尽 |
| v8.1.0 全量（历史 main） | 干净检出 | `793 passed, 6 failed, 6 skipped`；3 项为现场 `config.json` 差异，3 项为环境（pty ×2、缺 viztracer ×1） |
| 前端 | `node --test web/control_panel/tests/*.test.mjs` | `46 passed` |
| 独立技能解释器 | `test_skills_layer.py -k fresh_interpreter` | 1 passed（子进程内导入全部技能） |

!!! warning "failed 要分类，不要直接回滚"
    历史失败集中在两类：**环境**（macOS 无可用 pty、缺 `scipy` / `viztracer` / `torch` / `hailo_platform`）和**契约过期**（测试还在断言旧返回值，例如把 `ShootWindow()` 当字典）。第一类在目标环境重跑即可；第二类说明测试没跟上接口，必须改成新契约，不能当成「现场回归」解释。

## 模拟器验收

Unity 侧按 `docs/SIMULATOR_ACCEPTANCE.md` 的流程走。场景是 `SoccerSimulatorForXels` 的 `SampleScene`；若改过脚本或场景，先退出 Play、等编译，再进 Play。

| 机器人 | 命令端口 | 状态端口 |
| --- | --- | --- |
| 1 | 20001 | 20002 |
| 2 | 20011 | 20012 |
| 3 | 20021 | 20022 |
| 4 | 20031 | 20032 |

场景控制在 Play 模式下监听 UDP `20100`，可摆机器人/球/调运动缩放：

```powershell
python -m src.utils.XeleratorSceneControl ping
python -m src.utils.XeleratorSceneControl set_robot --robot-id 1 --x -70 --y 0 --yaw 0
python -m src.utils.XeleratorSceneControl set_ball --x 55 --y 35
```

验收顺序：**连接烟测 → 运动响应采集 → 与真机对照 → 锁球 PID 扫描 → 四档弹射**。

| 步骤 | 命令/产物 | 看什么 |
| --- | --- | --- |
| 连接烟测 | `python -m src.tests.sim_acceptance` → `Records/sim_acceptance/sim_acceptance_*.json` | 连接、短距离 x/y/w 运动、小方块 `Move2Path`、盘球/踢球 IO |
| 运动响应采集 | `python -m src.tests.sim_motion_sampling` → `Records/sim_motion/sim_motion_sampling_*.csv` | 各轴各档位的响应中位数；可用 `SIM_MOTION_AXES` / `SIM_MOTION_LEVELS` / `SIM_MOTION_HOLD_S` 缩短 |
| 真机对照 | `python -m src.tests.compare_motion_response --real ... --sim ...` | 按轴/档位/符号报告中位响应并建议下一轮速度缩放 |
| 锁球 PID | `scripts/run_sim_lockball_pid_sweep.py` | 固定场景抓球；当前 `fast` 档 4/4 抓到，平均约 `0.736 s` |
| 四档弹射 | `Bits.Kick(1..4)` / `SetKickPowerLevel(level)` | 分别使用 Unity `kick_speed_m_s` 的 1/2、2/3、5/6、1；6 m/s 配置即 3/4/5/6 m/s |

当前校准基线（Unity `SampleScene`）：`linearSpeedScale=0.26`、`lateralSpeedScale=0.167`、`angularSpeedScale=2.20`、`linearCommandDeadzone=0.064`、`angularCommandDeadzone=0.24`、`linearAcceleration=4.0`、`linearBrakeAcceleration=1.8`、`angularAcceleration=6.0`、`angularBrakeAcceleration=3.0`。这些值只对 `chassis.RobotMoveVector -> XeleratorSimBits.SetWheelSpeed -> Unity` 这条链路成立，不要和直接 `SetTwist(rad/s)` 的标定混用。

!!! warning "模拟器验收脚本要按分支核对"
    `docs/SIMULATOR_ACCEPTANCE.md` 引用的 `src.tests.sim_acceptance` / `sim_motion_sampling` / `compare_motion_response` 以及 `scripts/run_sim_lockball_pid_sweep.py` 在当前工作树中**没有找到**（`src/tests/` 只有 `test_*.py` 与 `conftest.py`）。这些命令需要确认模拟器验收脚本所在的分支/机器后再执行，本文不把它们当作当前分支已具备的能力。

## 实机验收

| 项目 | 做法 | 通过标准（README §4 / `AGENT.md` 记录） |
| --- | --- | --- |
| 全量 pytest | 真机 venv 内跑全量（含 `hailo_platform`、`ArisuIntelligence`、独立解释器） | 历史 Pi 5 分支为 `1082 passed, 5 skipped, 1 deselected`；当前 main 需在目标环境重跑，不能用旧数字代替 |
| 串口安全基准 | `tools.comm_bench --port /dev/ttyUSB0 --seconds 15 --rate 75`，`motion_inhibit=True` | 轮速/盘球恒 0；记录复合帧 p50、`LINK_GET` p50 与超时节拍 |
| 链路节拍（60/75/100 Hz） | `PYTHONPATH=src venv/bin/python -m tools.comm_bench --seconds 25 --rate 75 --noflush --link-interval 0.033 --slow-interval 0.033 --link-timeout 0.01` | 60 Hz 实测 59.9 Hz；75 Hz 平均 73.4–74.5 Hz、1–2% 漏拍；100 Hz 平均 96–97 Hz、3–4% 漏拍，暂不作默认 |
| 离屏定位微基准 | 4 路 640×480 共享内存定位 30 帧 | `mean = 14.05 ms`（p50 14.01、p95 14.42、max 15.20）；`ROI_REFINE` mean 0.21 ms |
| 连续运行 | `lsh-macau.service` 连续运行 41+ 分钟 | 零重启零异常；CPU/温度/内存/共享内存见下表 |
| 退出清理 | `Ctrl+C` / 服务停止 | 底盘停、盘球关；无残留 `control_panel` / `vision_utils` 进程；串口与 `/dev/video*` 释放 |

连续运行观察记录（README §4，Pi 5 + Hailo）：

| 指标 | 记录 |
| --- | --- |
| 策略进程 | `Lsh-Macau.py` 绑核 `{0,1}`，CPU `7.8%` |
| 视觉进程 | `Vision.py` 绑核 `{0,1}`，CPU `94.7%`，`Hailo InferMs = 17.61 ms`，约 `100.3 inf/s`，`ResultAgeMs = 22.45 ms` |
| 定位 worker | `FieldLocalizeWorker` 绑核 `{2,3}`，CPU `47.1%` |
| SoC 温度 | `67.5 °C` |
| 内存 | `663 / 7937 MiB` |
| `/dev/shm` | `3.6 MB` |

!!! warning "串口基准不是控制效果验收"
    `comm_bench` 只测链路吞吐/时延，不证明控制闭环或比赛表现；`--seconds` 不要超过 25（`motion_inhibit` 自带 30 s 看门狗）。benchmark 只覆盖了 Pi 5 + CH340；Jetson `ttyTHS` 与四路相机负载下的抖动仍需单独测。

## 哪些测试在什么硬件上跑

| 测试面 | 开发机（macOS/Linux） | Unity | 机器人（Pi 5 / Jetson） |
| --- | --- | --- | --- |
| 架构门禁、WorldState、技能独立解释器 | ✅ | — | ✅ |
| 视觉/相机模型、外参（`scipy`） | ✅（缺 `scipy` 则 skip） | — | ✅ |
| 控制面板后端/前端 | ✅ | — | ✅ |
| 策略追踪档案（`viztracer`） | ✅（缺包则 skip/失败） | — | ✅ |
| Hailo 视觉、`ArisuIntelligence` | 需 `hailo_platform` | — | ✅ |
| 串口裁判与 pty 相关 | Linux/机器人；macOS 可能 `out of pty devices` | — | ✅ |
| 端口绑定类（UDP/HTTP） | 需允许本地端口绑定 | — | ✅ |
| Unity 闭环、运动响应、弹射 | — | ✅ | 真机对照另行 |
| 连续运行/温度/内存 | — | — | ✅ |

CI（`.github/workflows/ci.yml`）从 2026-12-29 起在 **Python 3.11 与 3.12** 两个版本上跑离线测试（`598f63b`）；新增模块 `utils/iceloong_protocol.py`、`utils/yaw_continuity.py` 等都要先登记进 `test_architecture_layers.py` 的 `MODULE_LAYERS`，否则门禁直接失败。本轮新增的专项用例集中在：USART1 协议与 PTY 夹具（`test_iceloong_bits_protocol.py`、`test_uart_pty.py`、`test_uart_integrity.py`）、航向恢复与镜像（`test_pose_inf_heading.py`、`test_pose_eskf_faults.py`、`test_guard_pose_sample_127.py`）、球门判色与投影融合（`test_tuna_trt_adaptive.py`、`test_ipm_enhancements.py`、`test_ball_range_conflict.py`）、锁球与绕球（`test_lockball_orbit_turn.py`）、状态灯与托管控制权（`test_uart_first_acquire_retry.py`、`test_control_panel_vision_only_pose.py`）。

## 提交前 checklist

- [ ] 架构门禁 + WorldState/DAG + 技能层 + 入口测试通过（至少第 2 组命令）。
- [ ] 改动涉及的专项测试通过，并在 PR 里写出命令与 `passed/failed/skipped`。
- [ ] 全量 `pytest` 跑过；失败的每一项都归类为「环境」或「契约过期」并说明。
- [ ] 前端有改动时 `node --test 'web/control_panel/tests/*.test.mjs'` 通过。
- [ ] 涉及层级、provider、`# impl:` 的改动跑过 `audit_navigation.py --check`，计数未超基线。
- [ ] 新硬件行为（串口、相机、Hailo、Unity）在目标环境实际验证，不能只靠单测。
- [ ] 更新 `CHANGELOG.md`（`[Unreleased]`）或对应版本的发布说明，写清验证与未做验证。
- [ ] 测完清理：`pgrep` 无残留面板/视觉进程，`fuser` 无设备占用。

## 已知限制

- macOS 上 `test_referee_serial.py` 可能因 `pty.openpty()` 资源耗尽失败（`out of pty devices`），与发布代码无关。
- 缺 `scipy` 时外参测试可能跳过；缺 `viztracer` 时原生函数时间线相关档案测试会跳过/降级，但事件-only 路径仍可运行；缺 `torch` 时 Tuna/MLP 前向对照可能跳过；缺 `hailo_platform` 时 Hailo 相关测试跳过。具体条数以本地 main 实际重跑为准。
- 缺 MLP 权重（仓库不附带）时，真实模型加载/比赛能力不能由单测替代；随机权重前向/合同测试通过不等于策略可上场。
- 函数时间线默认 `Native=false`；只跑事件模式测试不能证明 VizTracer 二进制、浏览器嵌入或双向定位在该目标机上工作。Native 含参数实测会超期，只作暂停后的诊断。
- 全量测试默认排除 camera 相关用例；视觉真实相机行为需在机器人上另做验收。
- 测试数量会随分支变化，不要把历史数字当成当前必须满足的精确值。

## 延伸阅读

- [调试与排障](debugging.md)：测试失败后怎么定位到具体分支与拍号。
- [控制面板](modules/panels.md)：面板后端的测试入口与离线模式。
- [架构总览](architecture.md)：五层 DAG 与组合根。
- [运维与发布](operations.md)：systemd、连续运行与部署。
- 团队日志：[2026-10-19 Software 与模拟器工作日志](../team/log/2026-10-19_Software与模拟器工作日志.md)（测试基线、失败分类与「测试不绿不能当门禁」的现场记录）。
