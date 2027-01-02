# 技能层

技能层（4.Skills）是策略和底盘之间的"可复用动作库"：每个技能只关心"这一拍看到什么、
该发什么运动/外设指令"，不自己读串口、相机或裁判盒。它通过 `SkillWorld` / `SkillContext`
两个契约拿到观测与执行入口，由组合根 `LunaPre/__init__.py` 装配成同一台机器人的
`SkillAssembly`。本页讲清契约、现有技能、执行链路，以及新增一个技能的最小步骤。

## 职责与边界

| 层 | 负责 | 不负责 |
| --- | --- | --- |
| 3.Decision | 读世界状态、决定这一拍用哪个技能 | 具体追球/绕球/射门的运动学 |
| **4.Skills** | 把"追球""到点""射门窗口"变成机体系速度与外设指令 | 打开设备、读裁判盒、维护运行时时序 |
| 5.Actuation | 接力限幅、串口下发、许可校验 | 战术决策 |
| Composition | 把观测 provider、底盘/外设句柄注入技能 | 策略逻辑 |

硬约束来自 `src/tests/test_architecture_layers.py` 的 AST 门禁：`src/skills/` 只能依赖
Base 层（`utils.coordinates`、`ReasonData` 配置、`strategy_trace` 等）和注入的上下文，
**不能反向 import `LunaPre` 或硬件驱动**。唯一的例外在 `skills/__init__.py`：
实时句柄在第一次读取时才延迟导入 `LunaPre`，所以 `import skills` 本身不启动运行时。

!!! note "无硬件可测是设计目标"
    `src/skills/` 里没有 `from LunaPre import ...`，所以单元测试和离线脚本可以在笔记本上
    直接跑：给 `SkillWorld` 塞假观测、给 `SkillContext` 塞记录型运动/外设对象即可。
    `examples/07_offline_skills.py` 就是这个模式的官方示例，`test_skills_layer.py`
    还会在独立解释器里验证"每个技能模块都能在没有 LunaPre 的前提下导入"。

## 两个契约：SkillWorld 与 SkillContext

`src/skills/context.py` 只有两个 dataclass 和两个 Protocol：

```python
@dataclass(frozen=True)
class SkillWorld:                       # 只读观测
    robot_ball: Callable[[], Sequence[float]]
    ball_status: Callable[[Sequence[float]], str]
    raw_ball: Callable[[], Sequence[float] | None] = lambda: None
    ball_load: Callable[[], dict] = dict
    field_pose: Callable[[], Sequence[float] | None] = lambda: None
    ball_not_found: Callable[[], Sequence[float]] = lambda: BALL_NOT_FOUND
    ball_held: Callable[[], Sequence[float]] = lambda: BALL_HELD

@dataclass(frozen=True)
class SkillContext:                     # 观测 + 指令出口
    world: SkillWorld
    motion: Callable[[], MotionIntents]
    peripherals: Callable[[], PeripheralIntents]
    monotonic: Callable[[], float] = time.monotonic
    wall_clock: Callable[[], float] = time.time
    angle_error: Callable[[float, float], float] = angle_error_deg
```

| 契约字段 | 语义 | 组合根注入的具名 provider |
| --- | --- | --- |
| `world.robot_ball()` | 机体系球坐标，可能带 `BALL_NOT_FOUND`/`BALL_HELD` 哨兵 | `_robot_ball` → `UnitedPosition.RobotBallPos()` |
| `world.ball_status(ball)` | 同一拍的 `"lost"/"held"/"free"` | `_ball_status` → `UnitedPosition.BallStatus()` |
| `world.raw_ball()` | 未过滤的原始机体系观测 | `_raw_ball` → `UnitedPosition.ballPos` |
| `world.ball_load()` | 盘球电流受载诊断 | `_ball_load` → `UnitedPosition.BallLoadInfo()` |
| `world.field_pose()` | 场地位姿 `[x,y,yaw]` 或 `POSE_NOT_FOUND` | `_field_robot_pose` → `FieldRobotPose()` |
| `world.ball_not_found()` / `world.ball_held()` | 返回统一哨兵，离线测试可替换 | `_ball_not_found` / `_ball_held` |
| `motion()` | 运动出口（`RobotMoveVector`/`RobotMoveTwist`/`FieldMoveVector`/`stop`） | `_motion` → 全局 `chassis` |
| `peripherals()` | 外设出口（`Dribble`/`ShootBall`） | `_peripherals` → 全局 `peripheral` |

`MotionIntents` / `PeripheralIntents` 是 Protocol，技能只按方法名调用，因此测试可以塞
任何鸭子类型对象。**不要**在技能里写 `getattr(skills, "navigation")` 这类字符串分发——
门禁已经清零历史用法并禁止新增；要拿技能句柄请直接 import 具体子模块的类。

`SkillAssembly` 是"同一台机器人的一组技能"（`src/skills/assembly.py`）：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `context` / `world` | `SkillContext` / `SkillWorld` | 共享观测与出口 |
| `lockball` | `LockBall` | 追球/吃球 |
| `turn_to_with_ball` | `TurnController` | 绕球转（`TurnTo_with_ball` 兼容名） |
| `dribble_power` | `Callable` | 按持球时长的盘球功率曲线 |
| `navigation` | `Navigation` | 到点/路径/脱困 |
| `shooting` | `ShootingGeometry` | 射门窗口与球门几何 |
| `pure_vision` | `PureVisionCombat` | 无雷达强攻/守门 |

`build_skill_assembly()` 每次调用都新建一套**独立状态**的对象；`from LunaPre import *`
拿到的是 import 时装配好的默认实例。测试、多机器人工具、调参脚本需要互不干扰时用前者。

## 现有技能清单

| 模块 | 入口 | 一句话 |
| --- | --- | --- |
| `pure_vision.py` | `PureVisionCombat.step(...)` / `step_defend(...)` | 无雷达/纯视觉强攻：切线绕后、三点一线冲球一触即射、阴影守门 |
| `navigation.py` | `Navigation.Pos2Pos()` / `Navigate2()` / `Move2Path()` / `RestrictedArea()` | 单周期到点、带禁区路径检查的导航、路径遍历、主动脱困 |
| `navigation.py`（**philia 分支，未合入 main**） | `Navigation.FollowExpression()` / `StopFollowExpression()` / `compile_path_expression()` | 参数曲线路径点连续前视跟踪；沿途不在采样点停车、复用既有导航安全检查；用法见[参数曲线路径点](../follow-expression.md) |
| `navigation.py` | `move_to_path(...)` / `constrain_robot_velocity(...)` | 无硬件路径函数；运动护栏（被 runtime 注入为底盘 `VelocityGuardFunc`） |
| `shooting.py` | `ShootingGeometry.ShootWindow()` / `CanShoot()` | 角域射门窗口、遮挡与球门几何；只计算不踢球。只看到球门框、距离未知时，正前方的底盘也算遮挡（#105） |
| `lockball.py` | `LockBall.LockBallSlip()` / `FastPushChase()` | 机体系追球/锁球；返回 `True` 表示球已在嘴前。参数集中在 `LockBallTuning`，Eleos 开环另有 `eleos_open_loop_tuning()`（见下） |
| `orbit_turn.py` | `TurnController.__call__(aim_angle, speed_k, power)` | 绕球转到指定场地朝向；`TurnTo_with_ball` 是兼容别名。对准停车后每拍续发盘球功率，偏差超过 `TURN_RESUME_DEG=6°` 重新转；中断超过 `TURN_CONTINUITY_S` 会清掉停车锁存。慢速瞄准有死区脱困、小角不再前漂（#148） |
| `ball_approach.py` | `drive_body` / `catch_rolling` / `compute_drive_body_cmd` | 追球速度规划、滚动球接球 |
| `ball_combat.py` | `step_press_push` / `compute_fine_aim_twist` | 顶牛对抗、细瞄 |
| `intercept.py` | `search_intercept` / `rolling_intercept_target` / `lead_ball` | 来球拦截点搜索与分类 |
| `defense.py` | `goal_guard_point` / `block_point` / `corner_press` | 守门/封堵/角球压迫几何 |
| `dribble_nav.py` | `wall_gap` / `clearance_escape` / `orbit_clear` | 带球绕行、贴边脱离 |
| `goal_geometry.py` | `goal_view` / `shot_heading` / `post_angles` | 球门视角、门柱角、射门航向 |
| `open_shoot.py` / `u_shoot.py` / `slipsideshot.py` / `push_pass.py` | `open_goal_shoot` / `UShoot` / `slip_side_shot` / `PushPass` | 空门射、U 型射、溜边、推传 |
| `role_coordination.py` | `RoleCoordinator` | 双机角色/换位（策略侧 `Lsh-Macau.py` 使用） |

`src/skills/__init__.py` 显式 re-export 上述公共类/函数并维护 `__all__`；
`navigation` / `lockball` / `shooting` / `turn_to_with_ball` / `skill_assembly`
这五个名字是**实时句柄**（PEP 562 `__getattr__` 延迟解析），不是模块对象。
所以不要写 `import skills.navigation as m`，需要模块时用 `importlib.import_module`。
`compile_path_expression` 在 philia 的 follow-expression 分支里才加入 `skills/__init__.py` 的导出；`main` 上没有这个公共函数。`FollowExpression` 只在该分支的 `Navigation` 实例上存在，没有自动接入任何策略。

## 执行链路

```text
Lsh-Macau.py 的 step()（每 20 ms 一拍）
   ├─ UnitedPosition.* / GetWorldState()   只读世界
   ├─ navigation.Pos2Pos(...)              技能：算速度并调用 context.motion()
   │      └─ chassis.RobotMoveVector(...)  → 许可/护栏/轮速分配 → Bits 串口
   ├─ lockball.LockBallSlip()
   ├─ shooting.ShootWindow() / CanShoot()  只计算
   └─ peripheral.ShootBall(min_interval_s=0.2)
```

技能到执行层只有两条出口：`context.motion()` 和 `context.peripherals()`。这带来两个直接后果：

- 所有运动都会经过 `Car.CanMove()`（裁判许可 + 拿放闸门）与导航层速度护栏，
  技能**不需要也不应该**自己判断裁判状态；
- 技能依赖的对象可以注入鸭子类型替身（纯视觉在锁球句柄缺失时就用内部
  `_FallbackObject` 兜底），离线测试不受硬件影响。

!!! tip "看调用链的快捷方式"
    在策略里 `navigation.Pos2Pos(...)` 断点后，下一跳是 `skills/navigation.py` 的
    `Navigation.Pos2Pos`；再往下经 `SkillContext.motion` 到 `Car.RobotMoveVector`。
    如果 Cmd+click 停在 `LunaPre/__init__.py` 的全局赋值，那是组合根的绑定行，
    按 `build_skill_assembly()` 里的字段找真实构造点。详见 [调试与排障](../debugging.md)。

## 裁判闸门与安全约束

技能层自身没有"裁判盒对象"，安全约束由三层保证：

| 约束 | 位置 | 效果 |
| --- | --- | --- |
| 运动许可 + 拿放闸门 | `Car.CanMove()` | 许可丢失立即停车并清空外设请求；`Motion.MotionGate` 默认关 |
| 禁区/边界前视护栏 | `constrain_robot_velocity`（runtime 注入） | 所有 `RobotMoveVector` 都过；碰撞线只削深入分量 |
| 像素边线护栏 | `PureVisionCombat.apply_visual_boundary_guard` | 纯视觉定位短暂失效时的第二层保护，26/17/14 cm 三档 |
| 踢球间隔 | `peripheral.ShootBall(min_interval_s=...)` | `Lsh-Macau` 用 0.2 s 给弹射电容充电，避免白踢 |
| 盘球功率曲线 | `dribble_power(held_seconds, lost=...)` | 按持球时长给功率，丢球时降档 |

### 带球转向与其他近期修正（#109，未上真车）

- 对准后每拍续发盘球功率（托管串口 0.15 s 不续发就会把滚轮归零）；`Dribble(1.0)` 现在是满功率，
  布尔 `True` 才映射到 0.5 的“开”，`u_shoot`/`slipsideshot` 已改写成 0.5 保持原动作。
- “已停车”标记在中断调用 `TURN_CONTINUITY_S` 后失效，再调用会重新确认静止并停车。
- 对准后偏差超过 6° 继续修正（原来要超过 15°，而策略 6°–10° 内就出脚，车会停着等）。
- 倒车超时出脚后不再恢复出脚前的绕球状态；看不到球时最多续转 1.5 s，不再被延长。
- `Lsh-Macau` 出脚提前量的转速改按最近 0.1 s（`YAW_RATE_WINDOW_S`）的航向首尾差计算，不再因航向未更新算成 0 或翻倍。
- 定位镜像时向队友发“位置未知”而不是错误坐标；`flick_shot` 甩完球仍在嘴前超过 0.5 s 会重试（#107）。

### 锁球调参与 Eleos 开环档（2026-12-29 → 2027-01-01）

`LockBallTuning` 默认值来自 Eleos 实车遥测与多轮扫描（`528e5e3`、`93b8f87`、`ab989dc`、`6deed71`、`7cfba3a`、`1c0b5fd`）：

- **接触刹车曲线**：`USE_SQRT_BRAKE=True`，前向速度上限 `vx ≤ sqrt(v_end² + 2a·dist)`，默认 `BRAKE_DECEL_MPS2=0.65`、`BRAKE_END_SPEED_MPS=0.20`（大于 0 表示以吃球速度切入滚轮而不是停在 `catch_x`）。
- **偏心与腮部**：球在前方 40 cm 内按 `1 − |by|/16 cm`（下限 0.20）收前速；球卡在车头两侧腮部（`bx<8`、`6<|by|<20`）时 `0.09 m/s` 轻退让出嘴角再转正。
- **持球判定**：`HOLD_INDEX_RATIO=0.55`（归一化受载指数）；没有 grip 标定时退回绝对 `HOLD_MARGIN_A=0.08`。`BallLoadInfo` 的“空载基线”改为滚动实时估计，不再用固定常数（`528e5e3`、`9103250`）。
- **追球滤波**：外区单帧 >25 cm 的“鬼影”跳变要过滤（`OUTLIER_JUMP_CM=25`、确认 15 cm/0.15 s）；正后方转向有 ±180° 迟滞（进入 150°、退出 120°）；相对球速前馈减去 `ω×r` 视速度，低角速度才用；近区对准双阈值（进入 13° / 退出 5°），`pan_w` 上限 280 °/s。
- **`LockBallSlip` 跨线稳定**（`a7eee12`）：用曝光后转角重排追球历史；横移与转向不再叠加把车头推过球线（`_limit_crossing` 只削横向分量并抵消已有漂移）；近处最终小横偏交给横移，不原地转。
- **Eleos 开环档**：`eleos_open_loop_tuning()` 只覆盖比例/上限/刹车项（`PAN_X_KP=0.0585`、`PAN_W_KP=3.64`、`BRAKE_DECEL_MPS2=1.0985`、`LOCK_CAPTURE_SPEED=0.312` 等），阈值与距离参数不变；由 `ReasonData/skill_profile.py:use_eleos_open_loop()` 选择（主机短名 `eleos` + IL + `VelocityLoop.Enabled=false`），详见[速度曲线与速度参数](../speed-profile.md)。

上述数字来自 Eleos 单机遥测与扫描，**其他机器、`v2.2n` 视觉和新的 USART1 协议下都未重新验收**；看表现不对先核对本机是不是 `eleos` 走开了开环档。

技能里的错误处理原则：**不要吞掉运动拒绝**。`Pos2Pos` 无许可/无定位时返回 `False` 并停车，
不是抛异常；如果策略把 `False` 当"继续等"，机器人会站着不动但看起来程序正常。
策略应在 `False` 且 `last_pose_source=="none"` 时走降级分支（见 [策略与运行时](strategy.md)）。

## 如何新增一个技能

步骤清单（按顺序做，缺一步都会被门禁或现场打回）：

1. **定契约**：先写清输入（需要哪些观测）和输出（发速度还是外设，单位/坐标系）。
   观测一律走参数或 `SkillContext`，不要偷偷读全局。
2. **实现**：在 `src/skills/` 新建模块，类/函数名不带下划线；只依赖 `skills.context`、
   `utils.coordinates`、`ReasonData`、标准库。需要新观测字段时在 `SkillWorld` 加
   `Callable` 字段并给默认值（保持旧测试可构造）。
3. **装配**：在 `LunaPre/__init__.py` 加**具名** provider 函数（不要用 lambda，否则
   Cmd+click 断在 lambda 上），在 `build_skill_assembly()` 里构造；需要策略直接访问时
   给 `SkillAssembly` 加字段。
4. **导出**：在 `skills/__init__.py` re-export 公共类/函数，更新 `__all__`。
5. **测试**：加 `src/tests/test_*.py`，至少覆盖"无硬件导入 + 假世界驱动 + 指令序列"；
   参考 `examples/07_offline_skills.py` 用 `RecordingMotion`/`ScriptedBall`。
6. **层门禁**：跑 `python3 -m pytest src/tests/test_architecture_layers.py` 与
   `python3 -m pytest src/tests/test_skills_layer.py -q`，确认没有跨层依赖、导出与
   `__all__` 一致。

离线技能骨架（15 行内，可直接用在测试里）：

```python
from skills.context import SkillContext, SkillWorld

class GoToCenter:
    """每拍朝场地中心给机体系速度；纯逻辑，无硬件依赖。"""

    def __init__(self, context: SkillContext, kp: float = 0.012):
        self.context = context
        self.kp = kp

    def step(self) -> bool:
        pose = self.context.world.field_pose()
        if not pose or list(pose[:3]) == [0xFFF, 0xFFF, 0xFFF]:
            self.context.motion().stop()
            return False
        x, y, yaw = pose
        self.context.motion().RobotMoveVector(-x * self.kp, -y * self.kp, 0.0)
        return abs(x) < 5.0 and abs(y) < 5.0
```

对应的离线测试只需构造假 `SkillWorld` + 记录型 `motion`，断言 `motion.calls`：

```python
world = SkillWorld(robot_ball=lambda: [0, 0], ball_status=lambda b: "lost",
                   field_pose=lambda: (20.0, -10.0, 0.0))
calls = []
class Motion:
    def stop(self): calls.append(("stop",))
    def RobotMoveVector(self, vx, vy, wz): calls.append((round(vx, 3), round(vy, 3), wz))
ctx = SkillContext(world=world, motion=lambda: Motion(), peripherals=lambda: None)
assert GoToCenter(ctx).step() is False
assert calls and calls[0][0] < 0.0
```

!!! warning "新增技能最容易犯的三个错"
    一是在技能里 import `LunaPre` 或直接摸 `Bits`/`chassis` 全局——层门禁会失败，
    离线测试也跑不了；二是把"到没到"的循环塞进技能里（长 `sleep` 会破坏 50 Hz 策略节拍）；
    三是绕开 `context.motion()` 自己算轮速——会跳过裁判许可与导航护栏。

## 延伸阅读

- 策略如何选择/调用技能：[策略与运行时](strategy.md)
- 运动出口与安全链细节：[运动控制](control.md)
- 连续 MLP 5.3 如何经 `ContinuousExecutor` 使用安全接口：[MLP 连续策略](mlp.md)
- 技能层测试与离线验收：[测试与验收](../testing.md)
