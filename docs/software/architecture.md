# 架构总览

> `Software` 的生产代码按**严格单向 DAG** 分层：五层核心链路（0.Base → 1.Perception → 2.WorldModel → 3.Decision → 4.Skills）之外，还有 **5.Actuation 执行适配层**和 **Composition 组合根**。分层的价值不是好看，而是让每一次策略调用都能 Cmd+click 追到实现、让技能能离线测试、让 SIM 与真机共用同一套语义。
> 本页讲清层怎么分、契约怎么定、门禁怎么卡、运行时怎么装，以及历史审计解决了什么。

## 先厘清：五层、六层与组合根

“五层严格 DAG”是 README 的**简称**，指 0.Base～4.Skills 五层核心链路。但 `Software/STRUCTURE.md` 的“运行时分层契约”和 `Software/docs/ARCHITECTURE_AUDIT.md` 的表是完整实现视图，还包含：

- **5.Actuation**：真正接触硬件的执行适配（通信、外设、底盘混控、Bits）；
- **Composition**：组合根（`src/LunaPre/__init__.py`、`src/LunaPre/runtime.py`），负责把各层装配起来；
- **Tools**：控制面板、诊断、复盘等独立入口，允许依赖所有层。

!!! note "统一表述"
    “五层严格 DAG” = **0.Base–4.Skills** 五层；完整契约 = **五层 + 5.Actuation 执行适配层 + Composition 组合根**。本页与本站其他页面都按这个口径写，避免出现“到底是 5 层还是 6 层”的歧义。

| 说法 | 实际包含 |
| --- | --- |
| README 的“五层架构 / 五层严格 DAG” | 0.Base、1.Perception、2.WorldModel、3.Decision、4.Skills |
| `STRUCTURE.md` 运行时分层契约、审计表 | 上述五层 + 5.Actuation + Composition（+ Tools） |
| 门禁 `test_architecture_layers.py` 的 `ALLOWED_LAYERS` | 完整表：六层 + Composition + Tools |

## 分层职责与允许依赖

依赖只能**向下或同层**，不允许反向、不允许循环：

| 层 | 职责 | 允许直接依赖 | 代表文件 |
| --- | --- | --- | --- |
| 0.Base | 配置、日志、坐标/角度/哨兵纯函数、航向连续性校验、场地几何、球与场地常量、运行档案 | Base | `src/ReasonData/config.py`、`src/utils/coordinates.py`、`src/utils/yaw_continuity.py`、`src/LunaPre/{ball,field,state}.py`、`src/strategy_trace.py` |
| 1.Perception | 相机采集、视觉后端、检测/融合、场地线定位、位姿校验、裁判盒语义 | Base、Perception | `src/vision_utils/`、`src/LunaPre/{sensor,vision_link,referee}.py` |
| 2.WorldModel | 只读世界快照：位姿、球、球门、队友、裁判、运动闸门；不持有技能、不下发命令 | Base、Perception、WorldModel | `src/LunaPre/{world_state,positions,peer_view}.py`、`LunaPre/{enemy_tracker,goal_orientation}.py` |
| 3.Decision | 决策：读世界快照，选择技能/分支；当前主策略与 MLP 策略入口 | Base、Perception 语义接口、WorldModel、Decision、Skills | `src/Lsh-Macau.py`、`src/MLPStrategy.py`、`src/mlp/` |
| 4.Skills | 可复用动作与几何：锁球、绕球转、导航、射门、拦截、防守等，接收注入的观测/命令接口 | Base、Perception 语义接口、WorldModel、Skills | `src/skills/`、`src/LunaPre/strategy_tools.py` |
| 5.Actuation | 执行适配：LINK 通信、外设、底盘混控与限幅、Bits 驱动与 USART1 编解码、运动闸门、托管 UART 客户端/服务端 | Base、Actuation | `src/LunaPre/{communication,peripherals}.py`、`src/LunaPre/motion/`、`src/utils/{IceLoongBits,iceloong_protocol,motion_gate,uart_client,uart_service}.py` |
| Composition | 读 `RoboInfo.Bit` 选择 SIM/IL 后端，构造硬件对象，注册 providers，装配技能 | Base、Perception、WorldModel、Skills、Actuation（不反向依赖 Decision） | `src/LunaPre/__init__.py`、`src/LunaPre/runtime.py` |
| Tools | 面板、诊断、函数时间线复盘、链路/速度/追踪基准、策略启动入口等独立入口 | 所有层 + Tools | `src/control_panel.py`、`trace_panel.py`、`src/diagnose.py`、`src/tools/`（含 `xel-run`、`run_strategy.py`） |

```text
Composition（装配运行时各层；不反向依赖 3.Decision）
  ├─ 3.Decision ──调用──▶ 4.Skills ──命令──▶ 5.Actuation ──▶ 硬件
  ├─ 3.Decision ──只读──▶ 2.WorldModel
  ├─ 4.Skills   ──只读──▶ 2.WorldModel
  └─ 2.WorldModel ──只读──▶ 1.Perception ──▶ 0.Base

依赖方向（import 方向）：Decision → Skills/WorldModel；Skills/WorldModel →
Perception → Base；Actuation → Base。Base 只依赖自己。
```

## 层间契约

规则本身很短，难的是每次都守住。当前契约如下：

| 规则 | 具体要求 |
| --- | --- |
| 禁止反向依赖 | 1.Perception / 2.WorldModel 不得 import 3.Decision / 4.Skills；5.Actuation 不得被 Decision/Skills import |
| 新模块的层级登记 | `utils.yaw_continuity` 记 Base（与传输无关的角度校验，调用方负责拒旧样本），`utils.iceloong_protocol` 记 Actuation（USART1 编解码）；新文件必须同时加入 `MODULE_LAYERS`，否则门禁直接失败 |
| 0.Base 只依赖自己 | `ReasonData`、`utils/coordinates`、`LunaPre/{ball,field,state}` 等不得向上 import，精确 import `LunaPre`（Composition）也会被拒 |
| Decision/Skills 不碰驱动 | 3.Decision 与 4.Skills 不得 import `serial`、`utils.IceLoongBits`、`vision_utils.Vision`、相机后端等驱动模块 |
| Skills 子模块不 import LunaPre | `src/skills/` 只能通过 `SkillContext` / `SkillWorld` 拿到观测与命令；唯一例外是包门面 `skills/__init__.py` 的**延迟 `import LunaPre`**（`SKILL_LIVE_HANDLE_EDGE`），只为 `from skills import *` 暴露 live handle，且只允许 `navigation`/`lockball`/`shooting`/`turn_to_with_ball`（含 `TurnTo_with_ball` 兼容别名）/`skill_assembly` 这几个名字 |
| 策略只用组合根门面 | 策略可从 `LunaPre` 拿 `UnitedPosition`、`chassis`、`peripheral`、`navigation`、`shooting`、`build_skill_assembly`、`Communication` 等，不得拿裸 `Bits`/`vision`/`_runtime` |
| WorldModel 只读 | `Positions` 不再持有导航/射门技能，也不下发底盘/外设命令；`WorldState` 是 `@dataclass(frozen=True)`，返回后不可修改 |
| 装配只有一处 | 硬件对象、providers、技能装配只在 Composition 中完成；技能不要自己 `new` 硬件对象 |
| 无历史例外 | `LEGACY_EDGES == set()`，不允许“先例”式的跨层 import |

代码里的白名单就是契约的可执行版本（节选自 `src/tests/test_architecture_layers.py`）：

```python
ALLOWED_LAYERS = {
    BASE: {BASE},
    PERCEPTION: {BASE, PERCEPTION},
    WORLD: {BASE, PERCEPTION, WORLD},
    DECISION: {BASE, PERCEPTION, WORLD, DECISION, SKILLS},
    SKILLS: {BASE, PERCEPTION, WORLD, SKILLS},
    ACTUATION: {BASE, ACTUATION},
    COMPOSITION: {BASE, PERCEPTION, WORLD, SKILLS, ACTUATION, COMPOSITION},
    TOOLS: {BASE, PERCEPTION, WORLD, DECISION, SKILLS, ACTUATION, COMPOSITION, TOOLS},
}
LEGACY_EDGES = set()   # 没有历史例外：任何跨层依赖和循环都会直接失败
```

!!! tip "判断新代码该放哪层"
    先问“它接触硬件吗？”→ 5.Actuation；“它在维护一份世界状态吗？”→ 2.WorldModel；“它是一次可复用的动作吗？”→ 4.Skills；“它在做分支选择吗？”→ 3.Decision；“它被谁调用都合理、且只依赖纯数据吗？”→ 0.Base。不确定时先看 `MODULE_LAYERS` 里相邻文件被分到哪层。

## 门禁如何保证

`src/tests/test_architecture_layers.py` 不做运行时行为测试，而是用 **AST 静态扫描**整个 `src/` 的生产模块：

- 解析绝对/相对 import，**包括函数体内的延迟 import**；
- 用 Tarjan 强连通分量检查核心包与策略入口的 import 图无环；
- 逐条断言每个模块有层归属、每条依赖在 `ALLOWED_LAYERS` 内、Decision/Skills 不碰驱动；
- 只对单文件部署副本（`obit.new.py` 等）和本机脚本（`main.py`/`test.py`）做排除，并同步排除 `src/tests` 与本地 `ROS2_Nodes`。

四个用例分别对应四类常见错误：

- `test_all_production_modules_have_a_layer`：新增文件忘了登记层归属；
- `test_production_import_graph_is_acyclic`：包之间出现循环 import；
- `test_production_imports_follow_layer_boundaries`：反向依赖或跨层 import；
- `test_decision_and_skills_do_not_import_drivers`：决策/技能直接抓硬件驱动。

| 门禁文件 | 锁住的契约 |
| --- | --- |
| `src/tests/test_architecture_layers.py` | 全量模块分层归属、DAG 无环、允许依赖、Decision/Skills 驱动禁令；对应 `PACKAGE_LAYERS` / `MODULE_LAYERS` / `LEGACY_EDGES == set()` |
| `src/tests/test_world_state_and_dag.py` | `WorldState` 冻结语义、哨兵归一化、provider 注入构造器 |
| `src/tests/test_skills_layer.py` | `src/skills/` 的 `__all__` 与公共类/函数一致、`from skills import *` 的 live handle 不启动硬件、技能可离线注入 |
| `src/tests/test_software_entrypoints.py` | 入口 import、运行时生命周期与退出清理 |
| `src/tests/test_examples.py` | `examples/` 离线技能示例可在无硬件环境运行 |

!!! warning "门禁只证明静态边界"
    AST 门禁能防跨层 import，但不能证明运行时行为、线程安全或实机时序正确。跨层依赖为零 ≠ 算法无缺陷；真实运动、四相机并发、长时间稳定性仍要在 Unity/真车按验收流程测。

常用门禁命令（在 `Software` 仓库根、激活 venv 后执行）：

```bash
python -m pytest src/tests/test_architecture_layers.py -q
python -m pytest src/tests/test_world_state_and_dag.py src/tests/test_skills_layer.py -q
python -m pytest src/tests -q -ra
node --test web/control_panel/tests/*.mjs
```

!!! note "已被清理的门禁文件"
    旧文档（`README.md`、`v9.0.0-rc.1` 发布说明）会提到 `src/tests/test_base_layer_boundaries.py`。该文件已在 2026-12-04 的测试清理中删除：它原本的 21 个参数化用例由 `test_architecture_layers.py::test_production_imports_follow_layer_boundaries` 覆盖（0.Base 只依赖 Base、拒绝精确 import `LunaPre`）。清理报告见 `Software/docs/reviews/test-script-cleanup-20261204.md`。

## 运行时组装

导入 `LunaPre` 会**急切**初始化运行时（没有惰性代理），顺序大致是：

1. 导入 `ReasonData`：`Preference` 读 `src/ReasonData/data/config.json`，用 `DEFAULT_CONFIG` 在内存补齐并精简落盘；初始化 `logger`；`strategy_trace.auto_start()` 决定是否自动录运行档案。
2. 导入 `LunaPre` → `LunaPre/runtime.py`：按 `RoboInfo.Bit` 选后端，构造 `Bits`（`IceLoongBits` 或 `XeleratorSimBits`）、`Car`、`Peripherals`、`Sensor`、裁判读取、`MotionGate`、视觉链路。
3. `configure_*()` 注册具名 provider：`SensorProviders`、`VisionLinkProviders`、`NavigationProviders`、`PositionsProviders`、`ShootingProviders`、`PeerViewProviders`、`TeamLinkProviders`（集中注册点见 `runtime.py`）。
4. 创建 `Positions` 只读门面与 `WorldModel`：`UnitedPosition = Positions()`，`GetWorldState()` 每拍冻结一份快照。
5. `build_skill_assembly()`：把 `SkillWorld`/`SkillContext`、`LockBall`、`TurnController`、`Navigation`、`ShootingGeometry`、`PureVisionCombat` 装配成 `SkillAssembly`，并暴露 `lockball`/`turn_to_with_ball`/`navigation`/`shooting` 实时句柄。
6. 3.Decision 层（`Lsh-Macau.py` 或 `MLPStrategy.py`）每拍调用 `GetWorldState()` 读快照，再调用技能或 `chassis`/`peripheral` 下达意图；5.Actuation 负责把意图变成轮速、盘球、踢球与串口帧。

### 托管模式新增的进程边界

main 当前在原有直接模式之外新增了三项常驻用户服务：`xel-uart`（独占 IL 串口、唯一串口状态拥有者与授权真源，样例单元默认 `--enable-motion`）、`xel-vision`（独占四相机、提供共享视觉与位姿先验）、`xel-panel`（`0.0.0.0:8080`，默认只读，概览页可重启/停止前两项）。策略不再自己开串口/相机，而是由 `xel-run` 或托管目录的 Python 入口登记、预检并在首次主线程输出时显式申请控制权；控制权为「显式接管 + 待恢复栈」，授权不按空闲时间过期，仅轮速/盘球两个执行轴按 `ttl_s`（默认 150 ms）归零。**分层 DAG 没有因此取消**：`utils.uart_client` / `uart_service` / `uart_control` / `uart_telemetry` 在 5.Actuation，`utils.managed_runtime` 在 Base，`run_strategy` 属于 Tools；策略仍只走组合根公开接口。不要把“服务化”误解成 Decision 可以直接 import 驱动。控制权、安装/回滚、速度参数 token 和未验收硬件边界见[托管运行时](managed-runtime.md)；策略启动与 MLP 只读预检见其 `xel-run` 一节。

| 装配物 | 构造点 | 谁消费 |
| --- | --- | --- |
| `Bits` / `Car` / `Peripherals` / `Sensor` | `src/LunaPre/runtime.py` 的 `_build_sim_backend` / `_build_iceloong_backend` | 技能、策略、面板 |
| `Positions` / `WorldModel` | `src/LunaPre/positions.py`、`world_state.py` | 策略（只读）、MLP 观测编码 |
| `SkillAssembly` | `src/LunaPre/__init__.py::build_skill_assembly` | 策略、工具、MLP 执行器 |
| `SkillContext` / `SkillWorld` | `src/skills/context.py` | `src/skills/` 全部技能 |
| `UnitedPosition` / `chassis` / `peripheral` | `LunaPre` 包级句柄（import 时绑定） | 策略作者直接 import |

## 为什么这样分层

| 收益 | 具体表现 |
| --- | --- |
| Cmd+click 可追踪 | 策略里的 `navigation`/`lockball`/`shooting` 都是具名对象；provider 也是具名函数（如 `_robot_ball`），不再注册 lambda，IDE 能一路跟到实现 |
| 可离线测试 | 技能只依赖 `SkillWorld`/`SkillContext`，测试可以注入假观测和记录型命令 sink，不启动串口/相机 |
| 仿真/真机共用 | SIM 与 IL 共用同一套 `Positions` 语义和墙距计算，差异被收口在 5.Actuation 的 Bits 后端 |
| 防止“查世界顺手动车” | `Positions` 只读化后，`Pos2Pos`/`Move2Path`/`ShootWindow` 全部迁到技能层，读与写分离 |
| 退役/替换有边界 | 换视觉后端、换下位机、删旧策略入口都只影响对应层；`LEGACY_EDGES` 为空意味着没有隐藏兼容路径 |

## 历史审计与已解决问题

`Software/docs/ARCHITECTURE_AUDIT.md` 记录过一次基线审计（2026-09-07，`main` 的 `9a4a5c1`）以及五层架构落地后的状态。审计里明确“已解决”的典型问题包括：

| 历史问题 | 处理结果 |
| --- | --- |
| SIM 墙距几何在 Lidar 适配器与 `Sensor` 里各算一份 | 统一到 `Sensor` 的 Bits 位姿→墙距计算 |
| `Sensor` 包着原生雷达驱动、扫描线程与诊断转发 | 删除原生分发/扫描线程/诊断转发，主线只用 Bits |
| `Car` 把 14 个私有方法转发给 `MotionBackend` | 直接调用混控器，保持运动与权限语义 |
| `Runtime` 重复包装 `RecordingCar` 构造参数 | 直接构造 `RecordingCar` |
| 包级生命周期函数同步了第二套运行时全局量 | 用稳定代理跟随当前实例跨重启 |
| `Runtime` 关停时丢弃自己的串口裁判没有停 | 先关闭自持的裁判 worker，再清 providers |
| 配置迁移覆盖当前相机顺序 | 仅在旧 `VisionVals` 存在时才应用相机映射 |
| 迁移丢弃原配置 | 校验迁移后保留 `cfg.cache.json` |
| 控制面板还提供已退役的定位源与扫描诊断 | 设置与墙预览改为 Bits-only 运行时 |

审计同时明确定义了要**保留的接口**：`FieldRobotPose()` 仍是无参观测查询；`DirectDistance()`/`DirectDistanceSnapshot()` 返回前后左右毫米与不可用哨兵；`runtime.lidar` 仍是 `runtime.sensor` 的旧调用方别名；`auto_start_lidar` 参数保留但主线无硬件效果；`RecordingCar`/`RecordingPositions` 仍负责输出与位置采集；`MotionBackend` 保留轮速分配、滤波与输出限幅。

## 已知差异与阅读提醒

- README 常用“五层架构”简称，完整实现是 **五层 + 5.Actuation + Composition**；判断具体依赖时以 `ALLOWED_LAYERS` 为准。
- `STRUCTURE.md` 是某一时刻的快照，个别条目可能落后于当前分支；本页的层表以 `src/tests/test_architecture_layers.py` 的 `PACKAGE_LAYERS`/`MODULE_LAYERS` 为准。
- 团队知识库中的旧架构分析可能写“惰性代理、`offence.py`/`defence.py` 入口”，那是 `main` 早期状态；当前分支是急切初始化 + `Lsh-Macau.py` 主策略。
- 新增模块必须先在 `MODULE_LAYERS`/`PACKAGE_LAYERS` 里登记层归属，否则 `test_all_production_modules_have_a_layer` 会失败。

## 参考源

| 主题 | 参考源 |
| --- | --- |
| 五层契约、历史审计、已解决问题 | `Software/docs/ARCHITECTURE_AUDIT.md` |
| 运行时分层契约与目录 | `Software/STRUCTURE.md` |
| 分层理由与本分支改动 | `Software/README.md` §1 |
| 门禁实现（层表、白名单、Tarjan SCC） | `Software/src/tests/test_architecture_layers.py` |
| 新架构迁移背景 | `Software/docs/releases/v9.0.0-rc.1.md`、`-usage.md` |
| 托管运行时/速度/追踪新增边界 | `Software/docs/MANAGED_RUNTIME.md`、`SPEED_PROFILE.md`、`STRATEGY_TRACE.md` |

继续阅读：[目录地图](directory-map.md) · [测试与验收](testing.md) · [策略与运行时](modules/strategy.md) · [调试与排障](debugging.md)
