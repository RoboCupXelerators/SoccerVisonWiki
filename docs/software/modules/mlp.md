# MLP 高层策略

MLP 高层策略位于五层架构的 **3.Decision** 层：它只从 `WorldState` 读世界、只向 **4.Skills** 输出中层动作，不直接碰驱动、串口或相机。当前 Software 工作树里的实现是 **纯 NumPy 推理的帧堆叠 ResMLP**（合同 `4.1.0`），训练侧与真车共用同一份观测/动作契约；`src/mlp/` 与 `src/MLPStrategy.py` 是它的全部代码边界。

!!! note "本页口径"
    本页数字以 `src/mlp/contracts.py` 的 `CONTRACT_VERSION = "4.1.0"` 为准。`Software/README.md` §5 仍在描述合同 `3.1.0`（48+16 维观测、8 个技能、6 维连续参数、GRU 与 `RuleFallbackPolicy`），与当前源码不一致，差异集中列在文末「版本口径差异」。

## 在五层架构中的位置

| 项目 | 内容 |
| --- | --- |
| 所属层 | `3.Decision`（`src/tests/test_architecture_layers.py` 的 `PACKAGE_LAYERS["mlp"]`） |
| 入口文件 | `src/MLPStrategy.py` |
| 世界观测 | `UnitedPosition.GetWorldState()` → `LunaPre.world_state.WorldState`（含 `robot_vel`、`ball.robot_vel_cm_s` / `ball.field_vel_cm_s`） |
| 动作出口 | `HighLevelSkillExecutor` → `SkillAssembly` 的 `navigation` / `lockball` / `turn_to_with_ball` / `shooting` / `pure_vision` |
| 禁止依赖 | 5.Actuation、底盘驱动、相机、串口；分层门禁会静态扫描（含函数内延迟导入） |

`mlp` 包对外只暴露契约、特征、推理、记忆、执行器与队友链路六块，`__init__.py` 的 `__all__` 就是公开 API。策略入口不反向 import `runtime`，队友帧的收发由 `mlp.team_link` 通过入口传入的 `comm` 完成。

## 观测与动作契约

契约常量全部集中在 `contracts.py`，训练仓库与车端必须逐字段一致：

| 常量 | 值 | 含义 |
| --- | --- | --- |
| `CONTRACT_VERSION` | `4.1.0` | 观测/动作契约版本，加载 `.npz` 时强校验 |
| `CONTROL_PERIOD_MS` | `20` | 控制周期（50 Hz） |
| `DECISION_PERIOD_TICKS` | `2` | 每 2 拍决策一次，即 40 ms / 25 Hz；其余拍重复上次动作 |
| `BASE_FEATURE_DIM` | `50` | 当前 `WorldState` 瞬时特征 |
| `MEMORY_FEATURE_DIM` | `14` | 显式情景记忆特征 |
| `FEATURE_DIM` | `64` | `50 + 14` |
| `NUM_MODES` | `4` | 中层动作模式数 |
| `CONT_ACTION_DIM` | `4` | `[vx_norm, vy_norm, yaw_sin, yaw_cos]` |
| `FREE_DRIVE_MAX_MPS` | `2.5` | `FREE_DRIVE` 平移合速度上限（实际还受轮速上限与禁区分量护栏约束） |

动作由四个头组成，每个头只在对应模式下参与损失与执行：

| 头 | 维度 | 含义 | 被哪些模式读取 |
| --- | --- | --- | --- |
| `mode` | 4 | `FREE_DRIVE` / `SEAT_BALL` / `ORBIT_AIM` / `STOP` | 全部 |
| `cont` | 4 | `cont[0:2]` 规范系平移速度（乘 2.5 m/s，合模长 ≤ 1）；`cont[2:4]` 目标朝向 `(sin, cos)` | `FREE_DRIVE`、`ORBIT_AIM` |
| `dribble` | 2 | 关 / 盘球（执行器固定 `0.45` 功率） | `FREE_DRIVE`、`STOP` |
| `shoot` | 2 | 不踢 / 允许出脚 | `FREE_DRIVE`、`ORBIT_AIM` |

动作在**规范系**表达：永远以 `+x` 为进攻方向，执行器按 `ws.attack_direction` 翻转。`decode_action_vector()` 会把连续参数裁剪到 `[-1, 1]`、平移向量缩放到模长 1、朝向归一化为单位向量；非法输入直接抛 `ValueError`。

!!! tip "为什么每 2 拍才决策一次"
    网络在 25 Hz 输出中层动作，但执行器、安全门与伺服仍是每拍（50 Hz）闭环。这样既保留底层响应速度，又把网络推理成本压到树莓派 5 可接受的范围。

## 64 维观测的构成

`features.py` 的 `FEATURE_NAMES` 是唯一权威顺序，`encode_observation()` 按它填向量，所有位置按进攻方向镜像到「永远向 `+x` 进攻」的规范系：

| 下标 | 组 | 维度 | 说明 |
| --- | --- | --- | --- |
| 0–8 | 自身位姿与速度 | 9 | `pose_valid` / `pose_is_vision` / `pose_dead`、场地 x/y、`cos/sin yaw`、自身 vx/vy |
| 9–19 | 球观测与动态 | 11 | 可见、持球、机体系球位与距离/方位、场地球位、球速 |
| 20–25 | 球门观测 | 6 | 敌门/己门可见性、方位、距离 |
| 26–31 | 最近 2 个对手 | 6 | 机体系位置与有效位 |
| 32–37 | 队友状态 | 6 | 在线、场地位置、是否持球/追球、距离 |
| 38–42 | 视觉边线 | 5 | 前/左/后/右四向墙距有效性与数值 |
| 43–44 | 控制上下文 | 2 | `can_move`、`role_is_attack` |
| 45–49 | 队友看到的球与意图 | 5 | 队友球位、`SHOOTING` / `PINNED_PRESS` 意图位 |
| 50–63 | 显式情景记忆 | 14 | 丢球记忆、出现率、敌门记忆、持球/卡死/射门冷却 |

14 维记忆字段直接来自 `MemorySnapshot`：球是否记得、末次机体系/场地球位、球龄、1 秒出现率、敌门方位与年龄、持球时长、卡死时长、距上次射门时间。所有值都做归一化或裁剪，网络不做额外预处理——`obs_mean` / `obs_std` 随 `.npz` 一起下发，**每帧单独归一化**后再拼接。

!!! warning "不要把网络自己的输出喂回观测"
    合同 `4.1.0` 明确删除了「上一拍动作、模式驻留/切换」这类记忆。原因写在 `README.md`：专家标签几乎等于上一拍动作，网络会学成「照抄上一拍」，闭环里一次偏快就会一直偏快（VNext 冒烟 3 实测）。运动历史由帧堆叠与自身速度特征提供。

帧堆叠由 `FrameStackBuffer` 完成：`history_len = 4`，旧→新拼接，放行重置后的第一帧会填满 4 份。当前实现**没有 GRU**；`mlp/README.md` 原文即「没有 GRU」。

## 网络结构与推理

`.npz` 权重包与训练侧 `Actor` 同构，推理全程只用 `numpy`：

```text
x_t = (obs_t - mean) / std                       # 每帧归一化
X   = FrameStackBuffer(4).push(x_t)              # 旧 -> 新拼接
h   = W_in @ X + b_in                            # 输入层
h   = h + W2 @ SiLU(W1 @ LN(h) + b1) + b2        # num_blocks 个预归一化残差块
h   = LN_out(h)                                  # 输出 LayerNorm
mode_logits / tanh(cont) / dribble_logits / shoot_logits = 各头线性层
```

| 环节 | 实现位置 | 行为 |
| --- | --- | --- |
| 加载与校验 | `inference.py: load_npz_policy` | 校验 `contract_version`、`feature_dim`、`architecture="frame_stack_resmlp"`；不符直接抛错 |
| 推理 | `inference.py: NumpyMLPPolicy.forward_raw` | `tanh` 连续头、`argmax` 离散头，确定性输出 |
| 导出 | `inference.py: save_npz_policy` | 写 `meta_json`、输入/输出层、残差块、四个头与归一化参数 |
| 结构对齐 | `src/tests/test_mlp_high_level.py` | 用 PyTorch 前向对照，最大差要求 < 1e-4（无 `torch` 时该用例 `importorskip` 跳过） |

## 动作执行与安全门

`HighLevelSkillExecutor.execute()` 在每一拍先过三道安全门，再按模式派遣：

| 安全门 | 条件 | 行为 |
| --- | --- | --- |
| 裁判门 | `not ws.can_move` | `chassis.stop()` + 关盘球，返回 `no_permission` |
| 禁区门 | 位姿有效时每拍调用 `navigation.RestrictedArea()` | 该调用本身会执行主动脱困；返回 `False`（恢复中/定位无效）时本拍返回 `restricted_recovery`，不执行模型动作 |
| 位姿门 | 位姿无效/过期或 `PureVisionMode` | 除 `STOP` 外全部走 `pure_vision` 链路 |

| 模式 | 执行体 | 关键约束 |
| --- | --- | --- |
| `FREE_DRIVE` | 只发 `chassis.RobotMoveVector` | `wz = clip(3 × 朝向误差, ±180 °/s)`；禁区/边界由底盘速度护栏 `constrain_robot_velocity` 只限法向分量 |
| `SEAT_BALL` | `LockBallSlip` | 直线吃球路径落进保护带时，先绕到可吃且最朝对方门的方向，再直线吃球 |
| `ORBIT_AIM` | `lsh_attack.LshAttack.orbit_aim_step` | 粗转/细瞄、绕球、空间不足时的卷/角处理、持球超时出脚；`shoot` 时按 `ORBIT_KICK_LEAD_S` 提前出脚（容差 2.5°） |
| `STOP` | 停车 + 可选盘球 | 仍受裁判门与禁区门约束 |

`FREE_DRIVE` 出脚条件：`shoot` 为真、球已坐稳或在嘴前、且车头朝对方半场 ±80° 内（`KICK_FACING_COS`）。出脚最小间隔 `0.20 s`。执行报告 `ExecutionReport(branch, kicked, commanded_motion)` 会回灌给记忆，用于射门冷却与卡死判定。

队友意图不占动作头，由持球与模式派生（`team_link.derive_intent`）：

| 状态 | 意图字节 |
| --- | --- |
| 持球且顶牛（`attack.pressed`） | `PINNED_PRESS` |
| 持球且 `ORBIT_AIM` | `SHOOTING` |
| 其他 | 无意图 |

## 情景记忆 `EpisodicMemory`

第一层记忆是**零参数、训练与车端完全相同的确定性状态机**，每拍 `update(ws, kicked=…, commanded_motion=…)` 返回冻结的 `MemorySnapshot`：

| 记忆项 | 规则（源码常量） |
| --- | --- |
| 球丢失外推 | 末次读数保留 `3.0 s`；丢失后 `0.5 s` 内按末速度阻尼线性外推（`damp = 1 - 0.5 × age/0.5`） |
| 球出现率 | 1 秒窗口指数平滑，权重 `dt / 1.0` |
| 敌门记忆 | 按位姿方位区分敌门，缓存机体系方位 `2.0 s`；不看颜色 |
| 持球判定 | 嘴前窗口 `0 < x ≤ CatchVal + 0.7 cm`、`|y - catch_y| ≤ 3.5 cm`；已持球放宽到 `+2.4 cm`；连续 `0.1 s` 确认；踢完 `1.0 s` 或球离开嘴前才重新武装 |
| 卡死/顶牛 | 下发了运动且 `can_move`，但位姿位移不足 `3.0 cm` 就累计，上限 `10 s` |
| 射门冷却 | `time_since_kick_s` 上限 `1.5 s`，供特征与出脚判断使用 |

放行边沿（`ws.can_move` 从假变真）会同时做四件事：`memory.reset()`、`executor.reset()`、`policy.reset_memory()`、记录开球朝向。这保证上一回合的球记忆和帧栈不会污染新回合。

!!! note "关于「技能驻留」与「持球断帧桥接」"
    旧版 README 描述的记忆里有「技能切换驻留」和「持球断帧桥接」。当前 `memory.py` 的 4.1.0 实现里既没有技能驻留字段，也没有用历史球位桥接持球判定；持球只认当前嘴前窗口，短时丢失只做外推。需要站方对照旧版本文档复核这一差异。

## 训练、导出与上机

训练与导出的主流程不在 Software 仓库：`.npz` 由训练侧（VNext / 训练仓库的 `training/rlpd.py::Actor`）导出，Software 只负责加载与执行。可确认的接入事实：

| 环节 | 事实 |
| --- | --- |
| 权重默认路径 | `<repo>/src/ReasonData/data/mlp_policy.npz`（当前仓库未提交权重文件，需自行放入） |
| 环境变量 | `XEL_MLP_MODEL=/path/to/model.npz` 覆盖默认路径 |
| 加载失败 | 文件缺失、版本不符、结构不符都直接抛异常，策略**不启动** |
| 回退策略 | 源码中没有 `RuleFallbackPolicy`；备用方案是单独运行 `Lsh-Macau.py` |
| 运行入口 | `cd src && python MLPStrategy.py`（需先激活项目 venv） |

!!! warning "没有规则兜底"
    `README.md` §5 说「未提供权重时自动回退至 `RuleFallbackPolicy`」，但当前 `src/mlp/` 与 `MLPStrategy.py` 中不存在该类，加载失败就是启动失败。赛前必须确认目标机上权重文件存在且合同版本一致，否则上层看到的只是「策略没起来」。

上机时 `MLPStrategy.step()` 的每拍顺序固定：读 `WorldState` → 更新记忆 → 派生并发送队友帧 → 决策拍编码观测并调用 `policy.predict()` → `executor.execute()` → 写 `trace.observe("mlp", [...])`。`trace` 只记录模式、分支、是否踢球、球龄和卡死时长五个量，便于在策略运行档案里按拍对账。

训练数据来自 Unity 模拟器这一说法，本页只能追溯到团队日志：`2026-09-07` 技术总览里的课程学习 / PPO 一节描述了 Unity 模拟器上的训练环境，而 `mlp/README.md` 只写「VNext 训练侧」。**具体训练命令、数据规模和奖励定义请以训练仓库文档为准，本页不展开。**

## 验证

`README.md` §5 记录的回归集合（提交时结果，重跑以本机为准）：

| 测试 | 覆盖 |
| --- | --- |
| `src/tests/test_mlp_high_level.py` | 契约常量、特征维度、记忆状态机、执行器安全门、`.npz` 存取与 PyTorch 前向对齐 |
| `src/tests/test_mlp_team_link.py` | 队友帧收发与意图派生 |
| `src/tests/test_architecture_layers.py` | `mlp` 的层级归属与依赖方向 |
| `src/tests/test_skills_layer.py` | 技能契约；`-k "not fresh_interpreter"` 时 24 passed |

README §5 给出的合计结果是 `128 passed, 2 skipped`（含架构、WorldState、纯视觉、Lsh-Macau 等文件），单独技能层 `24 passed, 1 deselected`。这些数字来自该分支提交时的记录，**本页没有在本机重跑**；复现命令见「测试与验收」。

## 版本口径差异与待验证

| 项目 | `README.md` §5（合同 3.1.0） | 当前源码（合同 4.1.0） |
| --- | --- | --- |
| 观测维度 | 64 维 = 48 瞬时 + 16 情景记忆 | 64 维 = 50 瞬时 + 14 情景记忆 |
| 动作空间 | 8 个高层离散技能 | 4 个模式（`FREE_DRIVE` / `SEAT_BALL` / `ORBIT_AIM` / `STOP`） |
| 连续参数 | 6 维归一化参数 | 4 维（平移 2 + 朝向 2） |
| 隐状态 | GRU 或 FrameStack | 只有 `FrameStackBuffer(4)`，无 GRU |
| 模型缺失 | 回退 `RuleFallbackPolicy` | 抛错、不启动 |
| 决策周期 | 未写 | 20 ms 控制、40 ms 决策 |

另外两条容易混读的边界：

- `docs/team/software_mlp_dm2325_architecture_2026.md` 描述的是 2026-07 的 MLP V2（49 维 `FeatureSpec`、30 ms 控制周期），不是当前合同。
- `v9.0.0-rc.1` 架构预发布来自 `refactor/pi5-jetson-architecture` 分支，其 CHANGELOG 写明移除了 `src/mlp/` 与 `MLPStrategy.py`；当前工作树包含 `src/mlp/`，不要把两条分支的结论互相套用。

**待验证**：训练侧导出脚本与 `save_npz_policy` 的字段是否逐项对齐、真机上 25 Hz 决策的实际耗时与内存占用。这些需要在训练仓库/目标机上复核，不能从本仓库单测推出。

## 延伸阅读

- [架构总览](../architecture.md)：五层 DAG 与组合根。
- [策略与运行时](strategy.md)：`Lsh-Macau` 与 MLP 的关系、运行时装配。
- [技能层](skills.md)：`HighLevelSkillExecutor` 调用的 `SkillAssembly` 接口。
- [调试与排障](../debugging.md)：怎么用策略运行档案查「模式选错/动作没执行」。
- [测试与验收](../testing.md)：MLP 相关测试的完整命令。
- 团队日志：[2026-09 技术大更新总览](../../team/log/2026-09-07_主要技术大更新总览.md)（训练环境与架构边界背景）。
