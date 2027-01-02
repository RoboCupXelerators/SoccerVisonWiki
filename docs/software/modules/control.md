# 运动控制

运动控制把策略的"想去哪、想怎么动"变成四轮 RPM，再经 Bits 串口送到下位机。
本页按 **Sensor → WorldState → 技能 → 底盘 → MotionBackend → Bits** 的顺序讲清每一层
的职责、单位与失效保护，最后给出方向反、抖动、到点不还差、速度饱和等常见问题的排查表。

## 一页链路

| 层 | 模块 | 输入 → 输出 | 关键约束 |
| --- | --- | --- | --- |
| 1.Perception | `LunaPre/sensor.py` `Sensor` | Bits 位姿 + 视觉位姿 → 融合 `(x,y,yaw)` | 位姿门限、航向突变拦截、纯视觉模式 |
| 2.WorldModel | `LunaPre/world_state.py` `WorldModel` | 各 provider → 只读 `WorldState` 快照 | 一拍一份，不可变 |
| 2.WorldModel | `LunaPre/positions.py` `Positions` | `FieldRobotPose()`、`FieldBallPos()`、`VisualBoundary()`… | **纯只读**，不下发指令 |
| 4.Skills | `skills/navigation.py`、`skills/lockball.py` 等 | 世界观测 → 机体系 `(vx,vy,wz)` | 只调 `SkillContext.motion()` |
| 5.Actuation | `LunaPre/motion/chassis.py` `Car` | `(m/s, m/s, °/s)` → 轮速或 twist | 许可门、速度护栏、死区补偿 |
| 5.Actuation | `LunaPre/motion/motion_backend.py` | 轮速 → 限幅/斜率/饱和分配 | 纯数学，不碰串口 |
| 5.Actuation | `LunaPre/motion/velocity_loop.py` | 速度参考 + 实测 → 轮速 | 默认关闭 |
| 驱动 | `utils/IceLoongBits.py` | 轮速 RPM → `SET_WHEELS_SPEED(0x04)` | 60 Hz 命令线程、motion inhibit |

```text
RobotMoveVector/RobotMoveTwist/FieldMoveVector（策略/技能，每拍）
        │  CanMove() + VelocityGuardFunc（导航层禁区/视觉护栏）
        ▼
   Car（速度环可选）
        │  MotionBackend：耦合分配、限幅、轮速斜率
        ▼
   Bits.CommandLine["SET_WHEELS_SPEED"] ──串口命令线程(60Hz)──> 下位机 STM32
```

!!! note "先分清两种运动接口"
    底盘只认**速度**（`RobotMoveVector` 等），它不负责"到没到"；到点、绕路、脱困是
    `navigation` 技能每拍算一次速度来实现的。策略里 `navigation.Pos2Pos()` 返回 `False`
    不代表失败，只代表"这一拍还没到"，要由策略循环重复调用。

## Sensor：位姿从哪来

`Sensor` 是 1.Perception 层的观测边界：它只消费位姿输入，不做运动。位姿来源由
`Vision.PoseSource` 决定：

| `PoseSource` | 行为 | 无视觉时 |
| --- | --- | --- |
| `bits`（默认） | 下位机 ESKF 位姿；可选视觉 x/y 修正 | 继续用 Bits |
| `vision` | 视觉位姿优先 | 回退 Bits |
| `vision-only` | 只用视觉，不用下位机 `(x,y)` | `FieldRobotPose()` 返回 `POSE_NOT_FOUND` |

关键保护（`LunaPre/sensor.py`）：

- **位姿门限** `PoseGate`：按最近速度外推预测，基础门限 12 cm + 10 cm/(m/s)；
  跳变超门限先 hold，场外读数额外拒绝（`POSE_OUT_S=0.5`、外扩 30 cm）。
- **航向单拍突变**：相邻两拍 `dyaw ≥ 150°` 判为疑似 ESKF 180° 镜像并拦截；
  新航向在场内稳定 0.8 s（视觉同时印证时 0.25 s）才改认。连续 0.8 s 一致的候选才替换基准航向，比较的是锚点而不是无界累积的小步（`utils/yaw_continuity.py:YawContinuityGate`，#120）。
- **丢位姿后的镜像闸门**：`GetPose()` 曾经连续返回过有效位姿后又拿不到（`None`），会记 `_pose_gap_pending`；恢复中的航向若与丢失前相差 ≥150°，必须**回到原位且重新同向**才算恢复，否则 `GetPose()` 继续返回 `None` 并报 `post_gap_yaw_jump` —— 这个窗口里不会发布“融合 x/y + 待定航向”的半可信位姿，也**不再把原始航向当视觉先验**，避免视觉印证同一个镜像。恢复未决时 `Sensor.heading_recovery_pending=True`。
- **`vision-only` 的航向自证**：位置只用视觉时，若航向来自同一路 IMU 先验（`PoseYawSource="bits"`），视觉位置不再算“独立印证”；两者相差 ≥150° 或任一缺失直接拒帧（`vision_heading_conflict`/`vision_heading_or_pose_missing`），航向样本时间戳必须单调前进才累积确认。
- **丢定位/冻结**：下发平移指令累计 1.0 s 而 x/y 不变、或整体 0.5 s 完全不变，进入 `pose_dead`：按护栏后的指令速度推算位姿（打滑折扣 `POSE_DEAD_SLIP=0.8`），平移限速 `POSE_DEAD_MAX_MPS=0.50`（定义在 `utils/coordinates.py`，导航保护与诊断共用同一常量），并让导航层知道当前是 `bits-dead`。**三元组 0.5 s 重复只算“疑似冻结”**：已确认的裁判停车（`confirmed_referee_stop_provider`，要求空闲应答）不再是 ESKF 停摆证据，恢复需要至少两次不同的新更新；`out`（出界）与 `yaw_jump` 的判定优先于 `stall`（#113）。
- **视觉仲裁**：只在 Bits x/y 冻结或分歧持续 ≥0.5 s / ≥30 cm 时才临时改用视觉，
  避免两路位姿互相切换制造新跳变。

!!! warning "航向永远来自 IMU"
    运动控制直接读 IMU（`Car.GetYaw/GetFreshYaw`），视觉**不修正航向**。
    场地线定位即使给出 `yaw_deg`，默认也只用于 `vision`/`vision-only` 模式；
    `PoseYawSource="bits"` 时视觉只提供 x/y。现场"转向反了"先查电机映射/方向，
    不要先怀疑视觉；`Chassis.YawRateScale` 已在 2027-01-01 移除，旧配置会被迁移清理。

## 速度指令与位置到达控制的分工

| 你想做的事 | 用哪个 | 单位/语义 |
| --- | --- | --- |
| 机体系持续速度（追球、顶牛） | `chassis.RobotMoveVector(vx, vy, wz)` | m/s、m/s、deg/s；零向量立即停车 |
| twist 后端（SIM） | `chassis.RobotMoveTwist(vx, vy, wz)` | rad/s 入口，内部转 deg/s 走同一路径 |
| 场地系速度 + 航向闭环 | `chassis.FieldMoveVector(vx, vy, facing)` | m/s（场地系）、目标航向 deg |
| 原地转到场地绝对角 | `chassis.FieldTurn(angle)` / `TurnTo` | deg；`TurnTo` 自带 30 ms 循环，属阻塞调用 |
| 到点（单周期） | `navigation.Pos2Pos([x, y, yaw])` | 场地系 cm/deg；返回 `True`=已到达 |
| 到点（带禁区路径检查） | `navigation.Navigate2([x, y, yaw])` | 同上，会绕保护区 |
| 多点路径 | `navigation.Move2Path(points, wait_s)` | 阻塞；逐点超时默认 12 s |
| 禁区脱困 | `navigation.RestrictedArea()` | 主动发运动指令，`True`=已安全 |

`FieldMoveVector` 的旋转用的是**当前航向**做坐标变换，公式在 `chassis.py`：

```python
Error = MotionBackend.angle_error_deg(Yaw, FacingAngle)     # 最短角误差
WheelX = vx * cos(radians(Yaw)) + vy * sin(radians(Yaw))    # 场地→机体
WheelY = -vx * sin(radians(Yaw)) + vy * cos(radians(Yaw))
# 航向输出：Debug.Beta 用 KpW 比例；否则走 Yaw_PID + 死区补偿
self.RobotMoveVector(WheelX, WheelY, SpeedZ)
```

航向环的两个现场修正：

- `Yaw_PID = PID(2.3, 0.08, 0.05)`，输出限幅由 `MaxWheelRPM` 反推；
- **偏航死区补偿**：skemma 实测纯自转指令 <15 deg/s 完全不动、20 deg/s 只有 5.9 deg/s，
  死区约 18–20 deg/s。所以误差 1.5–3.5° 时线性淡入一个 26 deg/s 的最低角速度，
  避免 `Pos2Pos` 到点后"差 7° 原地等 7 秒"。

### Pos2Pos 内部发生了什么

`navigation.Pos2Pos()` 每拍只做一次完整计算（策略负责重复调用），内部顺序是：

1. 检查 `CanMove()`；无许可直接清零 PID、停车、返回 `False`；
2. 读一次位姿（`navigation_pose`），无效则报 `No Position Data!` 并停车；
3. 目标若在保护区内，先投影到安全位置；带禁区路径检查时用**4 次迭代圆角路径检查**
   决定是直线走还是绕行点；
4. 平移 PID（`POS2POS_KP=0.011`、`KI=0`、`KD=0.00005`，输出上限 0.9 m/s，
   指令上限 1.0 m/s）加制动距离限速 `v=sqrt(2·1.2·d)`；
5. 航向环：`POS2POS_YAW_KP=6.0`，限 `POS2POS_MAX_YAW_RATE_DEG_S=45`；
6. 到达判定：位置与航向都进入窗口才返回 `True`，位置窗口是
   `POS2POS_ARRIVAL_SCALE=0.5 × Motion.ErrorRange`（默认约 5 cm）；
7. 输出走 `RobotMoveVector`，于是仍然经过速度护栏与轮速分配。

三个容易踩的细节：相对指令（`"~20"`）在**指令字符串首次出现时**解析成绝对目标并锁定，
否则每拍相对当前位姿解析会变成永远追不到的移动目标；离开到位窗后至少给
`POS2POS_APPROACH_MIN_MPS=0.09 m/s`（底盘 <0.06 m/s 基本不动）；到位窗内速度上限是 0，
不要再叠加固定下限，否则会在目标附近形成 ±2 cm 极限环。

## 非正交底盘几何与运动学

底盘不是正交轮组：几何源是 `config/chassis_geometry.json`，固件常量由它生成
（不要手改固件头文件当第二配置源）。文档记录的设计值：

| 轮 | 位置角 | 驱动方向角 | x / y 偏移（m） | 半径（m） |
| --- | --- | --- | --- | --- |
| FL | +40° | 130° | 0.046345 / 0.038889 | 0.03 |
| FR | −40° | 50° | 0.046345 / −0.038889 | 0.03 |
| RL | +130° | 220° | −0.038889 / 0.046345 | 0.03 |
| RR | −130° | −40° | −0.038889 / −0.046345 | 0.03 |

前部夹角 80°、后部 100°。对轮 `i`，驱动方向 `u_i=[cosθ_i, sinθ_i]`、轮心 `r_i=[x_i,y_i]`：

```text
v_i = cosθ_i·vx + sinθ_i·vy + (−y_i·cosθ_i + x_i·sinθ_i)·wz
ω_wheel = v_i / radius_i          电机角速度再乘 gear_ratio_i · motor_sign_i
```

生产用的电机矩阵（canonical 顺序 `FL, FR, RL, RR`）：

```text
FL  -21.426253656   25.534814771   2.016656569
FR   21.426253656   25.534814771   2.016656569
RL  -25.534814771  -21.426253656   2.016656569
RR   25.534814771  -21.426253656   2.016656569
```

奇异值 `47.141772318 / 47.140452079 / 4.017852638`，秩 3，条件数 `11.733076488`；
正向运动学用 `(AᵀA)⁻¹Aᵀ`。矩阵和伪逆都在初始化时预计算，控制拍内不做三角或求逆。
轮速饱和用**统一缩放因子**，保持底盘运动方向不变。

Python/C 金标验证：原生 C 桥接链接生产 `Core/Src/chassis_kinematics.c`，1011 组确定性
Python 向量双向校验；最大 Python/C 电机目标差 `2.12170974496e-05 rad/s`，
最大 C 反向-正向往返分量误差 `5.1908527432e-07`（测试
`tests/test_chassis_kinematics_python_c_golden.py`）。

!!! warning "文档状态与配置 JSON 不一致（待验证）"
    `docs/nonorthogonal_chassis_geometry.md` 说轮子正方向与四个 `motor_sign` 仍是
    `TEMPORARY_UNCONFIRMED`、非零硬件输出被硬门限拦住；但 `config/chassis_geometry.json`
    已标 `80_100_HARDWARE_VERIFIED_2026-07-14`、`ID_VERIFIED`。引用前请以现场固件版本为准。
    另外 Python `Car.RobotMoveVector()` 的轮速混控仍是 `planar/turn` 线性组合的实现，
    "生产路径是否已切到非正交矩阵"取决于固件与分支，本页标为待验证。

## 轮速分配、限幅与速度环

`MotionBackend` 是纯数学层（不碰串口），`RobotMoveVector` 把速度换成轮速后交给它：

| 配置 `Motion.*` / `Chassis.*` | 默认 | 作用 |
| --- | --- | --- |
| `Chassis.MaxWheelRPM` | `1000` | 轮速上限（M3508I 线限 1000，超过 14 bit 会翻转）；超过按峰值统一缩放 |
| `Chassis.WheelRadiusM` | `0.029` | RPM ↔ m/s 换算；配置与几何文档的 0.03 不同，改动前先核对 |
| `Chassis.RobotRadiusM` | `0.09` | RPM ↔ 角速度换算 |
| ~~`Chassis.YawRateScale`~~ | 已删除 | 开环 1.3 倍率与旋转比例都不再使用；升级时旧键被备份到 `cfg.cache.json` 后移除 |
| `Motion.NormalizeWheelOutput` | `True` | 峰值归一 vs 逐轮硬夹 |
| `Motion.EnableCoupledWheelAllocator` | `True` | 启用耦合饱和分配 |
| `Motion.WheelAllocatorSaturationMode` | `preserve_twist` | 饱和策略：保平移/先转/先平移 |
| `Motion.EnableWheelSlewLimit` | `True` | 轮速变化率限制 |
| `Motion.TractionWheelSlewRate` | `6000` | RPM/s 上限；`TractionDtMax=0.08` 限制斜率步长 |
| `Motion.EnableTurnTranslationDerate` | `True` | 大角速度时压平移（最小 0.6 倍） |
| `Motion.TurnTranslationMinScale` | `0.85` | 转向平移降速的下限比例 |

机身速度到轮速的换算是**直接物理换算**：纯前进每轮 `|vx|×60/(2πr)` RPM、纯转向 `|wz|×R/(6r)` RPM，直连与托管共用同一套方向映射与最终限幅；速度环同样输出物理 RPM，不再是“带 1.3 倍率的开环轮速”。迁移系数表与 Eleos 参数档见[速度曲线与速度参数](../speed-profile.md)。

当前 `ReasonData/speed_profile.py` 允许的饱和模式是 `preserve_twist`（默认，按峰值整体缩放）、`turn_first`、`rotation_first`、`translation_first`、`planar_first`；各模式的分配细节以 `motion_backend.py`/分配器源码为准。**速度参数现在由面板总览的“速度 → 候选参数 · 预览与应用”统一管理**：默认值来自 `DEFAULT_CONFIG`，校验口径来自 `validate_speed_profile`，候选写入 `Car` 的私有 copy-on-write 快照，重启后恢复。字段定义、四层诊断、token 要求与实测见[速度曲线与速度参数](../speed-profile.md)。

**速度环**（`Motion.VelocityLoop`，默认 `Enabled=False`）把开环轮速改成
"加速度受限参考 + 实测速度 PI"：参考限 `AccelMps2=1.6` / `DecelMps2=2.6`，
PI 参数 `Kp=0.8`、`Ki=4.0`，修正上限 0.35 m/s，反馈超过 `FeedbackMaxAgeS=0.08` 不用，
反馈失效时目标按 0 收回而不是继续给速度。打开后 `Car.RobotMoveVector()` 只登记目标，
真正的轮速由串口命令线程在拿到新速度样本时推进（`GetBodyVelocity`/`GetYawRate`；
现场把 `Comm.CommandHz` 提到 200 才能得到约 5 ms 的新反馈）。

!!! tip "什么时候该开速度环"
    起步翘头、指令 0.30 m/s 实跑 0.40–0.47 m/s 这类"固定比例误差"开速度环收益最大；
    但低速抖动、打滑、下位机速度反馈质量差时先把 `EnableWheelSlewLimit` 和死区调好，
    否则速度环会把噪声放大成 4 Hz 摆动（配置注释记录过 0.035–0.081 m/s 反号振荡）。

## 安全链：许可、护栏与观测年龄

运动输出前依次经过：

1. **`Car.CanMove()`**：裁判/后端许可 + 拿放闸门（`Motion.MotionGate.Enabled`，默认关，
   需固件能力位 `0x10` 支持）。许可丢失会立即 `stop()` 并清空盘球/弹射请求
   （下位机会锁存最后一次 IO，必须显式清零才真正停下）。
2. **`VelocityGuardFunc`**：runtime 在 SIM/IL 都注入 `skills.navigation.constrain_robot_velocity`。
   它用前视 `VelocityLookaheadS=0.3 s` 检查禁区/边界，碰线只限制"深入"分量，保留安全切向；
   已在非法区时只接受脱困或不加深违规的运动。
3. **视觉边线护栏**（第二层，纯视觉兜底）：`Vision.VisualBoundaryGuardEnabled=True`，
   用像素级边界距离抑制外向速度——进入 26 cm 开始线性减速、17 cm 停、
   14 cm 以内给 0.22 m/s 的反向内推；无位姿时纯视觉平移限速 0.75 m/s、非纯视觉 0.55 m/s。
4. **`bits-dead` 限速**：雷达失效且无视觉定位时禁区拦截不再可信，只保留 0.50 m/s 平移限速，
   角速度放行以支持原地自愈。
5. **观测年龄**：位姿有效但 `pose_dead`/`yaw_valid=False` 时导航拒绝按错误坐标做闭环；
   视觉位姿超过 `VisionPoseMaxAgeS=0.5` 视为过期；速度环反馈超过 0.08 s 不用。
   位姿处于 post-gap 恢复未决（`heading_recovery_pending`）时 `GetPose()` 直接给 `None`，导航按无位姿处理。
6. **盘球功率语义（#109）**：`Dribble(True)`（布尔开关）映射为 0.5 功率，`Dribble(1.0)` 现在是**满功率**；
   数值与布尔分开判断。托管串口下轮速/盘球目标仍按 `ttl_s`（默认 150 ms）归零，所以对准后的技能要每拍续发盘球功率，否则约 0.15 s 后滚轮停转。

!!! note "禁区几何不是地面白线"
    `Motion.RestrictedArea` 是**保护盒**（`XLimit=110`、`YLimit=80`、`GoalBoxWidth=25`、
    `GoalBoxYHalf=40`、`Clearance=5`、`SpeedMinScale=0.3`），比地面禁区白线窄；
    场地线定位的 `FieldModel` 才用地面白线几何（25 深 / ±40 宽 / 20 圆角）。
    两者不要互相替代。

## 记录、诊断与常见问题

- `Car.GetVelocityDiagnostics()` 返回 `requested_body` / `applied_body` / `measured_body`
  （m/s、deg/s）、`constraint_reason`、`command_age_s` 和 `limits`；没有实测反馈时
  `measured_available=False`，面板必须显式标注而不是画成 0。
- 运行档案由 `strategy_trace`（`Trace.Enabled` 默认开）记录事件与 tick，
  `utils/actuation_trace.py` 提供输出记录接口；`Car` 的 trace recorder 可注入。
  旧布局中的 `motion_recorder.py` / `recording_chassis.py` 不在当前工作树
  `LunaPre/motion/` 下（待验证是否在其他分支保留）。

| 现象 | 常见原因 | 排查 | 处理 |
| --- | --- | --- | --- |
| 平移方向反 | 电机映射/`motor_sign`、坐标系符号 | 低速单轴点动，看 `GetVelocityDiagnostics` 的 `applied_body` | 改映射/符号；不要改策略符号去"抵消" |
| 转向反 | 电机方向映射或 IMU 轴映射（已无 `YawRateScale` 可调） | 原地 30 deg/s，观察 IMU yaw 变化方向与轮子转向 | 改电机方向映射/IMU 轴映射；不要把旧旋转比例再当调整项 |
| 定位丢失后一直 `POSE_NOT_FOUND` | post-gap 航向恢复未决（镜像/候选未稳定） | `Sensor.heading_recovery_pending`、`pose_mode_reason=post_gap_yaw_jump` | 让车静止或挪回原位并朝向原方向 0.8 s；不要在恢复期用原始航向喂视觉 |
| 已确认裁判停车却报定位冻结 | 旧版把三元组重复直接判 ESKF 停摆 | 日志 `stall` 与裁判状态、`stop_ack` | 现需裁判确认才抑制 `stall` 并要两次新更新才恢复；确认固件真的在发新位姿 |
| 低速 4 Hz 抖动 | 死区、速度环噪声、指令滞回 | 记录 `last_command_body` 与实测速度 | 开 `command_hysteresis`、死区；必要时关速度环 |
| 到点"不还差" | 到达窗口与最小速度不匹配 | `Pos2Pos` 返回与剩余距离 | `ArrivalScale=0.5×ErrorRange`（默认约 5 cm）；`POS2POS_APPROACH_MIN_MPS=0.09` 保证离开窗口有速度 |
| 接近目标来回找 | 到位后仍给下限速度 | 剩余距离与 `_pos2pos_command_limit` | 到位窗内速度上限应为 0，不要用固定 0.2 m/s 冲过目标 |
| 速度环饱和/轮速上不去 | `MaxWheelRPM`、饱和策略、打滑 | `limits`、分配模式 | 先确认负载与轮径配置，再调饱和模式 |
| 原地转向完全不动 | 偏航死区 18–20 deg/s | 指令角速度 vs 实际 | 保留死区补偿；不要给小角速度硬等 |
| 场地系运动被拒绝 | IMU 轴映射未验证 | 日志 `_reject_field_motion` | 先完成 IMU 方向验收，再启用 `FieldMoveVector` |

## 延伸阅读

- 位姿与视觉来源的完整链路：[视觉与定位](perception.md)
- 技能层如何调用底盘：[技能层](skills.md)
- 策略一拍内的调用顺序：[策略与运行时](strategy.md)
- 串口节拍与指令超时：[上下位机通信](communication.md)
