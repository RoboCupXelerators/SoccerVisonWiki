# 卢高2025~2026学年第二学期高一BC信息技术调研报告

## 郑思诚：基于 Unity 足球模拟器的 MLP 策略训练实践报告

课题名称：基于 Unity 足球模拟器的 MLP 策略训练实践  
研究对象：`Software/src/mlp` 机器学习策略模块与 `SoccerSimulatorForXels` 仿真环境  
实践时间：2026年5月至2026年6月  
项目位置：`/Users/turing/Documents/GitHub/Xelerators/Software`

## 摘要

本报告围绕 Xelerators 机器人足球项目中 `Software` 目录下的 MLP 策略训练模块展开。与单纯介绍神经网络原理不同，本次实践关注的是如何把一个 MLP 策略真正接入机器人足球软件栈：从 Unity 模拟器获取观测，通过 `StateEncoder` 编码为固定维度输入，再使用行为克隆或 PPO 训练策略模型，最后通过推理模块和技能执行器将模型输出转化为机器人动作。

当前系统已经形成了比较完整的训练链路，包括部署对齐观测契约、Gym 风格仿真环境、规则教师策略、行为克隆训练、PPO 强化学习训练、闭环迭代训练和推理执行接口。模拟器验收记录显示，Unity 与 Python 的 UDP 通信、位姿回传、基础移动、转向、路径执行和球状态读取均能工作。但从结果看，当前 MLP 方案仍处于“训练基础设施打通”阶段，模型动作空间还没有完全升级为高层策略意图，仿真动力学与真实机器之间也仍有差异，需要继续通过场景重置、观测噪声、奖励设计和多智能体训练来改进。

关键词：MLP；Unity 模拟器；机器人足球；行为克隆；PPO；部署对齐观测

## 一、课题背景

机器人足球策略原本主要依赖人工编写的规则，例如“看到球就追球”“持球后朝球门推进”“接近禁区后射门”等。这类规则简单可靠，便于调试，但也有明显限制：规则越多，分支越复杂；面对遮挡、误检、敌方干扰和场地变化时，人工条件判断容易变得脆弱。

MLP 策略训练的目标不是直接取代所有底层控制，而是让模型学习“当前状态下下一步应该做什么”。在本项目中，底盘速度控制、锁球、移动到目标点、射门等动作仍由 `chassis`、`BasicFuc`、`LunaPre` 和外设接口执行；MLP 更适合承担高层策略选择和目标点生成。

真实机器人调试成本较高，主要体现在以下几个方面：

- 真实场地搭建、机器人充电和通信配置需要时间。
- 真实运动存在碰撞、出界、误踢球等风险。
- 同一个开局很难严格重复，不利于训练和对比。
- 大量采样会造成硬件磨损。

因此，使用 Unity 足球模拟器进行 MLP 训练，可以先在可重复、可控制、可记录的环境中完成策略验证，再逐步迁移到真实机器人。

## 二、研究目标

本次实践主要研究以下问题：

1. 如何从模拟器中获得和真实部署尽量一致的观测数据。
2. 如何把观测数据编码成 MLP 可以输入的固定长度向量。
3. 如何用规则教师策略采集轨迹，并进行行为克隆训练。
4. 如何使用 PPO 在模拟器中进行强化学习微调。
5. 如何把训练后的模型接入现有机器人控制栈。
6. 当前方案与真实部署之间还有哪些差距。

## 三、系统环境与目录结构

本次实践主要使用 `Software` 目录下的 Python 软件栈，配合 Unity 模拟器 `SoccerSimulatorForXels`。其中与 MLP 训练直接相关的文件如下：

| 文件 | 作用 |
|---|---|
| `Software/src/mlp/config.py` | 定义 MLP 网络结构、训练参数、场地参数和奖励参数 |
| `Software/src/mlp/contracts.py` | 定义部署观测、仿真真值、决策包和回合状态等契约 |
| `Software/src/mlp/state_encoder.py` | 将观测数据编码为 MLP 输入向量 |
| `Software/src/mlp/model.py` | 定义 Actor-Critic MLP 网络 |
| `Software/src/mlp/gym_env.py` | 将 Unity 模拟器封装为 Gym 环境 |
| `Software/src/mlp/data_collector.py` | 使用教师策略采集训练轨迹 |
| `Software/src/mlp/behavior_cloning.py` | 使用监督学习进行行为克隆 |
| `Software/src/mlp/train.py` | 使用 PPO 进行强化学习训练 |
| `Software/src/mlp/inference.py` | 加载模型并进行实时推理 |
| `Software/src/mlp/skill_executor.py` | 将高层决策包转为现有控制接口调用 |
| `Software/src/mlp/closed_loop.py` | 自动化执行采集、训练、评估的闭环流程 |
| `Software/src/teacher/rule_teacher.py` | 规则教师策略，用于行为克隆和基准对照 |

模拟器侧主要负责机器人运动、球状态、相机流、场景重置和 UDP 通信。根据项目文档，Unity 版本为 `2022.3.62f3`，Python 侧通过 UDP 与模拟器通信，常用端口包括：

| 功能 | 端口 |
|---|---|
| 机器人命令端口 | `20001` |
| 机器人状态端口 | `20002` |
| 训练环境控制端口 | `20003` |
| 场景控制端口 | `20100` |

## 四、MLP 策略链路设计

当前 MLP 地基采用两条主链路：一条给策略快速闭环，一条给训练、评估和真实视觉压力测试。

```text
轻量策略链路:
Unity / LunaPre / Vision
    -> DeployObservationV1
    -> StateEncoder(44)
    -> MLPActor
    -> DecisionPacketV1
    -> SkillExecutor
    -> 现有底盘与外设控制函数

YOLO 真实视觉链路:
Unity Camera / Real Camera
    -> YOLO / vision service
    -> visible + age + confidence
    -> DeployObservationV1
    -> StateEncoder(44)

训练真值链路:
Unity truth / reset / episode state
    -> TruthStateV1 / ResetScenarioV1 / EpisodeStatusV1
    -> reward / critic / teacher / debug
```

这个划分的核心原则是：actor 只看部署时也能得到的观测；真值、reset 和 episode 状态只服务于训练基础设施，不直接喂给模型。

### 4.1 部署对齐观测

训练 MLP 的关键不是把模拟器中的全部真值都喂给模型，而是让模型看到的输入尽量接近真实比赛中机器人能够获得的信息。项目中使用 `DeployObservationV1` 表示 actor 可见的观测，主要包含：

- 自身场地坐标：`self_x`、`self_y`、`self_yaw`
- 自身速度：`self_vx`、`self_vy`、`self_wz`
- 球的相对位置：`ball_rel_x`、`ball_rel_y`
- 球是否可见、数据年龄、检测置信度、是否持球
- 四个方向的边界距离
- 敌方机器人相对位置、可见性、年龄和置信度
- 球门、队友、裁判状态、角色和历史动作信息

这种设计可以避免模型在训练时依赖真实比赛中拿不到的模拟器真值。仿真真值仍然有价值，但应该主要用于 reward、critic、teacher 和调试，而不是直接作为 actor 输入。

### 4.2 状态编码

`StateEncoder` 将 `DeployObservationV1` 编码为固定长度向量。当前配置中 `state_dim = 44`，其组成如下：

| 类别 | 维度 | 说明 |
|---|---:|---|
| 自身位姿 | 3 | x、y、yaw |
| 自身速度 | 3 | vx、vy、wz |
| 球相对位置 | 2 | ball_rel_x、ball_rel_y |
| 持球状态 | 1 | has_ball |
| 球观测质量 | 3 | visible、age、confidence |
| 敌方机器人 | 20 | 最多 4 个，每个 rel_x、rel_y、visible、age、confidence |
| 边界距离 | 4 | 前、左、后、右 |
| 球门方向 | 2 | 指向目标球门的方向 |
| 比赛状态 | 3 | referee、penalty、role |
| 历史信息 | 3 | 上一步决策、动作年龄、卡住标记 |

编码器对位置、速度和角度进行归一化，使输入大致落在神经网络更容易学习的范围内。同时，编码器对部署对齐观测采取严格维度检查，避免字段数量变化后模型仍然静默训练。

### 4.3 网络结构

`model.py` 中定义了 Actor-Critic 结构。Actor 和 Critic 都使用多层感知机，默认隐藏层为：

```text
44 -> 128 -> 64 -> 32
```

Actor 输出分为两类：

- `legacy_action`：兼容旧训练脚本，输出 `vx`、`vy`、`wz`、`kick`、`dribble`。
- `decision_packet`：输出高层策略包，包括 6 个连续字段和 4 个离散意图头。

Critic 输出当前状态价值，用于 PPO 计算优势函数和更新策略。

新的主路线是 `DecisionPacketV1`：

```text
continuous:
  target_x, target_y, target_yaw, move_gain, decision_horizon, confidence

categorical:
  intent_id, face_mode, dribble_mode, shoot_intent
```

`DecisionPacketV1` 对应类似 `SearchBall`、`ApproachBall`、`CarryBallToPose`、`Shoot`、`AvoidWall` 等策略意图，再由 `SkillExecutor` 调用现有的 `LockBallSlip`、`Pos2Pos`、`ShootBall` 等控制函数。旧的低层动作输出仍保留，但只作为兼容路径和对照实验。

## 五、训练流程

### 5.1 模拟器连接与验收

训练前首先需要确认模拟器能够稳定与 Python 通信。`Software/Records/sim_acceptance/sim_acceptance_20260601_220413.json` 记录了一次验收结果：

| 检查项 | 结果 |
|---|---|
| 连接状态 | `ok: true` |
| 初始位姿 | `[-60.0, 40.0, 0.0]` |
| 接收状态计数 | `1433` |
| X 方向移动 | `dx_cm = 9.39` |
| Y 方向移动 | `dy_cm = 5.99` |
| 转向测试 | `dyaw_deg = 35.441` |
| 小路径测试 | `ok: true` |
| 球状态读取 | `ball_io ok: true` |

这说明模拟器已经具备基本训练条件：能回传位姿，能执行移动和转向，能读取球位置，也能完成简单路径动作。

### 5.2 行为克隆数据采集

行为克隆的思路是先让规则教师策略控制机器人，再记录“状态、动作、奖励、是否结束”等数据。`DataCollector` 每一步完成以下流程：

1. 从 `LunaPre.UnitedPosition` 获取当前观测。
2. 调用 `RuleTeacher.decide(obs)` 生成高层决策包。
3. 使用 `StateEncoder` 编码观测。
4. 将教师决策编码为训练动作。
5. 计算奖励和终止状态。
6. 通过 `SkillExecutor` 执行教师决策。
7. 将轨迹保存为 `.npz` 文件，供行为克隆训练使用。

规则教师并不直接操作硬件，而是输出 `DecisionPacketV1`。例如：

- 看不到球时，进入 `SEARCH_BALL`。
- 看到球但未持球时，进入 `APPROACH_BALL`。
- 持球时，根据射门通道选择 `CARRY_TO_POSE` 或 `SHOOT`。
- 接近边界或禁区时，进入 `AVOID_WALL`。

这样做的好处是，MLP 学到的是策略层逻辑，而不是某一次底盘速度的偶然数值。

### 5.3 行为克隆训练

`behavior_cloning.py` 使用 PyTorch 对采集到的状态和动作进行监督学习。训练数据会被分为训练集和验证集，连续动作使用 MSE 损失，离散动作使用 BCE 损失：

```text
total_loss = continuous_loss + discrete_loss
```

训练过程中会保存：

- `model_best.pt`
- `model_epoch_*.pt`
- `model_final.pt`

行为克隆的作用是给 MLP 一个比较合理的初始策略，避免强化学习一开始完全随机探索，导致机器人长时间原地乱动或频繁出界。

### 5.4 PPO 强化学习训练

`train.py` 使用 PPO 进行强化学习训练。主要流程是：

1. 在环境中收集一段 rollout。
2. 记录状态、动作、奖励、价值估计和 log probability。
3. 使用 GAE 计算优势函数。
4. 使用 PPO clip 更新策略网络。
5. 保存 checkpoint 和 TensorBoard 日志。

奖励函数主要包括：

| 奖励项 | 含义 |
|---|---|
| `reward_has_ball = 0.1` | 持球时每步奖励 |
| `reward_approach_ball = 0.01` | 接近球时奖励 |
| `reward_goal = 100.0` | 进球奖励 |
| `reward_lost_ball = -1.0` | 丢球惩罚 |
| `reward_out_of_bounds = -50.0` | 出界重罚 |
| `reward_time_penalty = -0.001` | 时间惩罚 |

这个奖励设计能引导模型追求“接近球、控球、射门、避免出界”。不过目前奖励仍然比较简化，真实比赛中还需要考虑防守、队友配合、对手阻挡、裁判状态等因素。

### 5.5 闭环训练

`closed_loop.py` 将采集、训练和评估串成一个自动化流程：

```text
数据采集 -> 行为克隆训练 -> 模型评估 -> 保存统计 -> 下一轮迭代
```

这个流程适合后续持续优化：每轮先用教师策略采样，再训练模型，最后用模拟器评估 MLP 与教师策略的差距。如果模型在某些场景中表现较差，可以把这些失败样例加入下一轮训练。

## 六、实验结果与分析

### 6.1 模拟器基础能力

验收记录显示，模拟器和 Python 侧已经可以完成基础闭环。机器人能在 X、Y 方向移动，也能按角速度转向，路径动作和球位置读取均通过。对于 MLP 训练而言，这意味着状态、动作、奖励三者已经具备最基本的数据来源。

### 6.2 仿真与真实运动差异

`Software/docs/SIMULATOR_ACCEPTANCE.md` 中记录了当前标定基线：

| 参数 | 值 |
|---|---:|
| `linearSpeedScale` | `0.26` |
| `lateralSpeedScale` | `0.167` |
| `angularSpeedScale` | `2.20` |
| `linearCommandDeadzone` | `0.064` |
| `angularCommandDeadzone` | `0.24` |

`motion_compare_latest.json` 说明仿真与真实机器在不同轴向、不同速度等级下并不完全一致。例如：

- `w` 轴 level 16 负方向的 `sim_over_real` 接近 `1.0`，说明该项较接近真实。
- `x` 轴 level 16 正方向的 `sim_over_real` 约为 `0.9775`，也较接近。
- `y` 轴 level 16 正方向的 `sim_over_real` 约为 `0.9844`，同样较接近。
- 但部分低速或反方向样本偏差较大，例如 `x` 轴 level 20 正方向达到 `2.1233`，说明仍需要进一步校准或引入随机化。

因此，模拟器可以用于训练和验证趋势，但不能直接等同于真实比赛环境。后续需要继续做动力学校准、噪声注入和 sim-to-real 验证。

### 6.3 当前训练成果定位

从代码结构看，当前成果主要是训练框架已经搭好，而不是已经得到一个可以完全替代人工策略的成熟模型。主要进展包括：

- 明确了部署对齐观测契约。
- 实现了 44 维状态编码，并加入球和敌方观测质量字段。
- 实现了 Actor-Critic MLP 网络。
- 实现了 `legacy_action` 与 `decision_packet` 两种 Actor 输出模式。
- 实现了 Gym 环境包装。
- 实现了教师策略采样和行为克隆训练。
- 实现了 PPO 训练脚本。
- 实现了 MLP 推理与现有控制栈的连接。
- 落地了 `DecisionPacketV1` 与 `SkillExecutor` 的基础连接。

这使后续训练不需要从零开始搭基础设施，可以围绕数据质量、奖励函数和动作空间继续迭代。

## 七、问题与改进方向

### 7.1 动作空间仍偏底层

当前 MLP 已经具备 `decision_packet` 输出地基，但旧训练数据和部分脚本仍会使用 `[vx, vy, wz, kick, dribble]` 兼容路径。这种输出方式可以训练，但容易让模型承担过多底盘控制细节。更合理的方式是让模型输出高层策略意图，例如“去哪里”“面向哪里”“是否运球”“是否射门”，再交给现有 PID 和技能执行器完成运动控制。

改进方向：

- 让新训练数据优先标注和学习 `DecisionPacketV1`。
- 继续让 `SkillExecutor` 统一执行 `SearchBall`、`ApproachBall`、`CarryBallToPose`、`Shoot` 等技能。
- 保留低层动作输出作为兼容路径，但不作为长期主路线。

### 7.2 Reset 协议还需要增强

训练需要大量可重复场景。当前 `TrainingEnvController` 已经支持 `RESET`、`SEED`、`STATUS` 和 `RESET_SCENARIO` 的结构化接口雏形，但 Unity 侧还需要更完整地支持：

- 设置机器人初始位姿。
- 设置球的位置、速度和自旋。
- 设置敌方和队友位置。
- 设置半场、颜色和裁判状态。
- 查询 episode id、结果、超时、出界和进球状态。

只有 reset 能精确控制，训练数据才更容易复现和对比。

### 7.3 Reward 仍较简单

当前奖励主要围绕追球、控球、进球和出界设计，适合单机器人进攻基础任务，但不足以覆盖真实比赛。后续可以加入：

- 射门角度奖励。
- 射门通道是否被敌方阻挡。
- 防守站位奖励。
- 队友支援奖励。
- 丢球后的恢复奖励。
- 重复震荡和卡墙惩罚。

### 7.4 部分可观测问题

真实机器人并不能永远看到球、敌方或球门。当前观测契约已经加入 visible、age、confidence 等字段，但模型结构仍是前馈 MLP，缺少记忆能力。后续可采用：

- 多帧观测堆叠。
- 将上一帧动作和决策加入输入。
- 在 MLP 后加入轻量 GRU。
- 对丢检、延迟和误检进行模拟器随机化。

### 7.5 仿真到真实迁移

模拟器训练最大风险是模型只适应仿真环境。当前运动对比记录已经显示不同轴向仍有偏差，因此迁移到真实机器人前需要：

- 用真实运动采样继续校准模拟器。
- 在训练时加入摩擦、延迟、速度比例和观测噪声随机化。
- 用真实机器人做小范围回放测试。
- 先让 MLP 辅助规则策略，再逐步放开控制权限。

## 八、总结

本次实践表明，`Software` 下的 MLP 策略模块已经具备从模拟器训练到推理部署的基本框架。它包括部署对齐观测、状态编码、规则教师、行为克隆、PPO 强化学习、闭环训练和技能执行器等关键组件。模拟器验收记录也说明 Python 与 Unity 之间的基础通信和动作执行已经可用。

但从工程成熟度看，当前系统仍处于训练基础设施阶段。最重要的下一步不是盲目增加训练步数，而是继续完善高层动作契约、结构化 reset、truth state、reward 设计和仿真真实差异校准。只有先把训练环境、观测接口和动作接口稳定下来，MLP 才有可能在真实机器人足球比赛中发挥作用。

一句话概括：当前 MLP 训练工作的价值在于把“规则策略经验”转化成“可训练、可评估、可迭代的策略模型”，而模拟器是完成这一过程的核心实验平台。

## 参考资料

1. RoboCupXelerators. Software 仓库. https://github.com/RoboCupXelerators/Software.git
2. Schulman, J., Wolski, F., Dhariwal, P., Radford, A., Klimov, O. Proximal Policy Optimization Algorithms. arXiv:1707.06347, 2017. https://arxiv.org/abs/1707.06347
3. Farama Foundation. Gymnasium Env API Documentation. https://gymnasium.farama.org/api/env/
4. PyTorch Team. PyTorch Documentation. https://docs.pytorch.org/docs/2.12/index.html
5. Unity Technologies. Unity User Manual 2022.3 LTS. https://docs.unity3d.com/2022.3/Documentation/Manual/UnityManual.html
6. Ross, S., Gordon, G. J., Bagnell, J. A. A Reduction of Imitation Learning and Structured Prediction to No-Regret Online Learning. arXiv:1011.0686, 2010. https://arxiv.org/abs/1011.0686
