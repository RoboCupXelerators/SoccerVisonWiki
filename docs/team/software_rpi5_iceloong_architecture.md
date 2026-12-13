# 🥧 Software 软件总览：树莓派 5 + IceLoong 实例

> 本文以**树莓派 5（RPi5）+ IceLoong 运动控制器**的真实机器人路径为例，梳理 `Software/src` 的核心模块：
> vision / ball detection、localisation、motion control、strategy、communication、goalkeeper / attacker logic。
>
> 阅读前提：你已经读过 [团队知识库总览](./index.md) 和 [策略/编程进阶](./ProgramingAdvanced.md)，知道 LunaPre 是什么。
>
> ⚠️ 范围约定：**不涉及模拟器（XeleratorSim / XV / SIM 后端）和 MLP 策略分支**。文中行号基于撰写时的 main 分支，可能有漂移，以函数名为准。
> 🔒 隐私约定：本文不包含 Wi-Fi 密码、内网地址、私有服务器配置和账号信息，敏感配置一律用 `<占位符>` 表示，实际值请查队内配置文件，不要写进公开文档。

---

## 🧭 1. 系统总览：一个进程 = 一台机器人

真机部署模型非常朴素：**每台机器人跑一个 Python 进程，进程内跑一个策略文件的主循环**（30ms 一帧）。开机自启用 systemd 注册策略脚本（见第 9 节）。

```text
┌────────────────────────────────────────────────────────────┐
│  策略进程  python src/offence.py（或 defence/Hyperion 等）    │
│                                                            │
│  策略层    offence.py / defence.py / Hyperion.py            │
│              ↓ 只调用语义接口（LunaPre 门面）                 │
│  门面层    UnitedPosition / chassis / peripheral / sensor    │
│              ↓ 首次访问时惰性初始化（ensure_runtime）         │
│  装配层    LunaPre/runtime.py  按 RoboInfo.Bit 选择后端       │
│              Bit="IL"  → IceLoongBits（真机，本文重点）        │
│  硬件层    IceLoongBits（串口 /dev/iceloong）→ 运动控制器      │
├────────────────────────────────────────────────────────────┤
│  视觉进程  python -m vision_utils.Vision（独立子进程）        │
│  4 路 USB 相机 → 检测 → 像素转 cm → UDP 127.0.0.1:5005       │
│  策略进程内 Positions.StartVision() 通过 UDP 接收            │
└────────────────────────────────────────────────────────────┘
```

关键设计边界（改代码前必须理解）：

- **策略不碰硬件**：策略只 import `LunaPre`，拿到的是惰性代理对象；串口、电机、裁判解锁引脚全部在 `runtime.py` 装配。
- **定位解算不在 Python 里**：场地位姿由 IceLoong 运动控制器固件融合（IMU + 编码器等）后经串口上报，Python 只消费和校验。
- **视觉是独立进程**：推理崩溃不会拖死策略；策略侧 UDP 收不到包会自动重启视觉进程（最多 3 次）。
- **运动有权限门**：裁判解锁引脚（或调试环境变量）不放行时，所有电机输出强制清零（fail-close）。

配置入口：`src/ReasonData/config.py` 的 `DEFAULT_CONFIG`，真机关键字段：

```python
"RoboInfo": {
    "Bit": "IL",    # IL = IceLoong 真机；SIM = 模拟器（本文不涉及）
    "Rec": "AI",    # 视觉后端：AI=Hailo YOLO；HV=混合视觉；BB=纯色块
},
"Ports": {
    "IceLoongPort": "/dev/iceloong",  # udev 规则固定名（scripts/udev-gen.sh）
    "ElecMagnet": 3,   # 踢球电磁铁虚拟口
    "Dribble": 4,      # 运球器虚拟口
},
```

---

## 👀 2. 视觉 / Ball Detection

### 2.1 数据流

```text
4 路 USB 相机（V4L2, MJPG, 640×480@30fps, 端口 0/2/4/6）
  → PreProcess.VisionPreUntil：相机线程 + 曝光锁定 + 标定
  → 检测后端线程（AI=Hailo YOLO / HV=Blob+Kalman 融合）→ Ball/Goal/ChassisQueue
  → Vision.UnitedVision（后处理）：
      Pixel2CM（标定单应）→ 相机系→机器人系 → 多相机融合聚类
  → UDP 127.0.0.1:5005（pickle：ball / blue_goal / yellow_goal / chassis）
  → 策略进程内 Positions 接收 → 语义 API
```

### 2.2 相机与标定（`vision_utils/PreProcess.py`）

| 项目 | 值 | 说明 |
| --- | --- | --- |
| 相机端口 | `[0, 2, 4, 6]` | 0=后, 2=左, 4=前, 6=右（`_camera_direction`） |
| 分辨率/帧率 | 640×480 @ 30fps | MJPG，UVC |
| 曝光模式 | 先自动测光 ≤3s → 锁定手动 | `ExposureMode=1`，固定快门 `ManualExposure=68`，亮度偏置 `ExposureBias×16` |
| 标定文件 | `CalibrationData{port}.npz` | **仅接受 `pixel2cm_v2` 格式**：像素 → 去畸变 → 单应 H⁻¹ → 地面 mm → cm，原点=机器人中心 |

核心入口：

- `VisionPreUntil.InitCam()`（PreProcess.py:1032）：打开 V4L2 + MJPG，并发施加曝光配置。
- `ModernCalibration.pixel_to_cm()`（modern_calibration.py:113）：像素→机器人系 cm 的唯一投影函数；`Pixel2CM()` 是对外门面（Vision.py:249）。
- `_to_robot_frame()`（Vision.py:287）：把"相机平面坐标"按 前/后/左/右 安装方向转成机器人系 `(x_forward, y_left)`。

> ⚠️ 换相机、换安装位置后必须重新标定，否则所有 cm 坐标都是错的。标定修正工具：`pose_calibration.py`（RANSAC 仿射/单应拟合）。

### 2.3 检测后端怎么选

后端注册表在 `vision_utils/__init__.py`（`_BACKENDS`），由 `RoboInfo.Rec` 决定：

| Rec | 后端 | 适用平台 | 说明 |
| --- | --- | --- | --- |
| `AI` | ArisuIntelligence | RPi5 + Hailo-8L / Jetson | YOLOv8s（`ArisuModel_v1.2s.hef`），640×640 letterbox，Hailo ROUND_ROBIN 调度，三线程：预处理/推理/出队 |
| `HV` | HybridVision | 任意（含裸 RPi5） | Blob 高频跟踪 + 低频 YOLO + Kalman 融合，性能档位见下 |
| `BB` | BlobBased | 无加速器兜底 | 纯 HSV 色块 |

**树莓派 5 推荐档位**：`Vision.Profile="rpi5"`（`hybrid/profiles.py:44`）：

| 参数 | rpi5 档 | 含义 |
| --- | --- | --- |
| capture_fps / output_hz | 30 / 30 | 采集与输出频率 |
| yolo_enabled | **False** | 裸 RPi5 跑不动 YOLO，走纯 Blob 跟踪 |
| tracker_hz | 30 | HSV 色块跟踪频率 |
| min_ball_area | 80 | 最小球框面积，滤噪 |

如果 RPi5 加装了 Hailo-8L，则用 `Rec="AI"`，YOLO 推理放在 Hailo 上，Python 只做前后处理。

### 2.4 球检测的关键逻辑（`vision_utils/Vision.py`）

`UnitedVision` 是视觉后处理的统一门面，核心常量：

```python
BALL_NOT_FOUND = [0xFFF, 0xFFF]   # 哨兵：丢球（策略靠这个判断）
BALL_HELD      = [0xDDD, 0xDDD]   # 哨兵：运球器已持球（红外/机构判定）
ball_hold_seconds = 0.25          # 丢球后坐标保持 0.25s，防闪烁
BallDiameterCM     = 4.2          # 球直径，量纲基准
ChassisMergeDistanceCM = 14.0     # 多相机底盘观测聚类合并半径
BlueGoalWidthCM    = 90.0
```

**球检测主循环 `BallDetection()`**（Vision.py:605）要点：

1. 消费 4 相机的 `BallQueue`，小于 `min_ball_bbox_area`（默认 40）的框直接丢弃；
2. 运球嘴遮挡修正：`reconstruct_ball_contact_point` 重建接触点；底部被遮挡的框置信度 ×0.92；
3. **多球选优不是纯置信度**，而是距离优先评分：

```python
# Vision.py:665 —— 分数越低越好
score = robot_dist          # 距机器人越近越优先
      + continuity * 0.4    # 与上一帧位置连续性加成
      - conf * 5.0          # 置信度只是辅助项
```

4. 超时 0.25s 没见到球 → 复位为 `[0,0]` 并置 `BALL_NOT_FOUND`。

**Blob 跟踪（`hybrid/blob_tracker.py`）**——裸 RPi5 时的主力：

- HSV 阈值 `(H:5-15, S:128-255, V:150-255)`，`min_area=80`、`min_fill_ratio=0.35`、`max_aspect_ratio=1.9`；
- 置信度 = `0.45×fill + 0.35×aspect + 0.20×area`；
- 物理合理性门限：`robot_x ≥ -10, |robot_y| ≤ 180, dist ≤ 320 cm`，超出直接拒绝——防止把观众的衣服当球。

**Kalman + 融合（`hybrid/kalman.py`、`hybrid/fusion.py`）**：

- `BallKalman`：常速模型 `[x,y,vx,vy]`，`process_var=360, measurement_var=50`，量测噪声按置信度缩放（低置信度弱化量测）；
- `FusionEngine`：YOLO 与 Blob 量测统一进 Kalman；丢失 120ms 内做外推并线性衰减置信度；blob 量测置信度 ×0.85（天然不如模型可信）；跨相机切换罚 14cm，防跳变。

### 2.5 球门与底盘检测

- `GoalDetection()`（Vision.py:472）：类别 `1=蓝门, 2=黄门`，每类保留最高置信度，输出机器人系 `BlueGoalPos / YellowGoalPos = [x, y, conf]`，bbox 带 0.25s 保持。
- `ChassisDetection()`（Vision.py:428）：多相机底盘观测用**并查集聚类**（距离 ≤14cm 合并、置信度加权平均），最多输出 `MaxVisibleChassis=3` 台敌车——这是"对手持球判定"和"封堵站位"的输入。

---

## 🗺️ 3. Localisation（定位）

### 3.1 位姿从哪来

**这是最容易误解的一点：本仓库 Python 侧没有定位算法**（无粒子滤波、无里程计解算）。场地位姿由 **IceLoong 运动控制器固件**融合输出，Python 通过串口命令 `GET_POSE(0x03)` 读取：

```python
# utils/IceLoongBits.py:620 —— GetPose()
# 固件返回 struct '<ffffff'：yaw, pitch, roll, x_mm, y_mm, z_mm
# Python 换算后返回 (x_cm, y_cm, yaw_deg)；无效时返回 None
pose = (self.position_mm[0] / MM_PER_CM,
        self.position_mm[1] / MM_PER_CM,
        self.yaw % 360)
```

历史原因：原生雷达扫描驱动与定位管线维护在 legacy 分支（见 `Software/STRUCTURE.md`），main 分支统一走固件融合位姿。

### 3.2 Python 侧只做三件事（`LunaPre/sensor.py`）

```python
def coerce_pose(pose):        # L15：校验 (x,y,yaw) 有限且合法，防畸形报文变假原点
def _pose_wall_distances(pose, *, bounds_long_cm, bounds_short_cm):  # L36
    # 射线投射：从位姿向前/左/后/右与场地边界求交，返回最近墙距（毫米）
class Sensor:                 # L73：pose_provider 注入（真机 = bits.GetPose）
    def DirectDistance(self): # L92 → [前, 左, 后, 右] mm，策略当"雷达"用
```

接线在 `runtime.py:347`：`Sensor(pose_provider=bits.GetPose, bounds_long_cm=260, bounds_short_cm=200)`。旧代码里的 `lidar` 变量现在就是这个 `Sensor` 的别名。

### 3.3 场地坐标系与变换（`LunaPre/positions.py`）

- 场地 260×200cm，+X 为进攻方向，Home 点 `[-70, 0, 0]`；
- `FieldRobotPose()`（L791）：返回 `[x_cm, y_cm, yaw_deg]`，失效时 `POSE_NOT_FOUND=[0xFFF]*3`（**不重试、无副作用**，让策略自己降级）；
- `FieldBallPos() / FieldGoalsPos() / FieldChassisPos()`（L1488-1580）：机器人系 → 场地系，按 yaw 旋转：

```python
# positions.py:1572 —— 机器人系偏移 (dx, dy) 变换到场地系
fx = pose_x + dx * cos(yaw) - dy * sin(yaw)
fy = pose_y + dx * sin(yaw) + dy * cos(yaw)
```

- 视觉对定位的辅助：球门检测（机器人系）经上式转场地系，可用于粗校验位姿；`ShootWindow()` 在球门不可见时按位姿反推目标门方位（estimated goal）。

### 3.4 禁区守卫（策略不会"走进去出不来"）

`Positions` 内建禁区几何（默认 `x_limit=90, y_limit=70`，球门区宽 25，圆角 20）：

- `IsPoseInRestrictedArea()` / `RestrictedArea()`：圆角盒判定；
- `ProjectSafePose(pose)`：把目标点投影到禁区外；
- `Pos2Pos()` 路径穿禁区时自动生成中继点，沿禁区外缘走折线（`_navigate_waypoint`，L1784）。

---

## ⚙️ 4. Motion Control（运动控制）

### 4.1 分层：策略词汇 → 混控 → 串口

```text
策略:  FieldMoveVector / Pos2Pos / LockBallSlip        （场地系、语义动作）
         ↓
Car:   RobotMoveVector(SpeedX m/s, SpeedY m/s, SpeedZ deg/s)   （机器人系）
         ↓ 混控 + 限幅（MotionBackend，纯计算）
IceLoongBits.SetWheelSpeed(rpm×4) → 串口 0x04 → 固件闭环
```

### 4.2 全向轮混控（`LunaPre/motion/chassis.py:174`）

```python
def RobotMoveVector(self, SpeedX, SpeedY, SpeedZ):
    """机器人系移动：+X 前，+Y 左，+Z 逆时针（rad 用 deg/s）"""
    SpeedX, SpeedY, SpeedZ = self._motion_backend.filter_chassis_command(...)  # 限加速度
    rpm_per_mps   = 60 / (2π · WheelRadiusM)          # m/s → RPM
    rpm_per_degps = RobotRadiusM · rpm_per_mps        # deg/s → RPM
    planar = [                                        # 四轮顺序：左前/右前/右后/左后…
        (SpeedX - SpeedY) * rpm_per_mps,              #   见 config.Ports 映射
        (SpeedX + SpeedY) * rpm_per_mps,
        (SpeedX + SpeedY) * rpm_per_mps,
        (SpeedX - SpeedY) * rpm_per_mps,
    ]
    turn = [-SpeedZ * rpm_per_degps, -SpeedZ * rpm_per_degps,
             SpeedZ * rpm_per_degps,  SpeedZ * rpm_per_degps]
    output = self._motion_backend.allocate_wheel_mix(planar, turn, SpeedZ)
    self.SetMotor(output)                              # 限幅 → 斜坡 → 取整 → 串口
```

物理参数（`config.py` + `chassis.py`）：

| 参数 | 值 | 用途 |
| --- | --- | --- |
| `WheelRadiusM` | 0.029 m | 轮半径，线速度↔转速换算 |
| `RobotRadiusM` | 0.09 m | 旋转时轮心线速度半径 |
| `MaxWheelRPM` | 500 RPM | 单轮硬上限 |
| `motor_speed_k` | 1.3 | IceLoongBits 内部轮速增益（`SetWheelSpeed` 符号映射 `(-S1,-S2,S3,S4)×k`） |
| 轮序 | 左前1/左后2/右后3/右前4 | `cfg.Ports`，`SetMotor` 内重排 |

### 4.3 安全与平顺（`LunaPre/motion/motion_backend.py`）

| 方法 | 关键参数 | 作用 |
| --- | --- | --- |
| `clamp_motor_vector` | NormalizeWheelOutput | 超速时按峰值**等比缩放**（保持运动方向），而非逐轮砍 |
| `apply_wheel_slew_limit` | 1800 RPM/s | 轮速斜坡，防瞬间大电流 |
| `filter_chassis_command` | 平面 3.0 m/s²，角 450 deg/s² | 指令级限加速度（牵引力控制） |
| `turn_translation_scale` | wz≥120 deg/s → 平面×0.6 | 边转边移自动降速 |
| `allocate_wheel_mix` | preserve_twist（默认） | 平移+旋转同时饱和时联合分配：保姿态 / 保旋转 / 保平移三选一 |

### 4.4 场地系移动与朝向闭环

```python
chassis.FieldMoveVector(SpeedX, SpeedY, FacingAngle, KpW=...)  # 场地系速度 + 车头朝向闭环
chassis.FieldMoveAngle(MovingAngle, Speed, ...)                # 场地方向巡航
chassis.TurnTo(Angle)                                          # 阻塞转到 5° 内
```

朝向闭环要点（chassis.py:245）：IMU 不健康直接拒绝移动（fail-close）；朝向误差用 `KpW=2.0`（或 `Yaw_PID(2.3, 0.08, 0.05)`）；误差 `< Settings.Motion.ErrorRange(10°)` 时重置 PID 防超调。

### 4.5 执行机构（`chassis.py` 的 `Peripherals`）

```python
peripheral.ShootBall()   # SetIO(ElecMagnet=3, 0) 释放电磁铁踢球；真机 0.3s 冷却
peripheral.Dribble(0.85) # SetIO(Dribble=4, 0.5) 开运球器；0.0 关闭（状态缓存防重复写）
```

底层对应串口 `KICK(0x05)`（力度 1-4，默认 4）和 `SET_DRIBBLE_SPEED(0x06)`（0.0-1.0）。

### 4.6 到点控制 `Pos2Pos`（positions.py:1651）

非阻塞"移动到场地某点"的通用接口，策略最常用：

- 速度上限按刹车距离算：`v = sqrt(2·a·d)`（`BRAKE_ACCEL=0.9 m/s²`），到点自动减速；
- PID：`Kp=0.011, Kd=0.00015`，输出限 0.65 m/s；
- **位姿失效即摩斯码告警 + 停车**——定位挂了绝不盲走；
- 路径穿禁区自动绕行（见 3.4）。

---

## 🧠 5. Strategy（策略）

### 5.1 主循环骨架（所有策略文件同构）

```python
# offence.py:667 —— 每台机器人一个进程，30ms 一帧
def main():
    try:
        while True:
            OffenceStep()
            time.sleep(OFFENCE_DT)   # 0.03s
    finally:
        OffenceStop()                # safe_stop：关运球器 + 停车
```

`src` 下可用的策略入口：`offence.py`（进攻，当前主力）、`defence.py`（防守+守门员）、`Hyperion.py` / `atlas.py`（射门评分单机策略）、`20260831.py`（入门状态逻辑示例）。`gameplan.py` 是**半成品草稿，含未定义变量，不能直接跑**。

### 5.2 进攻优先级链（`offence.py: OffenceStep`，L608）

```python
def OffenceStep():
    ball = UnitedPosition.RobotBallPos()          # BALL_HELD / BALL_NOT_FOUND / 坐标
    if _shot_release_active():                    # ① 刚射完门：倒车剥离，别压球
        return _shot_release_step()
    if ball != BALL_HELD:
        if 对手持球(ball):                         # ② 丢球且敌人贴着最后球点 → 封堵射门线
            return _block_opponent_shot(...)
    if ball == BALL_NOT_FOUND:
        if 最近 0.35s 见过球:                      # ③ 短时记忆，继续追
            return _direct_chase_ball(recent_ball, stale=True)
        return Pos2Pos(search_home)               # ④ 回 Home+20cm 巡航搜索
    if ball != BALL_HELD:
        return _lock_or_chase_free_ball(ball)     # ⑤ 追自由球 / LockBallSlip 抓球
    return _controlled_ball_step(pose)            # ⑥ 持球推进 + 射门决策
```

对手持球判定（`_opponent_ball_observation`，L270）：丢球后**记忆最后球点 1.2s**，若敌车距该点 ≤32cm 判定"对手持球"——这是没有全局观察者时最实用的球权推断。

### 5.3 射门门槛阶梯（`_controlled_ball_step`，L511）

持球后按"进攻纵深 `progress = ATTACK_DIR * x`（cm）+ 横向 |y| + 航向误差"决定射还是继续推：

```python
if progress < -45 and |y| >= 58:  corner_recover        # 死角回中场 x=85
if progress < 0:                  own_half_carry        # 本方半场慢速带球
if progress >= 24 and |y| >= 34:  Slipsideshot()        # 边路溜边下底
if progress >= 72 and |y| <= 20 and 背向误差 <= 28°:      back_shot  # 背身射门

# 直射阶梯（太宽 |y|>69.75 永不射）：
progress >= 38 and |y| <= 12 and 航向误差 <= 46°  → open_goal
progress >= 65               and 航向误差 <= 70°  → quick_zone
progress >= 50               and 航向误差 <= 70°  → pressure_zone
progress >= 38               and 航向误差 <= 36°  → opportunity
progress >= 35               and 航向误差 <= 25°  → fast_attack_window
# 都不满足 → advance_lane：0.59/0.47 m/s 推进，speed_y = clamp(-y*0.009, ±0.40)
```

射门动作 `_fire_now()`（L118）：持球消抖 0.18s + 射门冷却 1.2s 双保险 → `Dribble(0.85)` + `ShootBall()` + 0.18s 倒车剥离。进球后特判"球已进网"（场系 x≥108），退到 x=46 防止把球压在门里。

### 5.4 防守优先级链（`defence.py: RuleDefenceStrategy.step`，L116）

```text
① 出界恢复 avoid_wall     |x|>半长-30 或 |y|>半短-30 → ProjectSafePose 拉回；卡住 1.5s 放弃
② 球不可见 → 回门线固守点 [-guard_x, 0]
③ 持球 → _clear_ball 解围：瞄 x=±(半长-20)，航向误差<10° 时 0.82 m/s 冲 + ShootBall（0.8s 冷却）
④ 球门正中死球（深入 ≥半长-34 且 |y|≤34）→ 封门线 (±58, ∓30)
⑤ 边路死球 → 站 (guard_x, ball_y*0.28)
⑥ 敌车距球 48cm 内 → 争抢封堵站位（球后 62cm，防 push 犯规走对侧肩 ±44）
⑦ 球距 ≤88cm → challenge：LockBallSlip 主动抢球
⑧ 球距 ≤136cm → press：前压到球后 62cm
⑨ 球距 ≤88cm 且在己方半场 → intercept：站球后 34cm、y=球y*0.75
⑩ 兜底 → choose_defence_cover 封挡覆盖点（见第 7 节）
```

球是动的，所以防守判断用**预测落点**代替当前球点：`UnitedPosition.PredictBallLanding()`（`BallLandingPredictor`，0.45s 视界，EMA 测速，置信度随观测年龄衰减）。

### 5.5 全队共用技能（`BasicFuc.py`）

| 函数 | 行号 | 说明 |
| --- | --- | --- |
| `lockball.LockBallSlip()` | L210（全局单例 L301） | **抓球控制器**：三路 PID 把球控到机体系 `[8.5, 0]`；朝向误差 ≥70° 先原地转；接近时走 `v=sqrt(2·a·d)` 制动曲线（0.6 m/s²）防把球顶飞；视觉闪 0xFFF 保留 0.18s 旧坐标，跳变 >45cm 需连续 2 帧确认 |
| `TurnTo_with_ball(angle)` | L312 | 持球转向：未持球先抓球，持球后**绕球公转**（半径 0.6）对准目标，不能原地自转（会甩飞球） |
| `Slipsideshot(attack_dir)` | L352 | 溜边下底：贴边 |y|=68 推进 → 底部瞄 `[±130, ∓18]`，航向误差 ≤18° 射门 |

工具函数在 `LunaPre/strategy_tools.py`：哨兵值常量、`clamp / angle_error_deg / distance / valid_pose`、统一安全停 `safe_stop()`。

---

## 📡 6. Communication（通信）

### 6.1 主干：RPi5 ↔ IceLoong 运动控制器（串口协议）

`utils/IceLoongBits.py`，115200 8N1，设备 `/dev/iceloong`。命令表（`Commands`，L17）：

| 命令 | 值 | 参数（struct 小端） | 方向 |
| --- | --- | --- | --- |
| HAND_SHAKE | 0x01 | - | 心跳 |
| SET_ROOM_SIZE | 0x02 | `<ff` 横,纵 mm | 告知场地尺寸 |
| GET_POSE | 0x03 | 响应 `<ffffff`：yaw,pitch,roll,x_mm,y_mm,z_mm | **定位输入** |
| SET_WHEELS_SPEED | 0x04 | `<ffff` 四轮 RPM | 电机输出 |
| KICK | 0x05 | 1 字节力度 1-4 | 踢球 |
| SET_DRIBBLE_SPEED | 0x06 | `<f` 0.0-1.0 | 运球器 |
| GET_REFEREE_UNLOCK_PIN | 0x07 | 响应 1 字节 | **运动权限门** |
| MORSE_PLAY | 0x08 | ≤23 字节 ASCII | 状态灯播报（唯一人机反馈） |
| LINK_SEND / LINK_GET | 0x09/0x0A | flag + 长度 + payload（≤224B） | **多机无线电** |
| GET_DRIBBLE_CURRENT | 0x0B | 响应 `<f` A | 运球器电流（判断是否咬住球） |
| GET_BATTERY_VOLTAGE | 0x0C | 响应 `<f` V | 电量 |

帧格式与自愈机制：

```text
批量帧 = 0x00 头 + 命令字节流 + 0x00 尾；响应 id = 命令 id | 0x80

后台命令线程 ≈50Hz：每周期必发 SET_WHEELS_SPEED + SET_DRIBBLE_SPEED（持续刷新），
然后轮询 GET_POSE / 裁判引脚 / 电流 / 电压，最后单独收 LINK_GET。
串口出错 → 关口 → 0.3s 重开；连续错 5 次标记线程死亡；
runtime 看门狗每 1s 查 IsThreadAlive()，死了自动 RestartThreadIfNeeded()。
```

> 记住这个模式：**策略改速度只是改了线程里的一个快照值，真正发包的是 50Hz 后台线程**——所以控制频率与串口频率解耦，丢一帧命令不会停机。

### 6.2 裁判系统（`LunaPre/referee.py`）

- 线上协议极简：一行 ASCII `PLAY` 或 `STOP`；
- 两种输入源（runtime.py:93 自动选择）：环境变量 `ROBOCUPX_REFEREE_PORT` 指定裁判串口（115200），否则回退 Bits 解锁引脚 `IoRefereeProvider`；
- **fail-closed**：断线 = STOP，绝不自行开跑；
- `runtime._motion_permission()`：`CanMove()` = 裁判解锁 且（调试环境变量 `ROBOCUPX_DEBUG` 或默认流程）——这就是为什么机器人上车不动先查裁判线。

### 6.3 多机通信（三条通道）

| 通道 | 文件 | 特点 | 用途 |
| --- | --- | --- | --- |
| **Bits 无线电 LINK** | IceLoongBits.py L770-798 | ≤224 字节，可附带 24B 本机位姿（flag 0x01）；`GetPeerPose()/GetPeerYaw()` | **真机首选**：队友位姿共享 |
| WiFi TCP | utils/ReasonBeacon.py（MisakaNetwork） | 短连接 TCP，本机 IP 自动探测；端口等配置在 `Settings.Network`（**含密码，勿外传**） | 调试、状态广播 |
| BLE 帧 | LunaPre/communication.py | 10 字节定长帧 `0x23 … 0x42`，坐标正负拆字节；角色+状态+坐标 | 备用方案 |

当前 main 分支的角色分配**没有运行时调度器**：多机同场时靠"每台机器人启动前决定跑哪个策略文件"（systemd 注册 offence 或 defence），或按机器人 ID 约定（候选策略 `candidate_coordinated_lanes.py` 按 ID 奇偶分 attacker/defender）。跨机协同需要的队友位姿从 `GetPeerPose()` 拿。

### 6.4 OTA（远程维护）

`utils/ota_client.py`（模型/驱动：Hailo HEF、.deb 驱动、DTB，SHA256 校验 + .bak 回滚）和 `utils/ota_updater.py`（git 代码级更新，保留最近 5 份备份）。服务器地址在队内配置中维护，不写入公开文档。详见 `Software/docs/OTA_GUIDE.md`。

---

## 🥅 7. Goalkeeper / Attacker Logic

### 7.1 守门员：不是独立文件，是 defence 的一个模式

`src` 里没有 `goalkeeper.py`。守门员行为完全由 `defence.py: RuleDefenceStrategy` 承担（该文件 docstring 就写着 "goalie"）。核心封挡点计算：

```python
# defence.py:28 —— 守门员封挡覆盖点（场地系）
def choose_defence_cover(ball_field, attack_dir, field_short=200.0):
    by = ball_field[1]                      # 球的横向位置
    guard_x = -attack_dir * 58.0            # 门线前 58cm 固守纵坐标
    max_y  = min(field_short/2 - 32, 58)    # 横向活动上限

    if abs(by) >= 45:                       # 边路来球 → 跟随 y=球y*0.85
        return "cover_sideline_shot", guard_x, clamp(by*0.85, -max_y, max_y)
    if abs(by) <= 18:                       # 正面直射 → 半程拦截 y=球y*0.5
        return "cover_direct_shot", guard_x, clamp(by*0.5, -22, 22)
    if by > 0:                              # 斜向弹墙 → 守近门柱肩位 ±36
        return "cover_wall_shot", guard_x, min(max_y, 36.0)
    return "cover_wall_shot", guard_x, max(-max_y, -36.0)
```

"扑救"的本质：**提前站到射门线上**，而不是反应式扑救。辅助手段：

- `PredictBallLanding()`（0.45s 视界）预测球路 → 拦截点提前量；
- 门线死球封堵 `(±58, ∓30)`；持球解围（瞄准 `x=±(半长-20)` 大脚 + ShootBall）；
- 角度兜底：攻方持球时，`offence.py:_block_opponent_shot`（L344）会让进攻机器人也参与封堵射门线（对手-本方球门连线上站 42cm standoff）。

### 7.2 进攻逻辑（attacker）

进攻机器人的完整决策树见 5.2/5.3。设计意图总结：

1. **球权推断先行**：看不见球 ≠ 没事做，1.2s 球点记忆 + 敌车距离 → 该封堵就封堵（进攻方自带防守分支）；
2. **射门是"够条件才射"**：阶梯式门槛（纵深/横向/航向误差），宁可多带一步也不盲射；
3. **边路优先**：中路拥挤，progress≥24 且 |y|≥34 走 `Slipsideshot` 下底传中路线；
4. **机器人系→场地系全程贯通**：持球推进用 `FieldMoveVector(…, goal_angle)` 保持车头对门，横向速度 `clamp(-y*0.009, ±0.40)` 自动向中路修正。

### 7.3 角色分配现状

```text
赛前约定（当前做法）：
  机器人 1 → systemd 启动 src/offence.py   （attacker）
  机器人 2 → systemd 启动 src/defence.py   （defender + goalkeeper）
运行时换角色：尚无实现（gameplan.py 是未完成的草稿方向）
```

---

## 🔑 8. 关键函数速查表

| 模块 | 函数 / 方法 | 位置 | 一句话 |
| --- | --- | --- | --- |
| 视觉 | `UnitedVision.BallDetection` | Vision.py:605 | 多相机球检测融合 + 距离优先选球 |
| 视觉 | `UnitedVision.Pixel2CM` | Vision.py:249 | 像素→机器人系 cm（标定投影） |
| 视觉 | `UnitedVision.GoalDetection` | Vision.py:472 | 蓝/黄球门机器人系坐标 |
| 视觉 | `BlobTracker.track_frame` | hybrid/blob_tracker.py:117 | HSV 色块球跟踪（RPi5 主力） |
| 视觉 | `FusionEngine.update_yolo/update_blob` | hybrid/fusion.py:208/254 | YOLO+Blob+Kalman 融合 |
| 视觉 | `ModernCalibration.pixel_to_cm` | modern_calibration.py:113 | 去畸变+单应投影 |
| 定位 | `IceLoongBits.GetPose` | IceLoongBits.py:620 | 固件融合位姿（cm, deg） |
| 定位 | `Sensor.DirectDistance` | sensor.py:92 | 四向墙距（mm，射线投射） |
| 定位 | `Positions.FieldRobotPose` | positions.py:791 | 场地位姿，失效返回哨兵 |
| 定位 | `Positions.FieldBallPos` | positions.py:1545 | 球的场地系坐标（喂预测器） |
| 定位 | `Positions.ProjectSafePose` | positions.py:2113 | 禁区外投影 |
| 运动 | `Car.RobotMoveVector` | chassis.py:174 | 全向混控（m/s, deg/s） |
| 运动 | `Car.FieldMoveVector` | chassis.py:245 | 场地系移动+朝向闭环 |
| 运动 | `MotionBackend.allocate_wheel_mix` | motion_backend.py:161 | 平移/旋转饱和联合分配 |
| 运动 | `Peripherals.ShootBall / Dribble` | chassis.py:369/381 | 踢球 / 运球器 |
| 运动 | `Positions.Pos2Pos` | positions.py:1651 | 非阻塞到点（刹车曲线+绕禁区） |
| 策略 | `OffenceStep` | offence.py:608 | 进攻主决策（6 级优先级） |
| 策略 | `_controlled_ball_step` | offence.py:511 | 持球推进 + 射门门槛阶梯 |
| 策略 | `RuleDefenceStrategy.step` | defence.py:116 | 防守/守门员 10 级优先级 |
| 策略 | `choose_defence_cover` | defence.py:28 | 守门员封挡覆盖点 |
| 策略 | `lockball.LockBallSlip` | BasicFuc.py:210 | 抓球 PID（全队共用单例） |
| 策略 | `TurnTo_with_ball` | BasicFuc.py:312 | 持球绕球转向 |
| 策略 | `Slipsideshot` | BasicFuc.py:352 | 溜边下底射门 |
| 策略 | `UnitedPosition.ShootWindow` | positions.py:1305 | 射门窗口角度求解（含遮挡剔除） |
| 策略 | `Positions.PredictBallLanding` | positions.py:1581 | 0.45s 球落点预测 |
| 通信 | `IceLoongBits` 命令线程 | IceLoongBits.py:140 | 50Hz 批量命令 + 自愈 |
| 通信 | `IceLoongBits.SendLinkData / GetPeerPose` | IceLoongBits.py:770/785 | 多机无线电 |
| 通信 | `SerialRefereeProvider` | referee.py:84 | 裁判 PLAY/STOP 串口（fail-closed） |
| 通信 | `Communication.BuildFrame / ParseFrame` | communication.py:112/130 | BLE 10 字节帧编解码 |

---

## 🚀 9. 部署与配置（树莓派 5 实操）

### 9.1 上电自检顺序

1. udev 规则生效，`/dev/iceloong` 存在（`scripts/udev-gen.sh`）；
2. `config.json`：`RoboInfo.Bit="IL"`；视觉按算力选 `Rec="AI"`（带 Hailo）或 `"HV"` + `Vision.Profile="rpi5"`（裸 RPi5）；
3. 相机标定文件 `CalibrationData{0,2,4,6}.npz` 齐全（pixel2cm_v2 格式）；
4. 裁判线/解锁引脚连通（否则 `CanMove()` 永远 False，这是**设计行为不是 bug**）。

### 9.2 启动策略

```bash
# 注册开机自启（真机标准方式）
bash scripts/install_system_service.sh src/offence.py

# 手动前台跑（调试）
venv/bin/python src/offence.py
```

### 9.3 常用调试入口

- Web 控制面板：`python3 src/control_panel.py`（0.0.0.0:8080）——相机画面、标定、手动控制、遥测；
- 视觉单测：`python -m vision_utils.Vision` 会独立起视觉 UDP 服务（127.0.0.1:5005）；
- 串口协议回归：`src/tests/test_iceloong_bits_protocol.py`；
- 运行日志在 `log/`；视觉数据/标定在 `ReasonData/data/`。

### 9.4 现场排障速查

| 症状 | 先查 |
| --- | --- |
| 机器人不动 | 裁判解锁引脚 / `CanMove()`；IMU 健康；`ROBOCUPX_DEBUG` 只在调试台用 |
| 位姿乱跳 | 固件定位源（GET_POSE）；`coerce_pose` 是否拒绝；场地尺寸 SET_ROOM_SIZE 是否下发 |
| 球时隐时现 | 曝光是否锁定（`ExposureMode=1`）；标定文件是否匹配当前相机口 |
| 走直线却歪 | 混控轮序 `cfg.Ports`；`motor_speed_k`；MaxWheelRPM 是否被斜坡吃掉 |
| 视觉卡顿 | RPi5 是否误开了 YOLO（rpi5 档应 `yolo_enabled=False`）；进程是否被限频 |

---

## ⚠️ 10. 隐私与维护约定

1. **本文与后续 PR 不得包含**：Wi-Fi SSID/密码、内网 IP、OTA/服务器地址、个人账号、真实姓名。文档里用 `<占位符>`，实际值放队内私有配置。
2. 配置文件（`config.json`）提交仓库前检查 `Settings.Network` 等敏感段。
3. 改策略参数前先读 `src/STRATEGY_CODE_STYLE.md`；关键常量（射门阶梯、guard_x 等）都有对应 pytest 回归测试，改完跑 `venv/bin/python -m pytest`。
4. 行号会漂移：引用代码请用"文件 + 函数名"，不要只写行号。
5. 模拟器（SIM/XV）与 MLP 分支的架构另有文档（[sim_software_integration_analysis.md](./sim_software_integration_analysis.md)、[software_mlp_dm2325_architecture_2026.md](./software_mlp_dm2325_architecture_2026.md)），不要混入本文。
