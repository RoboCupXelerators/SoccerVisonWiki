# 视觉与定位

视觉层是机器人唯一的"看世界"入口：四路 USB 相机采图，Hailo-8 上跑 YOLO 检测球、球门和对手底盘，
再由后处理把像素框投到机体系厘米坐标；另有独立的场地线定位求解器用白线/中圈反推场地位姿，
作为下位机 ESKF 之外的第二来源。本页讲清三条链路——**相机接入**、**检测与投影**、**场地线定位**——
以及它们各自的失效边界。

## 一页速查

| 问题 | 答案 | 代码位置 |
| --- | --- | --- |
| 相机怎么接入 | 4 路 UVC，640×480@30 MJPG，逻辑槽位 0/1/2/3 = 后/左/前/右 | `vision_utils/PreProcess.py` |
| 检测在哪跑 | Hailo-8（`ArisuIntelligence`，默认 `ArisuModel_v1.2s.hef`）或 Jetson TensorRT（`TunaIntelligence`，默认 `ArisuModel_v2.2n.engine`） | `vision_utils/ArisuIntelligence.py`、`TunaIntelligence.py` |
| 后处理入口 | `UnitedVision`：球/底盘/球门三线程 + 场地线定位线程 | `vision_utils/Vision.py` |
| 跨进程怎么取视觉 | 本地共享视觉服务（默认 `127.0.0.1:5007`，HTTP） | `vision_utils/shared_vision.py` |
| 场地线定位 | `FieldLocalizer` 拟合 + 独立 spawn 子进程 + POSIX 共享内存传帧 | `vision_utils/field_localizer.py`、`field_localize_worker.py` |
| 视觉位姿怎么用 | `GetVisionData()["vision_pose"]` → `Sensor` 仲裁 → `FieldRobotPose()` | `LunaPre/vision_link.py`、`LunaPre/sensor.py` |
| 默认开着吗 | 场地线定位默认**关**（`Vision.FieldLocalizeEnabled=False`） | `ReasonData/config.py` |

!!! note "先结论：定位默认不是视觉"
    2026-12-06 起，生产配置默认 `Vision.FieldLocalizeEnabled=False`、`PoseSource="bits"`，
    场地线定位只在显式开启或纯视觉比赛配置里运行。视觉的主要职责仍是球/门/车检测；
    把 `vision_pose` 当作"另一个传感器"而不是"新的定位系统"，排查思路会清楚很多。

## 相机接入与采集

### 四路相机与逻辑槽位

`Vision.CamPorts` 默认 `[0, 2, 4, 6]`，是**逻辑相机 ID / 设备号**；槽位顺序固定为
`0=后、1=左、2=前、3=右`，标定文件、录像 ID、方向换算全部以这套槽位为准。
标定页的相机编号也读取 `Vision.CamPorts`，旧 `VisionVals` 不再覆盖新配置（#107）。
采集在 `PreProcess.VisionPreUntil` 里完成，不在 `Vision.py`：

```json
"Vision": {
  "CamPorts": [0, 2, 4, 6],
  "ExposureMode": 1,
  "ManualExposure": 68,
  "CalibrationFolder": "Calibration"
}
```

- **打开**：`InitCam()` 逐路 `_open_capture()`，V4L2 设 MJPG、宽高、帧率；
  `CAP_PROP_BUFFERSIZE=2` 是刻意设的——驱动默认排 4 帧，读帧一卡就会持续读旧帧
  （现场实测最新帧中位 121 ms、最坏 1.4 s），2 帧兼顾"不读旧帧"和"不丢帧率"。
- **曝光**：`ExposureMode=1` 是先自动测光再锁定手动快门（`ManualExposure=68`）；
  四路 V4L2 设备各占一个 fd，`InitCam()` 用线程池并发测光，避免启动时间叠加。
- **读帧**：`ReadCams()` 为每路相机起独立线程（`CamRead-0..3`），读到新帧立即写
  `Frames[slot]` / `FrameTimestamps[slot]` 并 `set()` 事件；不再用旧的 `pool.map` 栅栏，
  消灭四路相机约 28 ms 的相位差。下游推理与定位只认 `FrameTimestamps` 判断"这路有没有新帧"。
- **输出**：`GetVisionData()` 是面板与策略共用的语义快照（球、底盘、球门、`vision_pose`、
  `visual_boundary`、内参），单位 cm、机体系；`Vision.py` 直接运行时还会起本地共享视觉服务和
  兼容用的 UDP `5005`（消息）、`5006`（位姿）。
- **识别卡状态**：快照新增 `hailo` 字段（`state` 为 `starting`/`ready`/`lost`/`reconnecting`，
  `reason` 为失败原因）；非 Hailo 后端为 `None`。策略端只在状态变化时在终端提示一次
  「Hailo 掉线 / 正在重连 / 已恢复」，并写入运行档案。
- **USB 掉线提示**：策略进程（Linux + IL）运行 `utils/usb_watch.py::UsbWatch`，监听内核插拔事件，
  报出掉的是后/左/前/右哪一路摄像头、CH340 串口还是整个摄像头 hub，恢复时报断开时长；
  启动时未接上的也报。摄像头还在但不出画面不算 USB 掉线。只负责提示，不参与重连。

### 稳定设备路径与单路重连（#44/#85）

USB 相机断开后 Linux 可能把 `/dev/video2` 变成 `/dev/video3`。采集侧不扫其他视频节点、
不猜方向，而是按**物理路径**解析：

- `PreProcess._resolve_capture_index()` 用 `/dev/v4l/by-path/*<片段>-video-index0` 找当前
  `videoN`；片段来自 `VisionVals.CameraUsbPaths`，缺省是内置的 `usb-0:2.x/0:1.x` 映射。
- 另一种写法是 `Vision.CameraDevices`（见 `docs/CAMERA_STABLE_PATHS.md`）：键为逻辑 ID，
  值为 `by-path`/`by-id` 下的完整路径；无效路径留空槽并报错，不回退数字端口。
- **单路恢复**：某一路连续读帧失败约 2 s 后，`reopen_camera_slots()` 只释放、重开该路，
  失败重试间隔至少 5 s；其余相机继续采集，恢复后回到原槽位。四路**同时**失败满
  `CameraReopenAfterSec`（默认 2 s）才走整体 `reopen_cameras()`，冷却 5 s；重开沿用
  这次实际打开的参数（分辨率/帧率/后端/曝光），V4L2 与 GStreamer 两条路径都支持。

!!! warning "稳定路径只解决设备编号变化"
    `by-path` 修复的是软件恢复，不修供电、线材、USB 带宽或过热。四路同型号相机可能没有
    唯一序列号，换 USB 插口后必须重新核实映射；不要把稳定路径写进 `CamPorts`。
    该功能当时的测试用的是内存相机桩，数小时稳定性与恢复时间仍要在整机上验收（待验证）。

## 推理：Hailo-8 上的 YOLO

### 后端选择

`RoboInfo.Rec` 决定后端，注册表在 `vision_utils/__init__.py`：

| Rec | 类 | 平台 | 说明 |
| --- | --- | --- | --- |
| `AI` | `ArisuIntelligence` | Pi 5 + Hailo-8、Jetson | 默认模型 `ArisuModel_v1.2s`，`batch=4` |
| `TI` | `TunaIntelligence` | Jetson（TensorRT） | 默认 `ArisuModel_v2.2n.engine`（480×640、batch 4、FP16、内置 NMS）；旧的 1.2s TensorRT 配置（`_LEGACY_JETSON_ENGINES`）自动改用 v2.2n，旧 `.engine` 已移出仓库；`v2.0n`/`v2.1n` 引擎仍可显式选择做回退对照 |
| `XV` | `XeleratorVision` | Unity/SIM 视觉 | 模拟器图像路径 |
| `SY` | `LunaIntelligence` | 仿真 YOLO | 每路相机独立线程取 MJPEG 并拼完整 JPEG 帧，一路断流不影响其余路（#104） |
| `BB` | `BlobBased` | 无加速器兜底 | 纯 HSV 色块 |

`AI` 依赖 `hailo_platform`；依赖缺失时注册表会降级到 `BlobBased` 并置
`BACKEND_STATUS.degraded=True`，不会让视觉进程起不来。这是"能跑"的兜底，
不要把降级当正常配置用。

### 零拷贝与异步流水线

`ArisuIntelligence` 内部是四条线程：模型初始化（含失败重试）、预处理、提交推理、收集后处理。

- **输入缓冲池**：6 组 × 4 路预分配 `640×640×3` RGB 缓冲，环形复用；
  对 640×480 源帧把 `BGR→RGB` 直接写进 `[80:560, :]` 的切片，
  上下补零即 letterbox，零 resize、零额外分配。
- **事件驱动预处理**：任意相机到新帧就立即提交，只等同时到达的微批（batch=1 或更小批），
  不再等四路对齐，消除约 28 ms 的相位差等待。
- **队列**：`YOLOQueue` 深度 1（只留最新帧，杜绝旧帧排队 20 ms）；
  `InferJobQueue` 深度 2，让 Hailo 芯片异步流水（现场记录 ~100 inf/s，`InferMs≈17.6 ms`）。
- **增量槽位融合**：`_slot_*_outputs` 按槽位缓存；本批没包含的相机，其检测结果
  在 0.15 s 内保留，避免单路稀疏到达时其他相机的有效目标被清空。
- **容错**：连续超时会重扫 Hailo PCIe（`rescan_hailo_pcie`），**一次没找回就立刻重绑 host
  控制器**（`rebind_hailo_host_controller`），不再等第二轮重扫；Hailo runtime 失效后
  不复用旧 context，改为重建模型。掉线后旧连接 **3 s** 还关不掉时，视觉进程 `os._exit(1)`，
  由 `xel-vision` 单元 `RestartSec=1` 拉起（原来 HailoRT 会一直卡在关闭旧连接）。输出框坐标带 `_bbox_coordinate_spaces`，
  面板不会把上一批框画在新帧上。

> 以上恢复流程只在假设备/单元测试里走过掉线、重连与恢复，**没有在真 Hailo 上验收**；它只缩短恢复时间，不防掉线。

!!! warning "ROI 局部精炼：文档与当前工作树的差异（待验证）"
    `README.md` 记录 "复用缓冲 + ROI 局部精炼加速 10.2–12.6×" 与离屏微基准
    `ROI_REFINE mean=0.21 ms`；但当前工作树 `ArisuIntelligence.py` 中没有对应实现，
    `_refine_ball_bbox_for_overlay` 只出现在 `src/tests/` 与 `reports/` 的源码快照里。
    引用这组加速数字前，先确认所在分支/固件版本。

## 附：hybrid 管线（历史设计，当前工作树未启用）

!!! warning "本节不是当前分支可用功能"
    当前工作树 `src/vision_utils/__init__.py` 的 `_BACKENDS` 只有 `AI / TI / XV / SY`，
    没有 `HV`；`vision_utils/hybrid/` 目录只出现在站内带注释源码快照与 RPi5 架构文档里。
    下面内容用于理解当时的快照设计，接入前先确认目标分支是否真的包含 `hybrid/`、`RoboInfo.Rec="HV"`
    与 `Vision.Profile` 配置。

`vision_utils/hybrid/` 是当时设计的另一条检测路线：**低频 YOLO 找球 + 高频 HSV Blob 守球 + Kalman 融合**，
用少量算力换 30–60 Hz 的球位输出。它不出现在 `UnitedVision` 的队列接口里——`HV` 有自己的
`HybridVision` 装配器，产出 `VisionOutput`（`ball_pos_cm`、球速、置信度、四路 bbox 缓存、
球门/底盘），字段语义与 `UnitedVision` 的视觉快照对齐。三条线程各有一个 `RateGate` 定频：

| 线程 | 频率 | 职责 |
| --- | --- | --- |
| `_tracker_loop` | `tracker_hz`（60 orin / 30 rpi5） | 每路相机 `BlobTracker.track_frame`，只在 ROI 或整幅里找橙色球 |
| `_yolo_loop` | `yolo_hz`（20 / 12 / 关闭） | `AdaptiveFrameDistributor` 选帧 → `YoloDetector.detect_batch` |
| `_output_loop` | `output_hz`（60 / 30） | `FusionEngine.output()` 发布 `VisionOutput` |

`profiles.py` 的三档预设（`Vision.Profile`）：

| 档位 | capture / output | YOLO | 说明 |
| --- | --- | --- | --- |
| `orin`（默认） | 60 / 60 Hz | 20 Hz、batch 4 | 最高算力档，ROI 放大 2.0 |
| `cuda` | 60 / 60 Hz | 12 Hz | 有 GPU 但资源有限 |
| `rpi5` | 30 / 30 Hz | **关闭** | 裸 Pi 5 跑不动 YOLO，退化为纯 Blob+Kalman；`camera_min_yolo_hz=1.0` 留一点外部加速器纠正余量 |

- **Blob**（`blob_tracker.py`）：HSV `H=5–15, S=128–255, V=150–255`；`min_area=80`、
  填充率 ≥0.35、长宽比 ≤1.9、贴边 3 px 丢弃；置信度 = `0.45·fill + 0.35·aspect + 0.20·area`；
  物理合理性门限为 `robot_x ≥ −10`、`|y| ≤ 180`、距离 ≤320 cm，超出的色块直接拒绝。
  YOLO 命中后 `reset_roi()` 在球框外扩 `roi_scale=2.0` 的方形窗口，Blob 只在窗口内搜索；
  连续丢失超过 `tracker_lost_ms=120` 才清 ROI 回全幅搜索。
- **Kalman**（`kalman.py`）：状态 `[x, y, vx, vy]` 常速模型，`process_var=360`、
  `measurement_var=50`，量测噪声按置信度放大（`R/conf`），低置信度量测被弱化；
  `dt` 夹在 1 ms–250 ms，防时间戳跳变导致状态发散。
- **融合**（`fusion.py`）：YOLO 与 Blob 统一进一个 `BallKalman`；丢失 120 ms 内用
  `forecast()` 外推并按时间线性衰减置信度；Blob 量测置信度 ×0.85；跨相机切换罚 14 cm，
  防止球"瞬移"到另一路的误检上；速度 <35 cm/s 判静止、>420 cm/s 判无效；底盘观测按
  18 cm 去重。
- **调度**（`scheduler.py`）：每路相机保留最低 `min_hz=4` 的"瞥一眼"预算，某路报过球后
  临时升到 `focus_hz=20`、保持 250 ms（focus 分数每次事件 ×0.75 自然冷却）；
  每拍最多 `max_frames_per_tick=4` 帧，优先级为 focus > 分数 > 固定前相机 > 最久未选。

## 后处理：检测结果如何变成机体系坐标

`UnitedVision` 消费推理后端的三类队列（`BallQueue` / `ChassisQueue` / `GoalQueue`，
均为 size=1 只留最新），由三个后台线程分别转成机体系坐标。

### 三维相机模型定位

`vision_utils/camera_model.py` 是唯一投影入口：fisheye 内参（OpenCV equidistant，
k1–k4）+ AprilTag 标定的外参（相机→机体系旋转、光心位置）。对检测框：

- 框底边中心像素 → 地面平面 `z=0` 的交点，得到接触点（球心用 `z=R` 球的中心平面）；
- 球/底盘按"已知尺寸的张角"给斜距，与平面交点按像素噪声加权融合；
- 两路估计冲突超过 `CONFLICT_CHI=3` 时退回尺寸法单解。

2026-12-30 起的补充（`36c1663`、`7f7a0be`）：

- 冲突不再只有“平面”与“尺寸”两种结论：若完整**竖直轮廓**（上下切线）与平面球模型一致、只有水平方向被拉宽，判为横向运动模糊，放大尺寸法的 σ 而不把距离拉短；竖直切线明显不符才继续当作遮挡/影子合并走尺寸法。`chi` 现在按 `|ln(d_plane/d_size)|` 与联合 σ 计算，过渡带 `CONFLICT_CHI-1 .. CONFLICT_CHI` 内做对数空间加权，而不是在 3σ 处跳变。
- 每个球检测元组的最后一项新增 `sigma_cm`（按自身距离与 `sigma_log` 估算，下限 0.5 cm），多相机融合按它加权。

**没有新标定就跳过该路检测**——不再退回经验估距：宁可这帧"没看到球"，也不让错误
坐标进入策略。`no_extrinsics`、`CalibrationErrors` 都会出现在状态里。

### 球检测与选优

`BallDetection()` 的要点：

- 面积小于 `MIN_BALL_BBOX_AREA=40 px²` 的框丢弃；被画面边缘裁切的框不能参与测距；
- 多候选不是只比置信度，而是"距离优先 + 连续性 + 置信度修正 + 裁切惩罚"：

```python
score = robot_dist                      # 越小越好：偏好近球
score += continuity * 0.4               # 与上一帧位置的连续性
score -= confidence * 5.0               # 置信度只是辅助项
score += 1000.0 if clipped else 0.0     # 边缘裁切框几乎必然抢错，重罚
```

- 丢球后位置保持 `ball_hold_seconds=0.25`，避免 1–2 帧漏检让坐标瞬间归零；
- 超过 `DETECTION_MAX_AGE_S=0.5` 没有任何新推理结果，`GetVisionData()` 整体
  按"没看到"发布（球 `[0,0]`、门 `None`），防止 Hailo 掉 PCIe 后策略继续追一个
  不存在的旧球（philia 现场就出现过追 53 cm 外不存在的球撞墙）。
- **子像素 + 多路同时刻融合**（`7f7a0be`）：候选按原分数量化前的亚像素中心投影；多路都看到未裁剪的球且采集时间差 ≤0.04 s 时，以方差加权合并（分离超过 `min(18 cm, 球直径 + 3σ)` 视为不同球，不做融合）。
- **按采集时间取位姿**（`7f7a0be`/`8da1465`）：球坐标投影用采集时刻（而非读取时刻）的位姿。直连/托管 IL 时从 `UartClient.GetPoseAt()` 的单调位姿历史（128 条）插值，查询窗口 `max_age_s=0.8`，不就反馈停更外推；`Calibration/BallPoseDelayMs.txt` 可填 0–100 ms 的机位标定延迟（默认 0，只移动投影用的位姿时间，**不改变观测新鲜度**）。`Positions` 里球坐标与 `ball_capture_time_s` 同批原子读出，`BallStatus()` 不再在生产者前进时跨样本混用。

### 球门与底盘

- 球门：类别 `1=BlueGoal`、`2=YellowGoal`，每类保留最高置信度，输出机体系
  `[x, y, conf]`；bbox 带 0.25 s 保持时间。
- **球门颜色改用同帧原图确认**（`4399f5a`）：Tuna 后端把模型给出的蓝/黄建议交给 `vision_utils/goal_color.py:confirm_goal_color`，在推理用的那张 BGR 图里按 HSV 与通道差（蓝 `100·b ≥ 82·g`、`b-r ≥ 8`；黄 `g-b ≥ 15`、`100·g ≥ 67·r`）找足够宽的连通色块，色块不足或两色打平时**返回 `None` 并发布空结果**，不再只信分类头。怀疑“球门方向突然反了”时先看是不是颜色证据不足被清空。
- **叠加框坐标系**（`b57d192`）：Tuna/Arisu 上 `GoalBBoxUpdate` 是 detector-space 叠加框的唯一写者（原来和 `GoalQueue` 轮流写，共享面板读时会重复减 letterbox 填充）；`GetGoalBBox()` 返回前先刷新缓存。
- 底盘：多路观测用**并查集**合并，判据只用"横向距离"（方位差），不用欧氏距离：
  四路相机在标定模型里共光心，同一物体必然在同一条方位线上，测距误差（实测
  116 cm vs 90 cm）比方位误差大得多。合并条件包括横向距离 ≤14 cm、
  距离比 ≤2.0、前向点积 >0；最多输出 3 台（`MaxVisibleChassis`），置信度加权平均。
- 自车车体误检过滤（#60）：`vision_utils/self_mask.py` 纯几何判定，三个条件同时满足才丢弃——
  框底边贴下沿（`y2 ≥ 0.95·H`）、框高 ≥2% 画面高、框面积被该路遮罩覆盖 ≥50%。
  遮罩按机器放在 `src/ReasonData/data/self_masks.json`（键=推理槽位，值=归一化矩形列表），
  文件 mtime 变化自动重载；文件缺失/损坏则过滤关闭，行为回到改动前。

```json
{
  "0": [[0.25, 0.90, 0.75, 1.00]],
  "1": [[0.10, 0.92, 0.60, 1.00]]
}
```

!!! tip "自车遮罩宁可画小"
    遮罩画大一点会把贴在画面底部的真实对手车也一起丢掉。最省事的估法是录一段自车
    静止画面，量出底板/轮子占的底部矩形再归一化；不要直接照抄别的机器。

### 数据集录制（#102）

`Vision.DatasetRecord=true` 时 `DatasetRecorder` 按 `DatasetRecordHz`（默认 2.0 Hz）把四路原始帧、
位姿与标定快照写到 `DatasetRecordDir`（默认 `./Records/dataset`），JPEG 质量 `DatasetJpegQuality=95`，
剩余磁盘低于 `DatasetMinFreeGB=5.0` 时停录。每帧逐个对象比较，修复了原来只写第一组画面就停住的问题。
托管视觉服务还支持 `DatasetRecordStrategyOnly=true`：通过 `managed_vision.make_record_gate` 只在
`xel-uart` 状态新鲜且当前 `owner.role == "strategy"` 时落盘，空闲/面板手控/服务异常时不录。

## 场地线定位（field_localizer / vision_pose）

用四路相机看到的白线与黑色中圈拟合机器人在场地上的位姿，作为下位机 ESKF 之外的
独立来源。**依赖三维相机模型**：四路 npz 都有 fisheye 内参与 AprilTag 外参，
否则不运行（`reason="no_extrinsics"`）。

### 流程

1. **线点提取**（`LineExtractor`）：每路相机一次性建「2 px 采样网格 → 机体系地面点」查找表，
   只保留距车心 18–230 cm 的点；每帧在半分辨率上判定白线（低饱和、比周围 31 px 亮 30+）、
   黑线（比周围暗 30+），且必须是绿色地毯上的**细条**（上下或左右 13 px 内都有绿色）。
   板子、底座、墙、过曝地毯会被"细条"条件筛掉；最近检测到的底盘框（外扩 15%）内的点剔除。
2. **场地模型**（`FieldModel`）：白线矩形 `±109.5 × ±79`；两端禁区圆角 U 形
   （深 25、半宽 40、圆角 20，取自地面白线几何而不是 `Motion.RestrictedArea` 保护盒）；
   黑色中圈 `r=30`；中心坠球点 `r=5`；墙 `±121.5 × ±91`。每个颜色预计算 0.5 cm 距离场，
   查询是向量化双线性插值。
3. **求解**（`FieldLocalizer`）：上一次有效解在 1 s 内就做截断 Huber 加权 Gauss–Newton 跟踪；
   否则按先验做重定位（航向 ±24°、位置 ±36 cm 粗搜后精修），场地 180° 对称靠先验航向区分，
   并用可见球门锚点消歧；没有先验又没有可跟踪的解时不输出。代价是截断 χ² 求和（不是平均：
   中圈对任何航向一样好，平均会稀释直线带来的航向信息）。
4. **发布门**：`PoseConfirmGate` 连续 N 帧（默认 3）有效才置 `valid`，任一帧无效立即
   fail-closed；四路帧时间戳均未更新且最近定位仍在 0.4 s 内时跳过重复计算。

### 子进程与共享内存

定位线程默认把计算放进 spawn 子进程（`FieldLocalizeWorker`）：

- 用 `multiprocessing` spawn（视觉进程已初始化 CUDA，fork 不安全）；
- 四路连续帧用 `np.copyto` 写进 POSIX `SharedMemory`（4 槽 × `640*480*3` 字节），
  pipe 只传 shapes/排除框/先验/时间戳；子进程再按槽 reshape 回 `uint8` 数组；
- 子进程 `nice(5)`、`pin_process_role("localize")` 绑 Core `{2,3}`（`Pi5AffinityEnabled`），
  主控/Hailo 主进程绑 `{0,1}`；冷启动首帧放宽到 20 s，连续 3 次 `worker_*` 失败退回同进程计算；
  启动时临时隐藏 `__main__` 的 `__spec__/__file__`，避免把 torch/TensorRT 整套重新导入。

### 输出、频率与开关

`GetVisionData()["vision_pose"]`（面板 `/api/state` 同名）字段：`valid`、`x_cm`、`y_cm`、
`yaw_deg`、`mode`（`track`/`relocalize`）、`reason`、`sigma{x,y,yaw}`、`n_points`、
`n_inliers`、`inlier_ratio`、`residual_cm`、`frame_ts`、`prior`、`latency_ms`。
`reason` 取值包括 `not_started`、`no_extrinsics`、`too_few_points`、`no_prior`、
`poor_fit`、`ambiguous`、`jump_rejected`、`unconstrained_axis`、`worker_timeout`、`error: …`。

| 配置 `Vision.*` | 默认 | 含义 |
| --- | --- | --- |
| `FieldLocalizeEnabled` | `False` | 是否运行视觉定位线程（2026-12-06 起默认关） |
| `FieldLocalizeProcess` | `True` | 用独立子进程而不是同进程计算 |
| `FieldLocalizeHz` | `5.0` | 定位刷新频率。README 曾用 15 Hz 描述该链路，改配置前先以现场日志确认实际频率 |
| `FieldLocalizeConfirmFrames` | `3` | 连续多少帧有效才发布 |
| `FieldLocalizeMinInlierRatio` | `0.5` | 内点率验收门限（离线文档示例用过 0.3–0.32） |
| `FieldLocalizeIgnorePriorXY` | `False` | 纯视觉时忽略先验 x/y，只用 IMU 航向 |
| `VisualBoundaryGuardEnabled` | `True` | 像素边线护栏（给导航用，见 [运动控制](control.md)） |
| `Pi5AffinityEnabled` | `True` | Pi 5 核隔离 |

!!! note "文档实测数字"
    `docs/field_line_localization.md` 记录：合成图像位姿误差 <0.05 cm / 0.03°；
    实拍 eleos（车在中心点、航向由两块 AprilTag 独立测得 356.0°）得到 `(0.3, 0.1, 355.1°)`、
    内点率 0.81；eleos Jetson 耗时：4 路提线 14.6 ms、跟踪 16 ms、重定位约 150 ms、
    整周期约 35 ms。当前 Pi 5 实机离屏基准（README）：4 路 640×480 SHM 定位
    `mean=14.05 ms`、`p95=14.42 ms`。

## 纯视觉模式的边界

`Vision.PureVisionMode=True` 或 `Vision.PoseSource="vision-only"` 会改变位姿来源的语义
（`LunaPre/sensor.py`）：

- **绝不读下位机/雷达 `(x, y)`**；只允许新鲜 IMU 航向 + 视觉位姿/视觉历史/启动种子；
- `GetPriorPose()` 在纯视觉模式下返回 `(视觉种子 x/y, IMU yaw)`，供定位器区分 180° 对称；
- `vision-only` 下没有新鲜视觉位姿时 `FieldRobotPose()` 返回 `POSE_NOT_FOUND`，
  **不会**偷偷回退 Bits；策略必须自己处理"无位姿"分支（`Lsh-Macau.py` 会进视觉降级模式，
  用 `PureVisionCombat` 的机体系逻辑继续打）；
- 视觉航向是否可用由 `PoseYawSource` 决定：`bits` 用 IMU 航向，`vision` 用整帧视觉航向；
  默认 `bits`，因为运动控制直接读 IMU；
- **航向必须过连续性门**（`#126`）：`Sensor.GetVisionImuYaw` 用 `utils/yaw_continuity.py:YawContinuityGate` 校验 IMU 航向——与基准相差 ≥150° 时进入 pending，要连续 0.8 s 一致（候选允许 ±25°）才改认；样本时间戳不前进的轮询不再累积确认。视觉位置的 yaw 若来自同一路 IMU，就不再当作对航向的独立印证；冲突 ≥150° 时直接拒帧（`vision_heading_conflict`），`heading_recovery_pending` 为真。纯视觉下位姿缺失还会拒绝 `recv_ts` 缺失或未来的视觉样本。
- 导航层在无位姿时只保留安全限速（纯视觉 0.75 m/s，非纯视觉 0.55 m/s）与像素边线护栏，
  不做基于假坐标的禁区拦截。

!!! warning "纯视觉不是「关掉下位机就行」"
    下位机仍要提供 IMU 航向（`GetFreshYaw`）、裁判解锁引脚和运动许可；视觉只替换 x/y。
    场地线定位在四路外参缺失、灯光过曝、球门区白线被遮挡时会 `valid=False`，
    此时纯视觉策略的行为完全取决于降级分支是否测试过。新机器第一次开纯视觉前，
    先按 [调试与排障](../debugging.md) 跑一遍定位验收。

## 常见失效与排查

| 现象 | 可能原因 | 先看什么 | 处理 |
| --- | --- | --- | --- |
| 球坐标在 0 附近跳 | 无新推理结果，超 0.5 s 后清空 | `ResultAgeMs`、`InferMs`、Hailo 日志 | 查 Hailo 是否掉 PCIe / 模型重载；重扫后重启视觉 |
| 终端提示「Hailo 掉线/正在重连/已恢复」 | 识别卡掉出 PCIe 或推理失败 | 快照 `hailo.state`/`hailo.reason`、`xel-vision` 日志 | 复位后会先重扫、失败立刻重绑 host；3 s 关不掉旧连接会退出视觉进程由 systemd 拉起；仍不恢复再查供电/散热 |
| 终端提示「USB 掉线」 | 摄像头、CH340 或 hub 被拔/掉线 | 日志里的设备名与断开时长、`lsusb` | 检查对应 USB 口、hub 供电与线材；提示只报告不重连，相机由单路重开逻辑恢复 |
| 数据集只录到第一组画面 | 旧版按列表身份判新帧 | `DatasetRecorder` 已有逐帧比较（#102） | 升级到包含该修复的提交 |
| 某一路没画面 | 设备号变化、USB 断开、供电 | `ReadCamTF`、相机日志、`ls -l /dev/v4l/by-path/` | 配稳定路径；单路 2 s 失败会自动重开（≥5 s 冷却） |
| 过曝/整片白 | 曝光锁定在错误值（灯光变化） | 原始帧、`ExposureMode/ManualExposure` | 重新锁定曝光；不要用自动曝光打比赛 |
| `vision_pose` 恒 `no_extrinsics` | 四路 npz 缺内参/外参 | `CalibrationModes/CalibrationErrors` | 重新标定四路，注意旧格式只接受 `pixel2cm_v2` |
| 球门框画在暗线上 | Hailo 把深色场线当球门 | 面板 bbox | 只是显示问题；控制用的 `GoalOutputs` 仍是模型原始结果 |
| 位姿 180° 镜像跳变 | ESKF 镜像 / 场地线对称 | `sensor.last_pose_source`、`goal_orientation.is_pose_mirrored()` | 定位器输出会拒绝或靠球门锚点消歧；策略侧会进出降级模式 |
| 自车被当成对手底盘 | 检测框贴底 | `SelfChassisFiltered` 计数 | 按机器补 `self_masks.json`，宁可画小 |
| 定位延迟大 | 子进程冷启动/重定位 | `latency_ms`、`mode` | 首次 20 s 超时属正常；连续 `worker_*` 失败会退回同进程 |
| 球门颜色经常输出空 | 同帧原图色块证据不足（暗淡/遮挡/两色打平） | `goal_color.confirm_goal_color` 的结果、原始帧 | 换角度或补光；这是刻意 fail-closed，不要为了“有输出”绕过颜色确认 |
| 球距离比实车偏近/偏远 | 横向运动模糊或标定延迟未填 | 检测框宽高比、`Calibration/BallPoseDelayMs.txt`、`sigma_cm` | 看竖直切线是否与平面一致；实测出固定延迟再写 `BallPoseDelayMs.txt`（0–100 ms） |
| Jetson 上加载的不是预期模型 | `Vision.ModelName` 仍是旧值 | 启动日志 `engine`、`batch`、`layout`、`Thresholds` | 默认 `ArisuModel_v2.2n`；要回退显式选 `v2.1n`/`v2.0n`；换 TensorRT 环境需按 README 重导引擎 |
| 纯视觉下一直 `vision_heading_conflict` / `POSE_NOT_FOUND` | 航向镜像或 IMU 航向与视觉相差 ≥150° | `heading_recovery_pending`、`vision_heading_conflict`、`pose_mode_reason` | 先核对 IMU 方向与定位器先验；恢复期间不要喂原始航向当先验 |

## 延伸阅读

- [Skemma 视觉推理优化测试史（#95）](../../team/log/2026-12-24_skemma-vision-inference-issue95.md)
- 运动控制如何消费位姿与视觉边线：[运动控制](control.md)
- 视觉数据在策略里的用法与降级分支：[策略与运行时](strategy.md)
- 面板如何显示视觉/定位状态：[控制面板](panels.md)
- 视觉相关的测试与离线回放：[测试与验收](../testing.md)
