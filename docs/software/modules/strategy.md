# 策略与运行时

策略层（3.Decision）决定"这一拍让机器人干什么"，是整条链路里唯一写业务逻辑的地方；
它读只读世界模型、调技能句柄，不碰串口和相机。本页以当前比赛主策略 `Lsh-Macau.py` 为例，
讲清入口、每拍顺序、50 Hz 循环的阻塞禁忌、坐标与进攻方向镜像，以及开局/裁判状态怎么处理。

## 入口与启动

主策略文件是 `src/Lsh-Macau.py`。最小运行方式：

```bash
cd Software/src
python Lsh-Macau.py            # 真机/仿真都跑同一个文件，由 RoboInfo.Bit 选择后端
```

文件顶部完成三件事：

```python
from LunaPre import UnitedPosition, build_skill_assembly, chassis, peripheral, ...

_skills = build_skill_assembly()      # 本策略独立的一套技能（与 LunaPre 默认装配状态隔离）
lockball = _skills.lockball
TurnTo_with_ball = _skills.turn_to_with_ball
navigation = _skills.navigation
shooting = _skills.shooting

TICK_S = 0.02                         # 50 Hz 决策频率
```

注意 `from LunaPre import *` 在 import 时已经装配过一份默认技能；`Lsh-Macau.py` 又调
`build_skill_assembly()` 拿了一份**独立状态**的装配。日常策略直接复用默认句柄即可，
需要独立 PID/绕球状态（比赛策略、多机器人工具）时才重建，避免两份状态互相污染。

主循环只做"定频 + 异常兜底"，不含决策：

```python
try:
    while True:
        run_strategy_tick(
            _step_tick,
            tick_s=TICK_S,
            after_step=_after_tick,      # 记录 role/持球/意图，供面板与档案
            on_error=_safe_stop,         # 任意异常先停车，再等下一拍
            logger=logger,
        )
finally:
    _safe_stop()                         # chassis.stop() + peripheral.Dribble(False)
```

启动前还会 `UnitedPosition.StopPeerLink()`、`UnitedPosition.StartVision()`，
并用 `get_misaka()` 拿队内通信句柄（没有队友时回退为本地 `Communication`）。

## 一拍里发生什么

`Lsh-Macau.py` 的 `step()` 按固定顺序执行，任何一步失败都不应让整拍崩溃：

| # | 步骤 | 关键调用 | 失败/边界处理 |
| --- | --- | --- | --- |
| 1 | 读位姿与 IMU | `FieldRobotPose()`、`chassis.GetFreshYaw()` | 位姿不可用 → `pose=(0,0,imu)` 并标记 `no_radar_pose` |
| 2 | 位姿跳变检测 | 与上一拍距离 >15 cm | 清空球速观测、重置落点预测 |
| 3 | 球观测与持球 | `RobotBallPos()`、`BallStatus()` | 视觉持球丢失 0.35 s 内仍算"隐藏持球" |
| 4 | 队友状态 | `read_peer()` 读 16 字节扩展帧 | 无队友/过期 → `peer=None`，自己看不到球时借用队友球位 |
| 5 | 进攻方向对齐 | `_sync_attack_frame()`、`vote_goal_color()` | 雷达 180° 镜像时进入视觉降级 |
| 5a | 门色来源 | `vote_goal_color()` | 视觉门色来自 Tuna 同帧原图确认；颜色证据不足时该帧不产生新门色输出，投票继续按既有规则累积 |
| 6 | 裁判/闸门 | `chassis.CanMove()` | 无许可：停车、关盘球、只跑感知与门色投票后 `return` |
| 7 | 禁区脱困 | `navigation.RestrictedArea()` | 不安全时只做脱困并广播 `AVOIDING` |
| 8 | 角色选择 | `choose_role()`（attack/defend 滞回） | 角色切换有最短保持时间，避免每秒翻面 |
| 9 | 分支执行 | `defend` / `push` / `attack_with_ball` / `chase` | 顶牛、冷却、开球锁定等前置分支 |
| 10 | 广播 | `broadcast()` 写 16 字节帧 | 通讯失败不影响本拍运动 |

分支只有四条主路径：

- **defend**（铁闸/守门）：门线封堵、来球拦截、二点球、清射门走廊；
- **push**（`RoboInfo.PushAttack=True` 的推球铁闸）：顶球进门，补防仍开滚轮接球；
- **attack_with_ball**（持球）：绕球转对准、瞄射门窗口、边墙反弹、被堵时传球/顶牛；
- **chase**（无球）：追球、接队友传球、预测来球拦截。

!!! note "位姿失效不是「停车」这么简单"
    `Lsh-Macau.py` 有专门的视觉降级模式：`no_radar_pose`、`bits_dead`、
    `pose_mirrored`、纯视觉模式下不满足视觉定位时，会把控制权交给
    `PureVisionCombat`（机体系追球/守门），并继续用 `sensor.last_pose_source`
    跟踪何时恢复。新增策略至少要有"无位姿"分支，否则现场掉定位时机器人会站着不动
    或按假坐标乱走。

## 频率、时序与阻塞禁忌

| 事实 | 值 | 含义 |
| --- | --- | --- |
| 决策频率 | `TICK_S=0.02`（50 Hz） | `run_strategy_tick` 用单调时钟补偿单拍耗时 |
| 串口命令频率 | `Comm.CommandHz=60` | 与策略 tick 独立，只决定下发/回传频率 |
| 单拍异常 | 记录 1/s + `on_error` | 异常不杀循环，但会先停车 |
| 迟到处理 | 睡剩余时间，不补跑 | 一拍超时会自然降频，不会突发追帧 |
| 视觉定位 | 独立进程/线程 | 定位耗时不能挤进策略 tick |

`run_strategy_tick()` 实际做的事：开 trace tick → 调 `step_fn` → 调 `after_step` →
捕获 `KeyboardInterrupt` 重新抛出、其它异常记日志并调 `on_error` → 结束 trace tick →
`sleep(period - elapsed)`。所以**策略里任何长阻塞都会直接压低决策频率**。

!!! warning "策略里不要做的事"
    - 不要在 `step()` 里 `time.sleep()` 等动作完成——用"状态 + 时间戳"，或直接每拍调技能；
    - 不要用 `chassis.TurnTo()`、`navigation.Move2Path()` 这类阻塞封装做比赛动作
      （前者内部 30 ms 循环、后者默认单点超时 12 s），它们适合标定/示例，不适合 50 Hz 主循环；
    - 不要在策略里初始化运行时/相机/串口（import `LunaPre` 已做过）；
    - 不要把 `shooting.ShootWindow()` 当"射门"——它只计算，踢球要显式调
      `peripheral.ShootBall()`，并且注意弹射电容 `min_interval_s=0.2`。

## 策略手里的对象

### UnitedPosition / Positions 门面

`UnitedPosition` 是 2.WorldModel 的**只读**门面（`LunaPre/positions.py`），不再持有
导航/射门技能，也不下发底盘指令。常用接口：

| 接口 | 返回 | 说明 |
| --- | --- | --- |
| `FieldRobotPose()` | `[x, y, yaw]` cm/deg，无效为 `POSE_NOT_FOUND` | yaw=0 指向场地 +x |
| `RobotBallPos()` | 机体系 `[x, y]` cm 或哨兵 | 球在嘴前判定的输入 |
| `BallState(ball)` = `BallStatus()` | `"lost"/"held"/"free"` | 新代码优先用它，别散落哨兵比较 |
| `FieldBallPos()` | 场地系 `[x, y]` cm 或 `BALL_NOT_FOUND` | 由位姿旋转得到 |
| `PredictBallLanding()` / `FieldBallLandingPos()` / `RobotBallLandingPos()` / `PredictBallStop()` | 预测点 | 短时拦截/停球点，无效返回哨兵 |
| `GetWorldState()` | 不可变 `WorldState` | 一拍一份：pose/ball/goals/obstacles/referee/peer/can_move/visual_boundary |
| `FieldEnemyPose()` / `RobotChassisPos()` | 底盘观测 | 射门窗口与防守站位用 |
| `VisualBoundary()` | 四向像素边线净空 | 纯视觉护栏/贴边判断 |
| `Referee()` / `RefereeState()` | 裁判快照 | `PLAY`/`STOP` 与 `control_enabled` |
| `Stop()` | `None` | **只关视觉链路**，不停底盘；停车请调 `chassis.stop()` |

`LunaPre/__init__.py` 是组合根：import 时就初始化 SIM/IL 运行时、绑定
`chassis`/`sensor`/`peripheral`/`Vision`、装配默认 `skill_assembly`、启动队内链路心跳，
并 `atexit` 注册退出清理（停车 + 关视觉）。所以"策略拿到的东西"全部是真实对象，
不是惰性代理；调试器里可以直接打断点。

### strategy_tools

`LunaPre/strategy_tools.py` 放跨策略复用的小工具与哨兵：

| 名称 | 用途 |
| --- | --- |
| `BALL_NOT_FOUND` / `BALL_HELD` / `POSE_NOT_FOUND` | 统一哨兵，别在新代码硬编码 `[0xFFF, 0xFFF]` |
| `angle_error_deg(current, target)` | 最短角误差，[-180,180) |
| `clamp` / `transition` / `timer` | 限幅、线性过渡生成器、单调时钟倒计时 |
| `valid_pose` / `known_robot_ball` / `robot_ball_distance` | 判空/判哨兵的小函数 |
| `run_strategy_tick` / `run_strategy_loop` | 定频主循环（异常恢复 + 补偿休眠） |
| `ACTION_COMPLETE` 等 | 小状态机的退出原因字符串，可直接上面板 |

## 坐标系统与符号

两套坐标系，单位都是 cm / 度：

| 坐标系 | 原点 | x 正方向 | y 正方向 | yaw |
| --- | --- | --- | --- | --- |
| 机体坐标系 `Robot*` | 机器人中心 | 车头前方 | 车体左侧 | 逆时针为正，0°=正前方 |
| 场地坐标系 `Field*` | 场地中心 | 长边方向，指向 +x 球门 | 短边方向（左） | 逆时针为正，0°=场地 +x |

`Lsh-Macau.py` 默认把 **+x 当进攻方向**：`GOAL_X=+115` 是对方门线、`OWN_GOAL_X=±112`
是己方门线；己方危险区/对方进攻区的具体分界由文件顶部常量
（`DANGER_ZONE_X`、`KEEPER_ZONE_X` 等）定义，改战术分区先看这些常量。
场地/机器人互转就是普通旋转：

```python
th = math.radians(self_yaw)
dx = ball_x * math.cos(th) - ball_y * math.sin(th)   # 机体系 -> 场地系
dy = ball_x * math.sin(th) + ball_y * math.cos(th)
```

但"进攻方向"不是永远 +x：`goal_orientation.py` 维护球门颜色投票与
`attack_heading_deg`，雷达 180° 镜像时 `is_pose_mirrored()=True`，策略进降级模式；
显式配置 `Vision.AttackGoalColor="blue"/"yellow"` 可跳过投票。
无雷达位姿时基准是 **IMU 航向**（`imu_attack_heading_deg`），不是场地 +x。

| 常见符号错误 | 表现 | 正确做法 |
| --- | --- | --- |
| 机体系 y 当右 | 追球横向反 | y 正=左；需要右移用负 y |
| 角度当顺时针 | 转 90° 往反方向 | 度制逆时针为正；用 `angle_error_deg` |
| 场地系当机体系 | Pos2Pos 目标对了但走反 | `Pos2Pos`/`FieldMoveVector` 是场地系 |
| 防守时手动加 180° | 门将站位镜像 | 用 `shooting.OpponentGoalKey()` / `AttackHeadingDeg()`，不要手写镜像 |
| 把视觉 yaw 当 IMU 用 | 现场转向漂移 | 默认航向只信 IMU（`PoseYawSource="bits"`） |

## 最小策略骨架

下面两段拼起来即是可直接运行的骨架（共约 28 行），演示"无许可停车 → 禁区脱困 → 按球状态分支"。
决策函数每拍被调用一次，不要在里面写死循环：

```python
from LunaPre import *
from LunaPre.strategy_tools import run_strategy_tick

def step():
    if not chassis.CanMove():
        chassis.stop(); peripheral.Dribble(False); return
    if not navigation.RestrictedArea():
        return
    ball = UnitedPosition.RobotBallPos()
    state = UnitedPosition.BallStatus(ball)
    if state == "held":
        peripheral.Dribble(0.6)
        if shooting.CanShoot("opponent"):
            peripheral.ShootBall(min_interval_s=0.2)
        else:
            TurnTo_with_ball(shooting.ShootWindow("opponent")["target_yaw_deg"])
    elif state == "free":
        lockball.LockBallSlip()
    else:
        navigation.Navigate2([0.0, 0.0, 0.0])
```

主循环只负责定频和收尾；`finally` 里的停车是硬性要求：

```python
if __name__ == "__main__":
    try:
        while True:
            run_strategy_tick(step, tick_s=0.02)
    finally:
        chassis.stop(); peripheral.Dribble(False); UnitedPosition.Stop()
```

!!! tip "策略文件组织建议（README 原意）"
    优先让人顺着 `step()` 从上到下读完决策：主流程保留丢球、持球、可见球、边界恢复、
    射门/拦截/回位这些关键分支；私有函数只封装动作或几何（`_clear_ball()`、`_intercept_target()`）；
    不要把高层决策拆成一堆 `_handle_xxx()`。判断标准：读者只看 `step()` 就能复述机器人
    一轮控制周期的行为。参数放文件顶部常量或 `config.json`，不要用环境变量藏策略参数。

## 比赛状态

### 裁判盒

裁判协议只有一行 ASCII：`PLAY` 或 `STOP`。`LunaPre/referee.py`：

- `RefereeLineDecoder` 严格只认这两个词，其他行丢弃；
- 串口断线/重连失败时 **fail-closed**：`phase=STOP`、`control_enabled=False`；
- `RefereeSnapshot` 里的 `penalty_reason/penalty_remaining_s` 等详细字段是给模拟器/面板
  预留的，`detail_valid=False` 时**不能**从单行协议反推罚时/READY/SET 等细节；
- `Car.CanMove()` 消费许可：`PLAY` 才放行；丢失时策略停车、关外设。

### 开球、静止重开、攻防切换

| 场景 | 当前实现 |
| --- | --- |
| 开球/静止重开 | 只认 `STOP → PLAY` 边沿：`_prev_can_move=False→True` 时 `pure_vision.reset()`、`shooting.LockKickoffOrientation(imu)` 锁基准航向并初判球门 |
| 开局角色 | `RoboInfo.StartRole="attack"/"defend"`；`PushAttack=True` 时进攻改推球（树莓派） |
| 攻防切换 | `choose_role()` 按球区、距离、持球、队友位置做滞回（`ROLE_DIST_HYST_CM=15`、`ROLE_HOLD_S=2.0`） |
| 罚时/换人 | 裁判协议没有细化状态；以现场裁判/手动 `STOP` 为准（待验证是否有外部工具补） |
| 纯视觉开球 | `PureVisionMode` 下开球方向由 IMU + 球门锚点锁定，不依赖下位机 x/y |

### 弹射与 LED 调用契约

SIM 模式下 `Bits.Kick(1)`–`Bits.Kick(4)` 用 Unity 配置 `kick_speed_m_s` 的
`1/2、2/3、5/6、1` 倍；`SetKickPowerLevel(level)` 设默认档位。
适配器发送归一化比例，旧 `Sim.KickStrength`/`XEL_SIM_KICK_STRENGTH` 不再二次放大，
需与支持该语义的模拟器版本配套；SIM 无真实导通时长模型，仍不支持浮点毫秒参数。
真机 IL / 托管 UART 的 `ShootBall(level=None, *, kick_time_ms=None, min_interval_s=0.0)`
同时保留旧档位和显式毫秒参数，二者互斥。`peripheral.showLED(ascii_char, r, g, b)`
为非运动显示接口，空字符串清屏。接口签名、后端差异、许可及应答语义见[通信接口](communication.md)。

两个本轮新增的约束：

- **航向恢复期禁止射门**（`3c2767f`）：`Sensor.heading_recovery_pending` 为真（post-gap 镜像未定或纯视觉航向待确认）时，`peripheral.ShootBall` 直接拒绝并记 `ShootBall.denied{reason: heading_recovery_pending}`，盘球与停车不受影响。**不要因为弹射返回 `False` 就重试到死，先看航向是否在恢复。**
- **主板状态灯不再归策略独占**：`xel-uart`（直连时是 LunaPre 运行时）默认自动驱动点阵，故障期间普通 `showLED` 请求会被拒；按主板 PAGE 键关闭自动灯效后自定义显示才生效，详见[通信接口](communication.md#page2026-12-30)。

### Eleos 开环档对主策略的影响（`58e9900`）

`Lsh-Macau.py` 在 `use_eleos_open_loop()` 为真时改用一组更陡的近区参数（其余机器不变）：`APPROACH_MAX_MPS=1.30`、`APPROACH_DECEL=3.042`、`APPROACH_END_MPS=0.325`、滚动接球末速 `ROLLING_END_MPS=0.195`、`ROLLING_CLOSE_MAX_MPS=0.585`；追球转向 3.9 /s、最高 156 °/s，16 cm 内交给锁球控制器。这些是取消开环 1.3 倍率后按同一稳态轮速反推的绝对值，**不要再乘旧系数**；完整换算表见[速度曲线与速度参数](../speed-profile.md)。

## 延伸阅读

- 技能句柄与契约：[技能层](skills.md)
- 底盘指令与安全链：[运动控制](control.md)
- 感知来源与纯视觉边界：[视觉与定位](perception.md)
- MLP 连续策略 5.3 如何接管决策：[MLP 连续策略](mlp.md)
- philia 分支的曲线路径连续跟踪：[参数曲线路径点 FollowExpression](../follow-expression.md)（未合入 main）
- 托管服务下启动/切换策略：[托管运行时](../managed-runtime.md)
- 运行档案、函数时间线与现场复盘：[策略追踪与函数时间线](../strategy-trace.md)、[调试与排障](../debugging.md)
