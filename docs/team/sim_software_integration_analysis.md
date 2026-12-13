# Software × 模拟器联调问题分析（2026-07-07）

> 本文回答三个问题：
> 1. 为什么 Unity 模拟器和 Software 配合不好——是逻辑问题还是物理问题？
> 2. Software 代码本身有什么健康问题？
> 3. 为什么 AI agent 总想往代码库里加一堆类和复杂数据结构？
>
> 分析方法：三个独立的深度代码审计（接口协议审计 / Unity 物理保真度审计 / Software 代码健康审计），关键结论已人工复核源码确认。所有 `文件:行号` 均以 2026-07-07 的工作区为准。

---

## TL;DR

**模拟器配合不好，主因是一个逻辑（语义）bug，不是物理问题，也不是通信问题。**

- ✅ UDP 协议、字节序、端口、单位换算（m/s、rad/s）、坐标系手性、轮速混控逆解——全部核对过，**是对的**。以后调试不要再怀疑这些。
- ❌ **确诊 bug（V1）**：模拟器一旦判定"抱球"，就停止上报球坐标、改发 `[0xDDD,0xDDD]` 哨兵；而 `XeleratorVision` 会把这个哨兵抹成 `[0,0]`，`RobotBallPos()` 再把 `[0,0]` 判成 `BALL_NOT_FOUND`。**结果：机器人抓到球的一瞬间，策略认为球丢了**——于是放弃持球、重新找球，表现为绕球打转、抱球状态闪烁。这能解释绝大部分"模拟器里策略不对劲"。
- ⚠️ 物理保真度确实有差距（吸球太"粘"、旋转无惯性、球滚动衰减模型不对），但这些影响的是"仿真调好的参数搬到真机是否成立"，不是"模拟器里策略根本跑不对"。先修 V1，再谈物理。

**AI agent 爱加类，是你的代码在"邀请"它这么做**，主要四个信号源：魔法哨兵值当公共 API、`AGENT_PROMPT.md` 内容过期且教错方法名、巨型杂物模块、以及库里已有的重抽象（125 个类、31 个 dataclass）让 agent 误以为"这个项目的风格就是加类"。修法很轻量，见第三部分。

---

## 第一部分：模拟器 × Software 到底哪里坏了

### 1.1 确诊核心 bug：抱球被当成丢球（V1，已人工复核）

**真机链路**（正确的语义）：
- `Vision.py` 的 `GetBallPos()` 只返回 `[0,0]`（没球）或真实坐标 `[x,y]` cm（`Software/src/vision_utils/Vision.py:747-752`），**从不发哨兵**。
- "抱球"由 `RobotBallPos()` 自己推断：球坐标落在 CatchVal 窗口（前方 8.5cm）内即判 `BALL_HELD`（`Software/src/LunaPre/positions.py:378-387`，`CatchVal` 见 `src/ReasonData/config.py:93`）。

**模拟器链路**（坏在这里）：
1. Unity 吸球器判定持球 → `XeleratorSimBits.GetBallPos()` 短路返回 `[0xDDD,0xDDD]`，**不再返回真实近距坐标**（`Software/src/utils/XeleratorSimBits.py:686-702`）。
2. `XeleratorVision._normalize_ball_pos()` 明确把 `0xFFF` 和 `0xDDD` 都抹成 `[0,0]`（`Software/src/vision_utils/XeleratorVision.py:279-306`，注释写着"vision 层不拥有策略哨兵"）。
3. `positions.RobotBallPos()` 把 `[0,0]` 映射为 `BALL_NOT_FOUND`（`Software/src/LunaPre/positions.py:371-374`）→ `BallState()` 返回 `"lost"`。

**净效果**：`HasBall=true` 的瞬间，策略眼里球消失了。追球 → 抓到 → "球没了" → 松开重找 → 又抓到……这正是绕球外旋 / 抱球射门永远触发不了的根源。Unity 侧的 `HasBall`、Python 侧的 `_infer_has_ball_from_relative`（`XeleratorSimBits.py:593-609`）、`Bits.HasBall()` 三个持球信号**没有一个能到达策略层**。

**修复方向（保持真机语义为准）**：`XeleratorSimBits.GetBallPos()` 在持球时返回真实相对坐标（≈ `[8.5, 0]` 附近），让 `RobotBallPos()` 的 CatchVal 窗口自己判抱球——和真机走同一条推断路径。不要反过来改 vision 层去透传 `0xDDD`，那会让 SIM 和真机语义再次分叉。

### 1.2 排除项：这些都核对过是对的，别再浪费时间怀疑

| 项目 | 结论 | 关键位置 |
| --- | --- | --- |
| 包格式/字节序/长度 | Python `<BBHBBH9f`=44B 与 C# `CommandPacket` 完全一致；Status 32B 一致；扩展段偏移一致 | `XeleratorSimBits.py:178-179`；`Assets/Scripts/XelProtocol.cs:28-63` |
| 端口 | 20001 命令 / 20002 状态 / 每机 +10 步进，一致 | `XeleratorSimBits.py:80-81`；`XelUdpBridge.cs:14` |
| 单位 | 轮速 RPM → m/s、deg/s → rad/s 的换算系数互为精确逆运算，线上传输是 SI 单位 | `LunaPre/motion/chassis.py:104-183`；`XeleratorSimBits.py:50-51,512-516` |
| 坐标系/手性 | Unity 左手系已通过两个取反开关正确转换：+wz=CCW、+vy=左，端到端验证过 | `XeleratorRobotController.cs:141,144,1660,2457-2459` |
| 轮速混控逆解 | 默认 `XEL_TWIST_FROM_WHEELS=1` 下，`SetWheelSpeed` 逆解回 twist 在默认 Ports 映射下代数精确 | `XeleratorSimBits.py:500-517`；`chassis.py:120-183` |
| 线程纪律 | Unity 侧 UDP 收包线程不碰 Unity API，命令在 FixedUpdate 应用，正确 | `XelUdpBridge.cs:119-162,200` |

### 1.3 次级风险（现在没炸，但随时可能炸）

1. **成对取反开关**：`invertYawSignForSoftware` 和 `invertWzCmdForUnity` 必须**同时**为 true（`XeleratorRobotController.cs:141,144`）。README_XEL_UDP.md 还怂恿"关掉一个做对比测试"——只关一个，所有 `FieldTurn`/`FieldMoveVector` 立刻反向发散。如果你调过这两个开关，这是第二嫌疑人。
2. **Ports 重映射的隐雷**：`SetWheelSpeed` 的逆解硬编码假设送达顺序是 `LF,LB,RF,RB`（`XeleratorSimBits.py:507-516`）。一旦 `config.json` 的 `Ports` 改成别的接线（真机换线很常见），SIM 里 **vy（横移）会静默变成 0**，平移旋转却正常——极难排查。需要加一个启动时校验。
3. **Yaw 零点标定**：`GetYaw()` 的零点取决于 Unity 场景初始朝向 + `XEL_YAW_OFFSET_DEG`（`XeleratorSimBits.py:479-495`），没人保证它和真机场地 yaw=0 基准一致。offset 错 45°/90° 的表现是"跑到旋转过的错误位置"。
4. **状态回传绑在渲染帧率上**：状态包在 `Update` 里每 3 帧发一次（`XelUdpBridge.cs:227-257`），相机流一卡、渲染 FPS 一掉，Python 看到的位姿反馈率和延迟就抖。应移到 `FixedUpdate` 按仿真时间发。

### 1.4 物理保真度差距（按 sim→real 迁移风险排序）

场景注意：`SampleScene.unity` 是用**旧版控制器**存的，`useWheelForceDrive`、`ballMass` 等新字段没序列化进场景，全靠代码默认值兜底（`XeleratorRobotController.cs:50` 等）。当前生效路径：力伺服平移 + 运动学旋转。

1. **吸球器太"粘"（默认 Assist 模式）**：虚拟弹簧以最高 90 m/s² 把球拉向前方 8.5cm（`XeleratorRobotController.cs:215,245,2064-2108`）——急转、对抗几乎不掉球，真机的后旋辊轴根本做不到。仿真里调出来的持球策略真机必翻车。**代码里已经有更真实的 `ContactRealistic` 模式（`:2110-2176`，带滑移丢球），把它设为默认即可。**
2. **旋转是运动学的**：每 tick `MoveRotation` + `angularVelocity=0`（`:1633-1636`）——转向无惯性、无打滑、碰撞推不动朝向。原地转身和对抗中的朝向行为不会迁移。
3. **自由球滚动衰减模型不对**：只有速度比例阻尼 `drag=0.35`，地毯式恒定减速的滚阻默认为 0（`:173,185`），真实模型在 `XelTrainingEnv.cs:591-618` 里但该组件**不在 SampleScene 里**。踢球距离和松球停点预测都会偏。
4. **无轮子打滑/全向轮侧辊模型**：底盘速度是轮速的精确逆运动学（`:1514-1516`）；好在有电机扭矩+摩擦力上限（约 2.9 m/s²，`:1487-1490`），加速包络不算离谱。
5. **踢球是瞬时定速**：`VelocityChange` 固定 ~6 m/s，与球质量、触点、蓄能无关（`:2178-2199`）。速度量级合理，动力学不真。
6. **场景依赖隐形默认值**：见上面场景注意——下次改代码默认值，场景行为会静默改变。应重新保存场景、把关键字段显式序列化。
7. **相机流开销**：`ReadPixels`+`EncodeToJPG` 在主线程逐帧分配（`XelCameraStream.cs:234-273`），4 机 × 4 相机时会压低渲染帧率，进而恶化第 1.3-4 条的状态抖动。

做得好的地方（保持住）：线程纪律干净、球的质量/尺寸/弹性设置真实（50g、不反弹）、多机器人簿记严谨（per-port 隔离、共享球配置去重、自由球单一 authority）、遮挡用 `Physics.Linecast` 做了视线判定。

---

## 第二部分：Software 代码健康问题（按重要性排序）

规模：`src/` 下 80 个 `.py`，约 2.5 万行。目标平台是 Jetson 等嵌入式，30Hz 控制环，**快和简单比什么都重要**——以下问题都按这个标准评判。

### P1 · 库里已经存在的过度抽象（你担心的事，其实已经发生了）

一条 `chassis.FieldMoveVector()` 到 UDP 出线，要经过 **7 跳、4 层对象**：
`_RuntimeObjectProxy`（懒加载代理，`LunaPre/__init__.py:60-140`）→ `RecordingCar` 包装（`runtime.py:56-64`）→ `Car.FieldMoveVector` → `Car.RobotMoveVector` + `MotionBackend` 滤波/混控/限幅（`motion_backend.py:68-161`）→ `Car.SetMotor` → 录制侧信道（`recording_chassis.py:31`）→ 注入的 Bits callable → 独立 TX 线程打包发送（`XeleratorSimBits.py:962-992`）。

具体点名：
- **录制三件套**（`position_recorder.py` / `motion_recorder.py` / `recording_chassis.py`）：默认永远套上，不录制也付代价。
- **`_RuntimeObjectProxy`**：一整个自定义代理类，只为让 `from LunaPre import *` 继续工作。
- **`mlp/contracts.py`（776 行）**：`*V1` 版本化 dataclass + `from_dict/from_json` 序列化仪式——企业级合约层长在实时机器人库里。
- **6 套并行视觉后端共 3641 行**（Vision/Xelerator/Hybrid/Luna/Tuna/Arisu），runtime 只接了其中一两个，其余是半死代码。

### P2 · 过期文档在持续喂错 AI 和新人

- `AGENT_PROMPT.md:26-56` 描述的是**已不存在**的扁平结构（`src/LunaPre.py`、`src/chassis.py`、`src/Sensor.py`、`src/exec.py`）。
- `AGENT_PROMPT.md:73,231` 教 agent 调用 `FieldRobotPos()`——**这个方法不存在**，真名是 `FieldRobotPose()`（`positions.py:448`）。agent 照着写必出错。
- `README_DETAILED.md` 被 3 处引用，**文件不存在**。
- `XelProtocol.cs:6` 说要对齐 `XeleratorBits.py`（实为 `XeleratorSimBits.py`）；README_XEL_UDP.md 写的路径 `Software/utils/` 实为 `Software/src/utils/`。

### P3 · 仓库/环境卫生

- **两个 venv 全是坏的**：`venv/` 和 `env/` 都链接到不存在的 `/Users/turing/.pyenv/...`——`STRUCTURE.md` 里写的测试命令 `../venv/bin/python3 -m pytest` 在这台机器上根本跑不起来。**当前没有任何可用的测试环境。**
- `Records/` 已被 git 跟踪却又写在 `.gitignore:233`；`logs/` 里跟踪着 `.pt` 模型权重和 tfevents；`log/` 与 `logs/` 两个目录并存职责不清。
- `src/ReasonData/data/` 里混着 43 个运行日志和 `config.json`——**日志正往配置目录里刷**（每次运行一个时间戳文件）。
- `tmp_strategy_backshot_check/`、根目录 `Software.zip`（400MB）、满地 `__pycache__`。

### P4 · 热路径性能小病

- `Hyperion.py` 的 `activate_func` 每次调用算 sigmoid/tanh/relu **及其导数**却只用一个返回值（`Hyperion.py:8-18`）；`UplaneScore` 里有 `print(w)`，每 tick 触发。`src/` 共 247 处 `print(`。
- `XeleratorSimBits._tx_loop` 以 2ms 粒度自旋轮询（`:962-968`）。
- 命令路径每 tick 新建多个 4 元素列表（`chassis.py:121-183`）——单看没事，乘上代理+录制包装的每 tick 开销就不精致了。

### P5 · 测试

现有 8 个测试文件设计得不错（不碰硬件即可跑），但只覆盖几何/策略逻辑；`MotionBackend` 的混控数学、Bits 的 UDP 打包、vision 归一化**都没有测试**——而这次的 V1 bug 恰恰就藏在 vision 归一化里。一个"SIM 抱球 → BallState()=='held'"的回归测试就能拦住它。

---

## 第三部分：为什么 AI agent 总想加类？

**直接回答：不全是 agent 的毛病，你的代码里有四个强信号在触发它的"补类型"反射。**

1. **魔法哨兵当公共 API（头号诱因）**。`RobotBallPos()` 返回的列表有时是坐标、有时是 `[0xFFF,0xFFF]`/`[0xDDD,0xDDD]` 状态标志。"一个 list 语义超载"在 LLM 训练分布里最标准的答案就是"建一个 `BallState` 枚举/dataclass"。讽刺的是解法早就有了——`strategy_tools.py:7-9` 定义了 `BALL_NOT_FOUND/BALL_HELD` 常量，`positions.py:392` 的 `BallState()` 返回 `"lost"/"held"/"free"`——但全库还有 **60 处裸写十六进制哨兵**（14 个文件），`AGENT_PROMPT.md` 的所有示例代码也在教裸哨兵。
2. **`AGENT_PROMPT.md` 过期且教错方法名**（见 P2）。agent 拿到错误地图，第一反应是"这项目结构混乱，我来重新组织"。
3. **巨型杂物模块**：`control_panel.py` 2205 行、`positions.py` 939 行 40+ 方法的 god-object、`BasicFuc.py`（名字就是"杂物抽屉"，还拼错了 Func）。agent 看到无主代码堆就想"提取类来收纳"。
4. **库里已有的重抽象在"言传身教"**：125 个类、31 个 dataclass、9 个枚举、`contracts.py` 的 V1 版本化合约。agent 先读到这些，推断"这个项目的 house style 就是版本化 dataclass"，然后照搬到你不想要的地方。

**轻量修法（一个新类都不用加）：**

1. 把 60 处裸哨兵机械替换为 `strategy_tools` 里的常量；文档里推 `BallState()` 字符串接口，不再展示十六进制。
2. 在 `AGENT_PROMPT.md`（以及给 Claude Code 用的 `CLAUDE.md`）顶部加一段**明文军规**：

   ```markdown
   ## 军规（AI 必读）
   - 本代码跑在 Jetson 上的 30Hz 实时控制环里。速度 > 优雅。
   - 禁止新增类、dataclass、枚举、抽象层、接口。优先模块级函数。
   - 球状态判断只用 strategy_tools 的 BALL_NOT_FOUND / BALL_HELD 常量或 BallState()。
   - 禁止在控制环内做每帧分配、print、日志字符串拼接。
   - 改动最小化：能改 3 行不改 30 行，能不加文件就不加文件。
   ```

   agent 对明文约束的服从度远高于让它自己"猜"你要极简。
3. 修正 P2 的全部过期引用（这是每次对话都在发生的持续伤害）。
4. `BasicFuc.py` 改名成诚实的名字（如 `helpers.py`），`control_panel.py` / `positions.py` 按**函数组**拆文件（拆模块，不是建类）。

---

## 第四部分：可直接投喂其他 agent 的修复 Prompt

> 使用建议：每个 prompt 开一个独立会话/独立 agent，按 P0 → P2 顺序做。每个 prompt 已含"军规"，防止 agent 顺手加类。

### Prompt 1（P0，最优先）：修复"抱球被当丢球"

```text
Fix a confirmed semantics bug in /Users/davinci/Documents/GitHub/Xelerators/Software that breaks all ball-carrying behavior in the Unity simulator.

Bug chain (verified):
1. src/utils/XeleratorSimBits.py:686-702 — GetBallPos() returns the sentinel [0xDDD,0xDDD] as soon as Unity reports has_ball (also via _infer_has_ball_from_relative at :593-609), instead of the real relative ball coordinates.
2. src/vision_utils/XeleratorVision.py:279-306 — _normalize_ball_pos() flattens both 0xFFF and 0xDDD sentinels to [0,0] by design.
3. src/LunaPre/positions.py:368-390 — RobotBallPos() maps [0,0] to BALL_NOT_FOUND.
Net effect: the moment the sim robot captures the ball, every strategy sees "ball lost" and aborts the carry (robot orbits the ball, never shoots).

The real robot's semantics are the reference: Vision.py never emits sentinels; "held" is derived by RobotBallPos() from the ball sitting inside the CatchVal window (cfg.Motion.CatchVal = [8.5, 0] cm, tolerance from cfg.Motion.ErrorRange).

Required fix (keep it surgical, do NOT restructure):
- In XeleratorSimBits.GetBallPos(), when the robot holds the ball, return the real relative coordinates from the ball extension (they should be near [8.5, 0]); if the extension is missing while has_ball is true, synthesize [catch_x, catch_y] from cfg.Motion.CatchVal. Remove/bypass the 0xDDD short-circuits (:687-688, :693, :699) so the CatchVal window in RobotBallPos() decides "held" exactly like on the real robot.
- Do NOT change XeleratorVision or positions.py semantics — real-robot path must stay untouched.
- Make sure the noisy-observation wrapper (_apply_noisy_ball_observation) does NOT add noise while holding, otherwise held-state will flicker at the window edge. Either skip noise when has_ball, or clamp the held observation to the CatchVal point.
- Add a regression test in src/tests/ (pytest, pythonpath=src per pytest.ini) that fakes a Bits status with has_ball=true and asserts UnitedPosition-style RobotBallPos() returns BALL_HELD and BallState() == "held", plus a case with ball at [8.5,0] coords. No hardware, no sockets — monkeypatch the status like existing tests in src/tests/test_xelerator_sim_bits.py do.

House rules: this is a 30 Hz embedded control loop. Do not add classes, dataclasses, enums, or abstraction layers. Use existing constants BALL_NOT_FOUND/BALL_HELD from src/LunaPre/strategy_tools.py. Keep the diff minimal. Note: the repo venvs are broken; use any working python3 with pytest, or state clearly if you couldn't run tests.
```

### Prompt 2（P0）：重写 AGENT_PROMPT.md + 修正过期文档 + 加军规

```text
In /Users/davinci/Documents/GitHub/Xelerators/Software, the AI-assistant documentation is stale and actively teaches agents wrong facts. Fix documentation only — zero code changes.

Confirmed problems:
1. AGENT_PROMPT.md:26-56 documents a flat layout (src/LunaPre.py, src/chassis.py, src/Sensor.py, src/Vision.py, src/exec.py) that no longer exists. Real structure is in STRUCTURE.md (src/LunaPre/ package with runtime.py/positions.py/motion/, src/vision_utils/, src/utils/). exec.py does not exist but README.md:68 and AGENT_PROMPT.md reference it.
2. AGENT_PROMPT.md:73,231 tell agents to call FieldRobotPos() — the real method is FieldRobotPose() (src/LunaPre/positions.py:448). Verify every API name in AGENT_PROMPT.md against the actual code before writing it.
3. README_DETAILED.md is referenced from AGENT_PROMPT.md:357, README.md:132, GETTING_STARTED.md:399,407 but does not exist. Remove or redirect these references.
4. All code samples in AGENT_PROMPT.md compare against raw hex sentinels [0xFFF,0xFFF]/[0xDDD,0xDDD]. Rewrite samples to use BALL_NOT_FOUND/BALL_HELD from src/LunaPre/strategy_tools.py:7-9, and prefer UnitedPosition.BallState() which returns "lost"/"held"/"free" (positions.py:392).
5. Add a prominent "House Rules for AI" section at the top of AGENT_PROMPT.md (and create a CLAUDE.md in Software/ with the same rules): this codebase runs a 30 Hz control loop on Jetson; do NOT add classes/dataclasses/enums/abstraction layers; prefer module-level functions; no per-frame allocations or prints in loops; minimal diffs; use the existing sentinel constants.
6. Also fix: SoccerSimulatorForXels/Assets/Scripts/XelProtocol.cs:6 comment says "XeleratorBits.py" (actual: XeleratorSimBits.py); README_XEL_UDP.md:8 path "Software/utils/" (actual: Software/src/utils/).

Cross-check every file path and function name you write by reading the actual source. Keep the document in Chinese to match the existing style.
```

### Prompt 3（P1）：模拟器物理保真度

```text
Improve physics fidelity of the Unity simulator at /Users/davinci/Documents/GitHub/Xelerators/SoccerSimulatorForXels so behavior transfers better to real RoboCup Junior robots. Unity 2022.3, main scripts in Assets/Scripts/.

Ranked fixes (do them in this order, each independently testable):
1. Dribbler: default mode "Assist" (XeleratorRobotController.cs:215) is a virtual spring up to 90 m/s^2 (dribbleMaxAcceleration, :245, applied :2064-2108) that glues the ball — unrealistically sticky. A realistic mode already exists: DribbleContactRealisticTick (:2110-2176) with slip/release. Make ContactRealistic the default and tune its capture/release so a robot turning in place at moderate speed keeps the ball but loses it on sharp turns/collisions.
2. Free-ball rolling resistance: a loose ball only decays via Rigidbody drag=0.35 (velocity-proportional — wrong shape for carpet). freeBallRollingResistance defaults to 0 (:173). The correct constant-deceleration model exists in XelTrainingEnv.ApplyBallRollingResistance (XelTrainingEnv.cs:591-618, resistance ~9.5) but XelTrainingEnv is NOT in SampleScene. Enable a constant rolling deceleration for the free ball in the controller path (or set freeBallRollingResistance to a sensible default) and reduce linear drag accordingly.
3. Scene/default drift: SampleScene.unity was saved with an older controller — newer serialized fields (useWheelForceDrive, twistCommandUsesSiUnits, configureBallDynamics, robotMass, ballMass, dribblerPhysicsMode...) are missing from the scene and silently fall back to code defaults (e.g. XeleratorRobotController.cs:50 overrides scene's driveBodyKinematically:1 at :1096-1099). Re-save the scene so all active tuning fields are explicit, and log the resolved drive/dribble mode once at startup so the active configuration is visible.
4. Status TX timing: XelUdpBridge.cs:227-257 sends status from Update gated by (Time.frameCount % 3)==0 — feedback rate depends on render FPS. Move status send into FixedUpdate on a fixed sim-time interval (e.g. every other physics tick = 25 Hz).
5. (Optional, discuss before doing) Yaw is kinematic: MoveRotation + angularVelocity=0 every tick (:1633-1636) — no rotational inertia, contacts can't rotate the robot. If feasible, drive yaw with a torque/velocity-servo like translation, capped by the same motor torque model (:1487-1502). This is the riskiest change; keep it behind a toggle defaulting to current behavior.

Constraints: do not touch the UDP protocol or XeleratorSimBits.py contract. Keep changes minimal and behind serialized fields with sensible defaults. Test after each step with the Python smoke script (Software's xel_unity_offence_smoke.py) or manual play mode: chase→catch→turn→shoot must work, kicked ball should stop within a plausible distance (~1-2 m on carpet from a 6 m/s kick... verify against real-field experience).
```

### Prompt 4（P1）：哨兵常量清扫（防 agent 加类的釜底抽薪）

```text
In /Users/davinci/Documents/GitHub/Xelerators/Software, do a mechanical cleanup: replace all raw magic-sentinel literals with the existing named constants. NO new classes, enums, dataclasses, or modules — this is a find-and-replace-grade task with careful verification.

Canonical constants already exist in src/LunaPre/strategy_tools.py:7-9: BALL_NOT_FOUND = [0xFFF,0xFFF], BALL_HELD = [0xDDD,0xDDD], POSE_NOT_FOUND. There are ~60 raw occurrences of [0xFFF, 0xFFF] / [0xDDD, 0xDDD] (and 0xFFF/0xDDD scalar comparisons) across ~14 files including: src/Hyperion.py, src/BasicFuc.py, src/control_panel.py, src/vision_utils/Vision.py, src/vision_utils/LunaIntelligence.py, src/LunaPre/positions.py:41-42,371-374, src/LunaPre/communication.py, src/mlp/contracts.py, src/mlp/state_encoder.py, src/mlp/skill_executor.py, and tests. Find them all (grep for 0xFFF and 0xDDD, both list and scalar forms).

Rules:
- Import the constants from LunaPre.strategy_tools (watch for circular imports — vision_utils must not import LunaPre; if a module can't import strategy_tools cleanly, define module-local aliases at the top of that file referencing the same values with a comment, rather than creating a new shared module).
- Scalar comparisons like x == 0xFFF should become comparisons against the constant's elements, kept simple.
- Do not change any behavior. Do not reformat surrounding code. Do not rename functions.
- In strategy code, where a chain of sentinel comparisons feeds an if/elif state machine, prefer the existing UnitedPosition.BallState() ("lost"/"held"/"free", positions.py:392) ONLY if the change stays local and obviously equivalent; otherwise keep the constant comparison.
- Run the existing pytest suite in src/tests (pythonpath=src) if a working python3+pytest is available; the repo venvs are broken. If you can't run tests, say so explicitly.
```

### Prompt 5（P2）：仓库与环境卫生

```text
Clean up repo/environment hygiene in /Users/davinci/Documents/GitHub/Xelerators/Software (its own git repo). Confirm each item before acting; if anything looks different from described, stop and report instead of deleting.

1. Broken Python envs: ../venv and ../env both symlink to /Users/turing/.pyenv/... which doesn't exist on this machine, so STRUCTURE.md's documented test command cannot run. Create a fresh venv (python3.12 if available) at ../venv from requirements.txt (dev/desktop deps only — skip hailo/jetson files), verify `python -m pytest -q` runs in Software/, and update STRUCTURE.md if the path changes.
2. Log spam into the config directory: src/ReasonData/data/ contains config.json plus ~43 timestamped .log files (2026xx.*.log). Find the logger writing there, redirect run logs to Software/log/, and gitignore them. Do not move config.json.
3. logs/ (tracked) contains training artifacts: model_*.pt checkpoints, tfevents, pngs. Records/ is tracked but also listed in .gitignore:233 (contradiction). Propose (as a printed plan, do NOT execute git rm without listing exactly what would be removed): untrack binary artifacts, keep them on disk, unify log/ vs logs/ into one directory.
4. Delete leftover debris after confirming contents are reproducible/disposable: tmp_strategy_backshot_check/ (a stale debug dump), stray __pycache__ dirs.
5. Do NOT touch Software.zip in the parent directory or anything outside the Software repo.

Keep a summary of every change. No code refactoring in this task.
```

### Prompt 6（P2）：接口防雷加固（Ports 逆解 + yaw 零点 + 回归测试）

```text
Harden two latent traps in the Python↔Unity bridge of /Users/davinci/Documents/GitHub/Xelerators/Software. Minimal diffs, no new classes.

1. Ports-remap trap: src/utils/XeleratorSimBits.py SetWheelSpeed (:500-517) reconstructs a twist from wheel RPMs hard-coding the delivery order (w1=LF, w2=LB, w3=RF, w4=RB), which is only correct under the default Ports mapping in src/ReasonData/config.py:57-60 ({LeftFront:1, LeftBack:2, RightBack:3, RightFront:4}). If Ports is ever rewired, lateral velocity (vy) silently reconstructs to 0 in the simulator. Add a startup check in XeleratorSimBits: read cfg.Ports, and if the mapping differs from the assumed order, either adapt the reconstruction indices from the config (preferred, it's just an index permutation) or log a loud one-time error. Add a pytest that feeds a pure-strafe wheel command through SetWheelSpeed with the default mapping and asserts the reconstructed vy is non-zero and matches the commanded value.
2. Paired inversion flags: in SoccerSimulatorForXels/Assets/Scripts/XeleratorRobotController.cs, invertYawSignForSoftware (:141) and invertWzCmdForUnity (:144) must both stay true or every field-frame rotation control loop diverges. Add a runtime warning in the controller (Debug.LogError once on startup) when exactly one of them is false, and a comment at both declarations. Also update SoccerSimulatorForXels/README_XEL_UDP.md where it suggests toggling one for comparison (~line 149-154) to warn they must be toggled together.
3. Yaw zero-reference: document (in README_XEL_UDP.md) a 30-second calibration procedure: put the robot in the scene facing the +x field direction, run Software with the SIM bit, print GetYaw(), and set XEL_YAW_OFFSET_DEG until it reads 0. Optionally add a helper snippet under Software/scripts/.
```

---

## 建议的验证顺序（修完 V1 后）

1. 启动 Unity Play + `Software` SIM 配置，跑最小追球策略（AGENT_PROMPT.md 场景 A 的逻辑）。
2. 验收标准：追上球 → `BallState()` 稳定为 `"held"`（不闪烁）→ `TurnTo_with_ball` 能完成转向 → `ShootBall()` 触发 → 球离开后状态回到 `"free"/"lost"`。
3. 再跑 `xel_unity_offence_smoke.py` 做整链路冒烟。
4. 只有第 2 步过了，再去动第 1.4 节的物理参数——否则你会把逻辑 bug 误当物理参数问题来调。

## 一句话总结

**先修"抱球=丢球"这一个 bug，模拟器大概率就"能用"了；物理差距决定的是"仿真结论可不可信"，按 1.4 的顺序逐项收紧；给 AI 立明文军规 + 修过期文档 + 清哨兵，agent 就不会再往库里塞类了。**
