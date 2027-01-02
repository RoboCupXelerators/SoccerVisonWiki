# MLP 连续策略（合同 5.3.0）

> 本页按本地 `Software` 的 `src/mlp/README.md`、`src/mlp/contracts.py`、`inference.py`、`controller.py`、`skill_executor.py` 与 `src/MLPStrategy.py` 重写（实核提交 `58e9900`，2027-01-01）。
> **当前主线的 MLP 已不是旧的“4 模式 + 4 个高层技能”。** 它是 5.3.0 的**连续中层策略**：输入当前与五个历史观测，直接输出机体系前后/左平移、航向修正、近球辅助和盘球/踢球请求；全链路仍受原有导航、裁判和速度护栏约束。

!!! warning "以代码合同为准，旧页和旧 README 已过时"
    旧 Wiki 写的 4.1.0（64 维 / 4 模式）、`HighLevelSkillExecutor`、`RuleFallbackPolicy` 都是历史实现。当前 `contracts.py` 是 `CONTRACT_VERSION = "5.3.0"`；`src/mlp/README.md` 配套的是 **VNext 5.3**，拒绝 5.2 及更早权重，禁止改元数据复用。仓库**不附带**可上场的训练模型，缺权重时 `MLPStrategy.py` 直接报错退出，没有规则兜底。`Software/README.md` 个别旧段仍写 5.0.0，差异以源码合同和 `src/mlp/README.md` 为准。

## 在五层架构中的位置

| 项目 | 内容 |
|---|---|
| 层 | `3.Decision`；`mlp/` 与 `MLPStrategy.py` |
| 世界输入 | `UnitedPosition.GetWorldState()` → 只读 `WorldState`；队友信息经 `mlp.team_link.team_world` 合并 |
| 输出 | `ContinuousExecutor` 通过受保护的 `chassis`、`peripheral`、`navigation` 接口执行；不直接碰驱动、串口或相机 |
| 模型加载 | `load_npz_policy` / `NumpyMLPPolicy`，只用 NumPy 前向 |
| 状态入口 | `PolicyController` 维护显式记忆、历史时间槽、动作截止时间与安全复位 |

`PolicyController` 对训练侧与车端是同一接口；`MLPStrategy.py` 在每拍 `run_strategy_tick` 内调用，并在 `finally` 做安全停机。纯视觉模式在策略入口直接停机：当前 5.3.0 只支持有有效位姿的运行方式。

## 契约常量与张量形状

`contracts.py` 是唯一合同；`inference.SHAPES` 是导出/加载张量形状的权威。当前值：

| 常量 | 值 | 含义 |
|---|---:|---|
| `CONTRACT_VERSION` | `5.3.0` | 加载 `.npz` 时强校验 |
| `CONTROL_PERIOD_MS` | `20` | 控制拍 20 ms |
| `DECISION_PERIOD_MS` | `40` | 按 40 ms 绝对截止时间决策；逾期只执行一次，不补跑漏掉的决策 |
| `ACTION_TTL_S` | `0.100` | 动作有效期，超时停车 |
| `FEATURE_DIM` | `108` | 当前观测 `float32[108]` |
| `HISTORY_DIM` | `114` | 每个历史槽 `float32[114]` = 108 维观测 + 6 维时间/位姿元数据 |
| `LAGS_MS` | `(60, 140, 300, 600, 1000)` | 五个历史槽的目标滞后；`SLACK_MS=(50,60,80,120,150)` |
| `FRAME_DIM` | `125` | 实体池化后的当前帧 |
| `ENTITY_WIDTH` / `TEMPORAL_WIDTH` | `16` / `48` | 每个匿名底盘编码宽度 / 每个历史槽时序编码宽度 |
| `MAX_SPEED_MPS` | `2.5` | 机体系平移速度上限（还受轮速/护栏约束） |
| `HEADING_RANGE_DEG` | `120.0` | 决策目标相对当前航向最大偏移（2026-12-25 由 60° 放宽，转向满量程 360°/s） |
| `CONT_ACTION_DIM` | `4` | 四个连续动作字段；另有盘球/踢球两个二值请求 |
| `ACTION_NAMES` | `forward`, `left`, `heading_delta`, `capture_assist`, `dribble`, `shoot` | 六维动作与 `bool[6]` action mask 的顺序 |

模型包元数据还固定 `architecture="vision_set16_mean_max_count_time64x48_res128x2"`、特征名顺序、`observation_revision="vision_team16_v1"`、归一化口径和 `schema_sha256`。训练、导出和部署任何一侧改字段都必须升合同并重新校验。

## 108 维当前观测 + 5 帧记忆

`features.py` 的 `FEATURE_NAMES` 是唯一权威顺序。当前 108 维分组：

| 下标 | 组 | 维度 | 主要内容 |
|---|---|---:|---|
| 0–11 | 自身 | 12 | 场地位置、朝向 sin/cos、速度、角速度、位姿有效/速度有效/视觉位姿/位姿死区/位姿年龄 |
| 12–23 | 球 | 12 | 机体球位/速度、可见、有效、速度有效、球龄、置信度、持球、坐稳、出现率 |
| 24–35 | 双门 | 12 | 敌门/己门相对位置、有效位、年龄、置信度 |
| 36–51 | 三个底盘 + 队友距离 | 16 | 匿名底盘机体位置、有效位和与独立队友报告位置的距离；不是固定身份槽 |
| 52–67 | 队友 | 16 | 队友位置/速度、在线、位姿有效、包龄、是否要球/追球/射门/顶牛及持球能力 |
| 68–75 | 视觉边线 | 8 | 前/左/后/右墙距与有效位 |
| 76–95 | 上一周期反馈/保护 | 20 | 许可、护栏法向与比例、clipped/rejected/override/assisted、踢球接受、错误、持球/卡死/踢球年龄、能力、位姿健康、决策间隔等 |
| 96–107 | ESP32 队友扩展 | 12 | 相对朝向 cos/sin/有效、共享球速度/有效/饱和、队友盘球能力、要球/传球/扑救/解围 |

坐标永远是 **进攻 `+x`、机体前 `x` 左 `y`**。位置除半场轴长或全场对角，速度除 3 m/s、球速除 8 m/s、角速度除 10 rad/s，事件时长除 2 s，决策间隔除 0.2 s；所有输入限制在 ±1，**训练侧不得额外加旧均值方差标准化**。`FEATURE_NAMES` 的第 96–107 项与旧 README 的低编号排版不同，以当前源码为准。

### 匿名底盘池化与历史对齐

- 当前最多取三个底盘。每个实体由 9 维输入经 `9 → 24 → 16` 的 SiLU 网络编码；对有效实体取均值、逐维最大值和有效计数/3，空集全零。旧 36–51 的固定排序槽不再直接拼接；`FRAME_DIM = 108 − 16 + 2×16 + 1 = 125`。底盘按距离再按机体 x、y 排序取前三，**跨帧序号不是身份**，对手与队友可能重叠。
- 每个历史槽目标为 60/140/300/600/1000 ms，选取不晚于目标且落在 slack 内的独立控制帧，不重复造帧。五槽按时间顺序保留在 `float32[5,114]`；不足的槽全零。
- 历史位置已对齐当前机体，保留原拍年龄/有效位/位移与相对转角 `sin_rotation`/`cos_rotation`。每槽 `FRAME_DIM + 6 = 131` 经过 `131→64→48` 的时序编码；五个 48 维结果与当前 125 维帧拼接成 365 维输入。
- 球预测与实测由可见性、球龄区分；显式场地速度最多外推 200 ms。输入只来自 `WorldState` 和已注入的队友链路，检测不到的机器人不会被补全。旧全局特征中的身份、排序、固定槽等已移除。
- 缺少可信采集时钟的数据年龄置 1；缺少可信来源的置信度、视觉健康、障碍和队友速度等置零。球龄是距上次可见快照的时间；队友球用包龄。不要把它们解释成相机曝光时刻。

## 连续动作怎么被解释

`PolicyAction` 的六个字段由 `NumpyMLPPolicy.predict` 从 6 维输出解码；`masked(mask)` 把不允许的字段清零/置否。推理全程 NumPy `float32`，不依赖 torch。

| 字段 | 网络输出 | 执行解释 |
|---|---|---|
| `forward`, `left` | 前/左两块经 tanh 后裁剪 | 合模长超过 1 时按 1 归一，再乘 `MAX_SPEED_MPS=2.5` m/s；实际下发还经轮速上限、斜率、导航护栏 |
| `heading_delta` | tanh，∈[-1,1] | 动作开始时把目标航向设为 `当前 yaw + 120° × heading_delta`；执行端每拍按 3×角误差（限 **±360 °/s**）闭环跟踪，不是每次直接下发开环角速度 |
| `capture_assist` | `(tanh+1)/2`，∈[0,1] | 仅近球且 mask 允许时启用，按球横向偏差给出最多 ±0.2 m/s 的修正；随后仍一起归一化/进护栏，不能绕过安全限制 |
| `dribble` | logit >0 为真 | 需 `dribbler` 能力与 mask；执行器用固定 `0.45` 功率请求盘球；不允许时报告 rejected |
| `shoot` | logit >0 为真 | 仅当面向对方半场 ±80°、执行器有射门能力且 `memory.ball_seated` 时才允许；一次决策最多出脚一次，最小间隔 0.20 s，后续保持拍不重射 |

`ContinuousExecutor.mask(ws, memory)` 当前返回 `bool[6]`：前三项/盘球看运动许可、位姿、有盘球器；辅助看近球；射门看向上、球已坐稳和射门能力。其中 **hold 动作**的保持拍（`action=None`）只重复执行已接受的上一动作，直到 100 ms 到期；动作掩码/投影后的结果不会回算成训练时请求概率。

### 每拍顺序与失效保护

`MLPStrategy.step()` 的顺序是：取 `team_world` → `controller.observe(ws, now)` → 到期才调用 `policy.predict(packet["current"], packet["history"])` → `controller.act(action)` → 发送队友状态 → `trace.observe("mlp", ...)`。训练/复用控制器的最小骨架与 `src/mlp/README.md` 相同：

```python
packet = controller.observe(ws, now=simulation_time, placement=referee_repositioned)
action = None
if packet is not None:
    action = policy.predict(packet["current"], packet["history"])  # 训练时用同合同随机采样并保存 mask
report = controller.act(action)
```

`observe` 和 `act` **每个控制拍必须成对调用**；`act` 后还会在保持拍执行已投影动作。被拒绝、停机、保持期间也要调用 `act`。每局重置、重新放行、换边、定位无效、时钟倒退、间隔超过 200 ms、位姿跳变（15 cm 或 30° 加随时间余量）和 `placement` 都会隔离历史并复位；不要用墙钟训练耗时当仿真动作时长。

| 情形 | 行为 / `ExecutionReport.branch` |
|---|---|
| `not ws.can_move` | 停车 + 关盘球，`no_permission` |
| 位姿无效/过期 | 停车 + 关盘球，`invalid_pose` |
| 导航禁区接管 (`RestrictedArea()` 为假) | 交给原导航，`restricted_recovery`，不发神经网络动作 |
| 动作已过 100 ms 有效期 | 复位并 `expired` |
| 缺动作/错拍（due 与 `action is not None` 不一致） | 复位并 `missing_or_unscheduled_action` |
| 底盘拒绝速度请求 | `chassis_denied` |
| 纯视觉模式 | 策略入口复位并 `pure_vision_unsupported` |

`ExecutionReport` 的 `request` 是 mask 后请求，`projected` 是送底盘的机体系 `(m/s,m/s,deg/s)`，`applied` 是速度护栏输出（未知则 `None`），**`applied` 不是实测轮速，`kicked` 只表示接口接受请求**。`ContinuousExecutor.stop()` 同时通过 `chassis.stop()` 与 `Dribble(False)` 做安全停机。单拍内超时检查不是硬件看门狗。

## ESP32 协作（Vision MLP 5.3）

实车沿用配对 LINK，SIM 由 `Communication.for_strategy` 绑定同一收发对象。每拍先合并 `team_world`，再 `observe`，`act` 后 `send_team_status`：

- 发送 16 字节扩展帧，附场地球 xy（cm）、速度（每档 2 cm/s）和意图；10 字节头 reserve 低七位是 128 档朝向，高位是**盘球能力**（不等于持球）。
- 当前帧 52–67 的队友位置最多保留 300 ms；共享球和新增状态只在 150 ms 内使用（`TACTICAL_TTL_S`）。年龄取本机接收与内容变化年龄的较大值；无源时间戳/序号时不能识别所有迟到包，旧历史只保留当时观测和包龄。
- 新增输入 96–107：队友相对朝向 cos/sin/有效、共享球速度/有效/饱和、队友盘球能力、要球/传球/扑救/解围意图。射门和顶牛沿用 62/63。
- 要球/传球走几何线索：距离 25–100 cm、朝向持球者的误差 ≤20°、中间 12 cm 半宽走廊无障碍才可要球；持球者收到有效要球、对准 ≤10°、通道无阻且执行器接受踢球才报传球，否则报射门。事件只广播保留 80 ms，护栏接管或复位会清空，不重复触发外设。
- **没有自动分配角色，也不保证接球成功。** 队友报告不能写进本机视觉、持球或踢球许可；扑救/解围只解码。身份不确定时不要从输入猜“这是对手还是队友”。

## 模型加载、预检与部署

| 环节 | 当前事实 |
|---|---|
| 权重默认路径 | `src/ReasonData/data/mlp_policy.npz`（仓库不附带真实权重） |
| 覆盖路径 | 环境变量 `XEL_MLP_MODEL` |
| 加载校验 | `load_npz_policy` 强校验合同版本、`feature_dim`、结构、权重形状/类型、有限值与元数据；不匹配就抛错，不启动 |
| 导出 | 训练侧按 `inference.SHAPES` 通过 `save_npz_policy(path, weights)` 写入 CPU float32 数组；`head.weight`/`head.bias` 按六动作顺序合并，训练专用 logit std、Critic 等不导出 |
| 托管启动 | `xel-run MLPStrategy.py` 会在 import `LunaPre` 前做 `STRATEGY_PREFLIGHT = "mlp-policy"` 只读预检：存在性、压缩包、5.3.0/schema、形状类型、有限值、checksum；失败保留旧策略授权与运行状态 |
| 无模型/异常 | `MLPStrategy.py` 无规则回退，缺权重直接失败；备用方式是单独运行 `Lsh-Macau.py`（不能同时抢串口） |
| 模型路径 | 解析统一处理 `~`、相对路径与 `chdir`；预检通过后把已校验的副本固定给本次正式加载，预检后再删/替换文件不影响启动；下次预检仍从磁盘重新校验，显式 reload 清掉固定 |

!!! warning "转向合同变了，旧 180 °/s 权重不能用"
    执行器转速上限从 180 °/s 放宽到 360 °/s：转向输出满量程由 60° 改为 120°，转向输出的含义变了，**契约哈希随之改变**，按 180 °/s 训练的旧 5.3.0 权重会被加载检查拒绝，必须用新合同重训；规则策略 `Lsh-Macau` 不受影响。

!!! note "Eleos 开环执行器（`58e9900`）"
    `MLPStrategy.py` 在 `use_eleos_open_loop()` 为真（主机短名 `eleos` + IL + 速度环关闭）时改用 `EleosOpenLoopExecutor`：同样的输出定义（满量程仍是 2.5 m/s、360 °/s，目标航向仍是 ±120°），只把操控响应用的“输出斜率”改成 `_drive_mps=3.25`、`_turn_per_s=3.9` /s，并在反馈特征里反演这层映射。**合同、schema、掩码、舵机与 SIM/速度环默认值都不变**，所以不需要重训、也不影响其他机器；如果本机 `XEL_MLP_MODEL` 指向旧权重仍可加载，但训练数据是按新斜率采的才能对齐。

预检不是运行时初始化保证：未被覆盖的错误仍可能发生在旧策略已被替换之后。默认路径与预检流程来自 `MLPStrategy.py` 和 `src/tools/run_strategy.py`，详见[托管运行时](../managed-runtime.md)。训练主进程只应独立读取合同；完整包和实车 worker 在 Software 内，训练参数/规模以训练仓库（VNext）文档为准，本页不编造。

## 观测/动作输出与追踪

每拍 `trace.observe("mlp", [branch, kicked, projected, applied, clipped, rejected, age_s])` 写入[策略运行档案](../strategy-trace.md)。这能回答「哪个动作被 clip / reject、是否发到后端、动作保持了多久」；它**不是**实测物理速度或进球证据。配合 `strategy_trace.decision`/`because` 可按需加业务判断事件；原生函数时间线只证明调用过，不能自动证明网络语义。

## 验证与限制

复现命令（在 `Software` 仓库根，隔离 SIM 环境）：

```bash
ROBOCUPX_BITS=SIM PYTHONPATH=src python -m pytest -q \
  src/tests/test_mlp_high_level.py \
  src/tests/test_mlp_team_link.py \
  src/tests/test_mlp_preflight.py \
  src/tests/test_architecture_layers.py
```

- 现有测试覆盖合同维度/元数据、特征编码、时间槽、控制器到期与复位、执行器 mask/安全门/报告、团队链路年龄门控与传球意图、`.npz` 校验/前向（有 torch 时与参考计算对照）和托管预检；高维测试使用随机权重与模拟执行器。
- **这些测试不证明比赛能力。** 仓库没有可上场的训练模型；上线前必须使用配套 VNext 5.3 完成真实样本回放、完整控制链验证和 Pi 5 / Jetson 共载实测。README 明确说当前没有实机验收结论，不能在对外材料中把随机权重回归写成模型效果。
- 5.2 及更早模型被 5.3.0 拒绝；不要只改 `meta_json` 的版本号复用。回滚组合见 `src/mlp/README.md`（Software `46f2bfe`、VNext `93c21e1` 及对应配置/权重），本页不将该历史组合当作当前默认。
- 5.2/5.3 阶段的主要变化包括匿名三底盘的时间对齐、ESP32 队友观测的年龄门控和确认传球信号，以及输出动作的完整 mask/保持拍重验；旧 4 模式执行器/记忆页面不再适用。

## 延伸阅读

- [架构总览](../architecture.md)：五层依赖边界与组合根。
- [策略与运行时](strategy.md)：`Lsh-Macau` 与策略入口。
- [托管运行时](../managed-runtime.md)：`xel-run` 与 MLP 预检。
- [策略追踪与函数时间线](../strategy-trace.md)：看 `trace.observe("mlp", ...)`、函数调用和每拍报告。
- [控制面板](panels.md)、[上下位机通信](communication.md)、[速度曲线与速度参数](../speed-profile.md)。
- 原始文档：`Software/src/mlp/README.md`、`Software/src/mlp/contracts.py`、`Software/docs/MANAGED_RUNTIME.md`。
