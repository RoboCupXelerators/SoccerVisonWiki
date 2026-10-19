# 2026-10 Software 与模拟器近期更改及 issue 总览

更新时间：2026-10-19  
覆盖范围：`Software`、`SoccerSimulatorForXels`  
时间范围：2026-09-07 至 2026-10-19  
Software 基线：`integration/issue-23-24-25`（含 10-19 的 `AGENT.md` 与通信回退）  
模拟器基线：`fix/dribbler-contact-physics`；已发布 `v0.1.8`、预发布 `vdf.0.1a`  
关联前文：[2026-09 阶段性技术大更新总览](./2026-09-07_主要技术大更新总览.md)

这篇不是功能清单，而是接在 9 月总览之后，记录澳洲赛结束到 10 月 19 日之间，Software 和模拟器分别把哪些边界收紧了、哪些结论被修正、哪些 issue 还开着。  
有一条判断标准贯穿全文：**代码合了、issue 关了、单元测试绿了，都不等于真机或整场比赛已经验收。**

## 先说结论

1. Software 这段时间的主线不是继续加功能，而是**收窄运行时**：拆开 `LunaPre`、删掉非摄像头运行记录、清理死代码、把 `Pos2Pos` 改成后台执行，并重写射门几何和敌我分类。
2. 视觉最大的问题不是“模型不准”，而是**重复视觉实例、安装偏差、标定误差和测距模型选择**。相机掉线的根因也从“USB 断连”纠正为热节流叠加双视觉实例。
3. 模拟器把 RCJA Australia 2026 做成独立规则 profile，发布 0.1.8 跨平台包，并用 `df.0.1a` 预发布试水接触式盘球物理。
4. 两仓的 issue 已经把“现场故障”翻译成可执行任务：Software 的 #17、#18、#32–#34，模拟器的 #45、#46 是接下来真正要做的部分。
5. 当前 Software 的测试基线**不是全绿**，`integration` 与 `main` 也已经分叉；合并前必须先修测试和确认分支边界。

## 一、Software：澳洲赛后的运行时收敛

澳洲赛暴露的不是“少一个策略”，而是同一套运行时里视觉、记录、外设、导航和策略互相耦合：改一个追球参数会同时影响持球判定、航向控制和日志，现场很难判断是哪一层出了问题。  
10 月 14 日开始的 `issue-23/24/25` 分支，核心工作就是把这些职责拆开，并把“比赛周临时补丁”还原成可解释的边界。

### 1. 实机策略和配置边界

- 新增 `src/strategy_real_australia.py`，把澳洲赛的启动、战术、双机降级和视觉新鲜度判断集中到一个入口。
- 战术参数从 `ReasonData` 配置移到文件顶部的 `AUSTRALIA` 命名空间，场地/球门几何改用公共 `Field` / `Vision` 段，避免比赛参数污染运行时 `config.json`。
- 无 Team Link、链路关闭、启动 1 秒未配对或心跳丢失 0.75 秒时，自动进入单机接管；心跳恢复后允许重新启用双机战术。
- 视觉有效期只认成功接收的 UDP 包，超时发布的空字典不刷新有效期。

同时，`LunaPre` 把“球坐标”和“持球状态”分开：`RobotBallPos()` 返回真实机体系坐标或 `BALL_NOT_FOUND`，不再把持球折进 `[0xDDD, 0xDDD]` 哨兵；`BallStatus()` 统一报告 lost / free / held。裁判权限关闭的边沿会重置 PID，避免积分在权限恢复后突然冲出。

这轮还删掉了电流+视觉自适应盘球和 `dribble_adaptive.py`，`LockBallSlip` 回到固定盘球功率。比赛周对 LockBallSlip 做过大量参数试验，随后又回退了 PID 和 `HybridVision`；这些试验应作为过程记录，不应直接当成最终调参结论。

对应提交：`8fdd710`、`3e2bb8a`、`0508776`、`22dada1`、`5469900`、`d90cc4d`。

需要保留的限制：`strategy_real_australia.py` 仍有约 7,500 行，保留原 16 字节 Team Link 报文；真机双机链路仍等下位机适配，不能因为策略入口跑起来就认为协同已经验收。

### 2. LunaPre 拆分和记录模块删除

`positions.py` 从约 3,052 行降到约 1,051 行，按职责拆成：

| 模块 | 行数（约） | 职责 |
| --- | ---: | --- |
| `LunaPre/positions.py` | 1,051 | 公开入口、坐标查询、兼容接口 |
| `LunaPre/field.py` | 455 | 场地、禁区、净空与几何 |
| `LunaPre/ball.py` | 786 | 球有效性、持球、受载、落点预测 |
| `LunaPre/shooting.py` | 710 | 球门、遮挡、可射角度 |
| `LunaPre/navigation.py` | 427 | 到点、路径、后台 Pos2Pos |
| `LunaPre/vision_link.py` | 298 | 视觉进程、UDP、观测缓存 |
| `LunaPre/peripherals.py` | 173 | 盘球、射门、按键等外设 |
| `LunaPre/state.py` | 104 | 共用的角度/区间等状态辅助 |

同时删除了三个非摄像头运行记录模块（`position_recorder.py`、`motion_recorder.py`、`recording_chassis.py`，共约 390 行），`runtime` 直接使用 `Car`，不再保留记录包装和输出 hook。第一批死代码也一起清掉，包括 `gameplan.py`、`strategy_real_australia.py` 和若干视觉/面板未接线方法。

运行时初始化改为急切构造，`XEL_AUTO_VISION` 显式开启视觉，解释器退出时停止底盘并回收视觉资源。这样做的目的不是“少几个文件”，而是让现场启动路径固定，避免旧的懒加载代理在第一次调用时才暴露依赖问题。

对应提交：`aac2085`、`c198fe5`、`e1e43a3`、`5fa806a`、`460eabc`、`1dd37b3`、`7dc513a`、`d985584`、`5b8a807`、`fed45d6`、`0e00937`、`e58ade5`、`299c24a`、`49b9c06`。

拆分只完成了职责迁移，**没有把所有查询改成无副作用函数**。例如 `RestrictedArea()` 仍可能通过 `navigation.Pos2Pos()` 输出脱离禁区的命令，`FieldBallPos()` 仍会喂球预测。后续维护者不能因为方法搬了家，就默认它是纯查询。

### 3. 后台 Pos2Pos 和“到位即保持”

`Pos2Pos()` 现在只把目标写进 `_pos2pos_aim` 并立即返回，后台 daemon 线程持续朝目标下发 `navigation.Pos2Pos()`；新目标覆盖旧目标，行为类似遥控器。配套保留：

- `Pos2PosBlocking()`：需要“走到才继续”的旧语义。
- `Pos2PosStop()`：清目标并停车。
- `Pos2PosAim()`：查看当前后台目标。

到位后线程会立刻再次下发同一目标，等效于位置保持，被推走会自己回来。这也是 issue #16“抓球后持续保持位置”的实际落点。

需要区分：这**不是**一个专门的 `hold_pose` 控制模式。抓球分支仍然调用 `chassis.stop()`，只有上层继续调用 `Pos2Pos()` 时才有保持效果。代码里已经留了自动绕障的 TODO，但当前 `Pos2Pos` 仍走理想直线，路径上出现对手/队友时不会避让；这部分由 issue #34 承接。

对应提交：`3ce3e2a`。

### 4. 视觉：从“能检测”到“知道误差”

#### 4.1 相机掉线的根因被纠正

之前容易把问题归到 USB 断连。实际排查结果更接近：

```text
面板 new 一个 UnitedVision（进程内 4 相机 + TensorRT）
  + LunaPre VisionLink 又 spawn 一个视觉子进程
  → 两套抢同样的相机和 GPU
  → eleos 实测 258% CPU、load 7.94、98.8°C、热节流 1638 次
  → 某一路读帧超时，推理 batch 从 4 变 3
  → 编译时 batch=4 的 TRT 引擎直接拒绝
  → 逐张回退也是 batch=1，同样失败
  → 视觉全灭
```

收口方式是：面板创建 `UnitedVision` 后注册成 `runtime.vision`，`VisionLink` 检测到已存在就不再起子进程；推理前用最后一帧把批次补齐到 4，跑完只取真实结果。单套视觉后温度降到约 67°C。  
这条经验已经写入 `Software/AGENT.md`：视觉只能有一套，掉一个相机不能拖垮其余通道。

对应提交：`47e7323`、`a106be3`、`aca82b1`、`e1456f6`。

#### 4.2 标定工具和测距模型

10 月 17–18 日集中补了标定链路：

- `Tools/calibration_check/` 对每个 `CalibrationData*.npz` 检查内参各向同性、`K⁻¹H` 刚性、反推 HFOV、相机高度和地面测距分辨率，可直接用于 CI。
- 新增共享四摄标定模型、多视角内参重标定、rational 畸变模型选项、控制面板三阶段引导标定、独立 CLI 自动采集和地面平面 CLI。
- `positions.py` 的球门方位从线性像素映射改为 `atan2`，用标定内参计算，而不是继续用 `(cx - pixel_x)/640 * fov`。
- 球在近场改用已知直径测距，并与地面平面融合；底盘改用已知 18 cm 尺寸和裁切判定测距。

这轮量出来的关键数字：

| 项目 | 结果 |
| --- | --- |
| 标定基线 | 对现有 `Tools/Calibration_*` 数据：Nano 1/4 通过，Philia 2/4 通过；多数 `H` 是在 raw pixels 上拟合的 |
| 线性方位模型误差 | fov=95° 时最大 13.92°，fov=115° 时仍有 8.57°，必须换 `atan` |
| 前相机安装角 | 约 −3.0°；加 `CameraYawCompDeg` 后残差从随距离 1.9→3.8 降到 0.2–0.9 cm |
| 球测距 | 10–73 cm 误差约 ±7% |
| 底盘测距 | `ChassisSizeScale=1.37`，95.3/103.6 cm 两点残差 −0.2% / −2.9% |
| 地面平面 | 9 组实测重解 h/pitch，RMS 4.0–4.1 cm，近场必偏 −7~−9 cm，因此不再作为主测距手段 |

对应提交：`8de6e64`、`df30b0f`、`5488077`、`5c0e73a`、`ff67202`、`db7b2b8`、`924bde8`、`75b2547`、`0696efb`、`e82e8ac`、`45d45af`、`40c2346`、`eb227b2`、`41a252e`、`7346534`、`354da17`、`e1ec254`、`75c70d6`、`5f25631`、`1af8d5b`、`7440712`、`ad65f86`、`c0b8695`。

限制也要写清楚：当前只有前相机的 yaw/横向偏置做了实测补偿，四路标定并没有全部通过；`undistort_points` 与 `homography_space=raw_pixels` 的全链一致性、畸变系数是否适合 115° 广角，都还需要单独复核。换一台机器人或换一次相机安装，不能直接复用另一台机器的偏置。

### 5. 射门几何：从像素启发式到角度域

原来的射门窗口混合了像素距离、固定球门宽度和“球门在机器人正前方”的假设。这段时间把它拆成了明确的几何链：

- 球门坐标来自场地几何，不再由像素测距反推。
- `UsableGoalPose` 取代按场地分别取球门的多个 getter。
- 在球门线上找最大的 `UNBLOCKED` 区间，再从区间里选射门点。
- `ShootWindow()` 收敛为三个返回值，不再返回十几个字段的字典。
- 球门半宽、对手车体宽度从 `config.json` 读取，默认按 18 cm 机器人。
- 射门计算改在角度域进行，`FieldShootAngle` / `RobotShootAngle` 先看视觉，再回退到坐标。
- 球门方位用标定内参和 `atan2`，拒绝损坏的内参。

对应提交：`64bf9b8`、`c91e6bf`、`815143a`、`40ade28`、`04e8c91`、`376818f`、`95bf59f`、`6aab8a2`、`45d45af`。

这轮改动也留下了测试债：`ShootWindow()` 的返回契约变了，但部分测试仍在断言旧的 `window["reason"]` 字典，当前 `test_positions_shoot_window.py` 有 10 个失败。这里更像测试未同步，而不是现场行为已经回归；但在合并前必须把新旧契约对齐。

### 6. 敌我分类：几何检测和身份分离

原来的 `Chassis` 列表只说明“这里有个机器人”，但调用方默认把 `chassis_positions[0]` 当对手，队友、遮挡或排序变化都会改变行为。这轮把两层分开：

- 检测层继续输出机体系几何位置。
- 身份层用可信队友位姿做关联：机体系坐标先转到场地系，再与 `FieldPeerPose()` 比距离，≤45 cm 判队友，否则判对手。
- 队友位姿不可用时（断线且 4 秒缓存过期）统一按对手处理，并带 `peer_missing=true`，让上层能区分“真实对手”和“降级判定”。
- 自身位姿不可用时全部进 unknown，不猜。
- 保留 `RobotChassisPos()` 旧接口。

实测例子：eleos 检到底盘在机体系 `[-6.13, -78.51]`，队友位姿 `[-5.63, -79.09]`，判为 teammates=1 / enemies=0。

控制面板也同步加入了 PEER / ENEMY 分开显示、四个坠球点、按比例绘制的场地图和整合雷达画布。这里踩过一个前端坑：元素先加在 `drawField()`，但用户实际看的是概览页的 `drawRadar()`，加了两次才生效。

对应提交：`c9737a9`、`e38eed8`、`31ea339`、`7e598f1`、`987de17`、`13dae42`、`dd275ba`、`dee2be1`、`84a4d03`、`876fabe`、`8b5e24b`、`a9e7f97`。

限制：45 cm 是当前的经验关联半径，不是统计出来的最优阈值；真机 LINK 位姿还不是稳定输入。10 月 18 日曾尝试兼容“33 字节扩展帧”，10 月 19 日已回退——固件本身一致，原代码的滑动窗口本来就能处理，真实问题是一次采样只读一次，第一次调用返回 `POSE_NOT_FOUND`。这条排查反例已经写进 `AGENT.md`，后续不能再用单次采样判断链路好坏。

对应回退与文档提交：`30a6a4c`、`09db5d9`、`8d216ab`、`081be6d`、`c642ab1`。

### 7. 运动与安全边界

这段时间还把底盘输出语义和现场安全边界补了一层：

- `RobotMoveVector` 明确为速度步进命令，零速命令带显式刹车；删掉被新 API 取代的牵引力控制旋钮。
- 增加位姿推导速度的兼容层（alpha-beta），并明确它是临时兼容层，不是轮速反馈。
- 增加 motion inhibit 配置开关，允许在特定条件下抑制运动输出。
- 控制循环提升到 60 Hz，串口命令恢复到 50 Hz；MainBoard 串口波特率跟随固件提到 460800。
- 上位机补 LINK_STATUS（0x0D）查询，暴露双机配对状态。

对应提交：`ca4433b`、`5cb8c3f`、`0e06a82`、`26ce7d4`、`d3dee2f`、`7f81197`、`ef6fe3d`、`f6ac749`、`f6bf825`、`57f0879`、`63c1210`、`855ec90`。

这些改动只解决“命令和状态有明确入口”，还没有解决“IL 没有真实 `GetVelocity`”这个根本缺口。位姿差分在 1 cm 抖动 / 30 ms 下就是约 0.33 m/s 的噪声，不能拿来当抗推环的可靠反馈。

## 二、Software issue：哪些已经落地，哪些还开着

截至 2026-10-19，Software 的 issue 主要集中在 #14–#34。下面按“当前结论”而不是“关闭状态”归纳：

| Issue | 主题 | 状态 | 当前结论 |
| --- | --- | --- | --- |
| [#14](https://github.com/RoboCupXelerators/Software/issues/14) | USB 相机断连与单路恢复 | CLOSED | 根因纠正为双视觉 + 热节流 + batch=4 推理；已收口为单套视觉和补齐批次。USB 电气原因未定案 |
| [#15](https://github.com/RoboCupXelerators/Software/issues/15) | 相机到机体的系统偏差 | CLOSED | 前相机 yaw −3.0°、横向 0.9 cm 已补偿；残差 0.2–0.9 cm。四路尚未全部重标 |
| [#16](https://github.com/RoboCupXelerators/Software/issues/16) | 抓球后持续保持位置 | CLOSED | 由后台 `Pos2Pos` 的“到位后重复下发”解决；不是专用 `hold_pose`，抓球分支仍会 `stop()` |
| [#17](https://github.com/RoboCupXelerators/Software/issues/17) | 平面速度矢量与底盘反馈 | OPEN | 已落地位姿速度兼容层和 motion inhibit；缺真实轮速/车体速度、统一 SI 和位置外环 |
| [#18](https://github.com/RoboCupXelerators/Software/issues/18) | 卡位超时与 timer 缺陷 | OPEN | `timer.countdown()` 首次返回时间值、每次调用重建 timer、Atlas 无参数调用等问题仍在代码里 |
| [#19](https://github.com/RoboCupXelerators/Software/issues/19) | 异构底盘测距 | CLOSED | 底盘改用已知 18 cm 尺寸 + 裁切判定，`ChassisSizeScale=1.37`；球改直径测距，10–73 cm ±7% |
| [#20](https://github.com/RoboCupXelerators/Software/issues/20) | TUI 实时曲线与函数化限速 | OPEN | 尚未开始；方向是固定容量内存窗口，不建数据库/CSV/回放 |
| [#21](https://github.com/RoboCupXelerators/Software/issues/21) | 几何检测与敌我身份分离 | CLOSED | 45 cm 队友关联 + 丢失降级已落地；真机 LINK 位姿仍不可靠，识别准确率未统计 |
| [#22](https://github.com/RoboCupXelerators/Software/issues/22) | 只读审计总览 | OPEN | #14–#25 的根因与优先级来源；本身不是代码任务 |
| [#23](https://github.com/RoboCupXelerators/Software/issues/23) | 删除非摄像头运行记录 | OPEN | 主体已落地（三个记录模块已删）；issue 保留跟踪残留文档/调用点 |
| [#24](https://github.com/RoboCupXelerators/Software/issues/24) | 清理死函数和薄包装 | OPEN | 第一批已清；剩余候选需逐名复核，B 组 18 项并非全部零引用 |
| [#25](https://github.com/RoboCupXelerators/Software/issues/25) | LunaPre 职责拆分 | OPEN | 拆分已落地；测试契约、无副作用查询和后续边界仍在收尾 |
| [#32](https://github.com/RoboCupXelerators/Software/issues/32) | 球轨迹预测（摩擦 + 卡尔曼） | OPEN | 规划中；现状是两点差分 + EMA + 匀速外推，无法给时间索引轨迹 |
| [#33](https://github.com/RoboCupXelerators/Software/issues/33) | 拦截球（ETA 搜索） | OPEN | 规划中；现状是三套按距离分段的追球，没有“谁先到”的计算 |
| [#34](https://github.com/RoboCupXelerators/Software/issues/34) | RRT + 梯形速度剖面 | OPEN | 规划中；现状是直线 PID + 禁区中继点，到达时间不可预测 |

几个容易被误读的点：

- #16 的关闭理由写得比较简略，实际是“后台 Pos2Pos 让上层可以持续下发同一目标”，不是“抓球后自动产生保持力”。如果策略不再调用 `Pos2Pos()`，车仍会停住。
- #15 只对前相机做了安装角/横向偏置的实测补偿；把“已关闭”理解成“四路都准”会出错。
- #21 的验证主要在面板和 SIM/视觉链路；真机 LINK 扩展帧的兼容改动已被回退，队友位姿仍要按“可能拿不到”来设计。
- #17 和 #18 是当前最像“现场还会再遇到”的两个 open issue：一个缺真实速度反馈，一个 timer 语义本身有缺陷。

## 三、模拟器：从比赛环境到物理预发布

模拟器这段时间有三条线：规则 profile、比赛/agent 流程、盘球接触物理。它们分别对应“能不能按澳洲规则跑”“能不能稳定启动四台策略”“物理是否值得继续投入”。

### 1. RCJA Australia 2026 profile

模拟器现在保留国际组默认 profile，同时提供可选的 `rcja_open_2026`：

- 场地按墙到墙定义：**243 × 182 cm**。
- 边界线宽 5 cm，线外沿到墙 25 cm，所以白线中心矩形（比赛区）是 **188 × 127 cm**。
- 球门 45 × 14 cm，深 7.4 cm；墙高 22 cm。
- 裁判策略：只有机器人**整体**越过白线进入 out area 才判 damage；墙接触和部分进入禁区不自动判罚。
- Damage 持续 30 秒或到下一个进球，之后走正常裁判回场路径。
- 场景状态会暴露当前规则 profile 和解析后的尺寸。

这份 profile 的元数据/文档/运行时几何在 `634cc3b` 中对齐过一次：之前 JSON 写的是 240 × 180 白线场，和运行时的 243 × 182 墙到墙不一致。国际组 profile 也被明确标注为“独立的 legacy/custom arena”，不再暗示它等于官方 Soccer Vision 2026 几何。

对应提交：`952e9f7`、`c2190a9`、`329f857`、`634cc3b`、`2e9acdf`、`0a68ee0`、`fd320b6`、`4cbd167`。

### 2. 比赛流程和 agent 启动

比赛周前后修了一串“看起来像策略不跑、其实是模拟器/启动器”的问题：

- 防守方开球摆放必须完整留在本方半场，并且不能压中圈；手动摆放和复用阵型走同一检查。
- R2 相机流把非法的 `cameraSlot: 34` 改成 4，四路流恢复。
- 支持 `XEL_SIM_CAMERA_PORT`，并行实例可以各自使用独立 MJPEG 端口。
- 球被裁判重新放置后，8 秒内禁止再次自动放球；连续 8 秒无机器人触球也走同一窗口，球在滚动时不被误判。
- 球替换不再隐式重置所有机器人位姿；重复 reset 在同一冷却窗口内被忽略。
- Python agent 启动不再固定用系统 `python3`：会向上找工程 `.venv`，macOS 优先 Homebrew Python 3.11；模拟器启动时自动恢复已配置且未锁定的 agent。
- 画面加入固定机器人卡片，支持锁定/解锁、选择 `.py`、显示运行状态，并把 agent 日志写到 `SimulatorData/logs/python-agents/`。

对应提交：`bcea1a8`、`8e9453f`、`84a5c1c`、`bd8fd69`、`57bc9b6`、`1c9b580`、`329f857`、`2e9acdf`、`3f41f0d`、`51a28a3`、`8cc86e5`、`8f1a377`、`ce4a464`、`257b28b`。

发布侧，`v0.1.8` 提供 Windows x64 installer、macOS universal DMG、Linux x64 初始包和三平台 OTA；同时修了 PyInstaller 在 Windows PowerShell 5 的兼容、macOS player 完整性和 OTA 优先选择 SemVer 版本。`v0.1.8a` 预发布包含球替换窗口修复。

对应提交：`45a3a50`、`78dcf10`、`9685955`、`185b474`、`44b12b0`、`5b7c3e6`、`5bd0661`、`d5bd353`。

### 3. df.0.1a：接触式盘球物理预发布

`vdf.0.1a` 是 macOS Universal 预发布，专门测试新的盘球接触模型。它不再是“把球吸到固定位置”的虚拟弹簧，而是：

- 滚轮用有限长度胶囊接触面，只有发生压缩才施加法向力，摩擦上限为 `μN`。
- 滚轮有转动惯量、有限驱动/制动力矩和响应时间；接触负载会降低滚轮转速。
- 球从实际接触力获得平动和自旋，底盘承受反作用力；关电后滚轮仍有被动接触和减速。
- 球与底盘的原生碰撞持续启用，修正了前口碰撞体开口相对车头错转 90° 的问题。
- 地面滑动摩擦交给 PhysX，移除重复的手工滑动摩擦和释放后的摩擦渐入。
- 射门保留接触积累的自旋，不补造或重设。
- 默认物理步长从 20 ms 改为 **1.25 ms（800 Hz）**，因为粗步长会明显低估自旋。

验证结果（隔离夹具）：0.6 m/s 正面来球和左右偏 18 mm 的来球都能接住；1.5 m/s 横移、15 rad/s 转身在移除刚性侧导向后允许球脱离；1.25 ms 与 0.625 ms 的末态自旋差约 5.1% / 2.2%；本机 M5 Pro 上四机器人 1 秒物理+控制器更新约 0.27 秒。

限制同样明确：参数尚未真机标定；800 Hz 增加 CPU 开销，完整比赛负载未测；预发布存在部署面板与卡片叠层的已知 UI 问题；内层程序和启动器是 ad-hoc 签名，未做 Apple notarization。

对应提交/发布：`b9b0446`、`vdf.0.1a`。

## 四、模拟器 issue：已修与未修

| Issue | 主题 | 状态 | 当前结论 |
| --- | --- | --- | --- |
| [#29](https://github.com/RoboCupXelerators/SoccerSimulatorForXels/issues/29) | 并行实例相机端口 | CLOSED | 增加 `XEL_SIM_CAMERA_PORT`，端口范围 1–65535 |
| [#30](https://github.com/RoboCupXelerators/SoccerSimulatorForXels/issues/30) | 比赛中机器人/球被一起重置 | CLOSED | 球替换不再隐式重置机器人，重复 reset 有冷却 |
| [#31](https://github.com/RoboCupXelerators/SoccerSimulatorForXels/issues/31) | R2 相机流使用非法 slot 34 | CLOSED | 改为 slot 4，`robot2_4` 恢复 200 |
| [#32](https://github.com/RoboCupXelerators/SoccerSimulatorForXels/issues/32) | 开球防守方站到对方半场 | CLOSED | 防守方按本方半场 + 机器人半径校验，手动和复用阵型都检查 |
| [#41](https://github.com/RoboCupXelerators/SoccerSimulatorForXels/issues/41) | 策略启动后显示未接管、机器人不动 | CLOSED | 启动器改找 `.venv` / Homebrew Python 3.11；启动时恢复已配置 agent |
| [#42](https://github.com/RoboCupXelerators/SoccerSimulatorForXels/issues/42) | 球被重新放置得太快 | CLOSED | 恢复 8 秒无进展窗口，放球后 8 秒内禁止再次自动放球 |
| [#43](https://github.com/RoboCupXelerators/SoccerSimulatorForXels/issues/43) | 0.1.7c SIGBUS 崩溃 | CLOSED | 有崩溃报告索引；报告本身不是根因诊断，只作为发布稳定性改进线索 |
| [#44](https://github.com/RoboCupXelerators/SoccerSimulatorForXels/issues/44) | 0.1.7c SIGKILL 崩溃 | CLOSED | 同上；不能把关闭当成已完成根因分析 |
| [#45](https://github.com/RoboCupXelerators/SoccerSimulatorForXels/issues/45) | 国际组/澳洲组 profile 几何与裁判语义 | OPEN | 澳洲 profile 已按 243×182 墙到墙对齐；仍需权威尺寸确认、国际组命名/几何说明和 profile 级回归 |
| [#46](https://github.com/RoboCupXelerators/SoccerSimulatorForXels/issues/46) | 模拟器重启后遗留 Python agent 占用 UDP 端口 | OPEN | 未修；旧 agent 会占住 20002/20012/20022/20032，新 agent 报 `Address already in use` |

#45 和 #46 是模拟器当前最值得先处理的两个 open issue：一个决定“规则到底以哪套几何为准”，一个决定“崩溃/强退后还能不能重新开赛”。#46 的方向是用进程组/作业对象 + 实例所有权 token，在启动时只清理属于上一个模拟器实例的 controller，然后恢复配置 agent；不要静默把机器人换到别的 ID/端口。

## 五、当前验证状态

这部分必须写实，避免下一手把“代码存在”当成“已经验证”。

### Software

- 全量 `pytest` 现在会在收集阶段因 `test_20260831_strategy.py` 导入已删除的 `20260831` 而中断。
- 忽略该文件后：**467 passed / 31 failed / 3 skipped / 3 xfailed**（1 个 camera marker 被 deselect）。
- 失败集中在 `test_positions_shoot_window.py`（10）、`test_navigation_path.py`（4）、`test_basic_fuc_lockball.py`（3）、`test_referee_serial.py`（2）等；多数是旧契约断言，例如仍把 `ShootWindow()` 当字典、仍要求同步 `Pos2Pos()` 在无效位姿时返回 `False`。
- 对比：9 月 27 日 `22dada1` 的记录是 483 passed / 3 skipped；说明拆分和射门几何改动后测试基线没有同步更新。

结论：当前不能把 `pytest` 当合并门禁，也不能把 31 个失败解释成 31 个现场回归。正确顺序是先修测试契约和收集错误，再判断哪些失败暴露了真实行为变化。

### 模拟器

- `df.0.1a` 的物理专项、运行配置检查、无画面启动/状态通信和 Metal 画面启动已经通过；验证结果保存在 `reports/dribbler-physics-validation.json`。
- 完整比赛负载（渲染 + 四相机 + 策略 + 通信）没有在目标机器上测；800 Hz 的 CPU 开销仍是风险。
- 0.1.8 的三平台安装包和 OTA 已发布，但 #43/#44 的崩溃报告没有完成根因分析。
- 本机模拟器工作区当前在 `fix/dribbler-contact-physics`，`App/config/version.json` 有本地修改，`docs/SIMULATOR_INTERFACE_AUDIT_2026-10-03.md` 尚未跟踪；这些是本地状态，不属于发布内容。

### 真机

- 标定补偿目前只对前相机做了实测；四路全部通过验收之前，不能把“标定工具已提交”当成“视觉测距已稳定”。
- 真机 LINK 队友位姿仍不可靠；#21 的关闭主要覆盖 SIM/面板链路。
- 澳洲策略没有在目标机器人上完成双机 + 裁判 + 相机 + 底盘的整场验收。

## 六、接下来的规划

### Software

1. **先修测试基线，再谈合并。** 删除或恢复 `test_20260831_strategy.py`，同步 `ShootWindow()`、后台 `Pos2Pos()` 的新契约，让 `integration/issue-23-24-25` 至少能完整收集并跑完。
2. **处理分支边界。** 当前 `integration` 比 `main` 多 98 个提交，`main` 也有 14 个提交没进 `integration`；合并前要明确哪些是主线、哪些是比赛周补丁，不能直接硬合。
3. **继续 #17**：拿真实轮速或可靠车体速度，统一 SI 单位，补位置外环和 motion inhibit 的验收；位姿差分只能作为临时兼容层。
4. **修 #18**：`timer.countdown()` 首调用、每 tick 重建、Atlas 无参数调用都是源码级缺陷，优先级高于继续调策略参数。
5. **按 #32 → #33 → #34 推进感知/导航**：先有带摩擦减速和置信度的时间索引球轨迹，再做 ETA 拦截，最后用 RRT + 梯形速度剖面提供可预测到达时间。
6. **补四路标定**：把 `Tools/calibration_check/` 做成验收门禁，逐路确认 `K`、`H`、`undistort_points` 和安装角/横向偏置；换机后重新测，不复制偏置。
7. **真机 LINK**：等新固件/下位机适配后，重新验证队友位姿、配对状态和 16 字节战术报文；不要再用单次采样判断链路。

### 模拟器

1. **#45**：确认 RCJA 官方尺寸的权威口径（墙到墙 / 白线 / 比赛区），把国际组 profile 的命名、几何和裁判语义写清楚，并补 profile 级回归。
2. **#46**：给 Python agent 加进程组/所有权 token，启动时只清理上一个模拟器实例的遗留进程，并把 stderr/端口冲突显示到卡片，而不是只显示 `EXITED · 1`。
3. **df.0.1a 真机标定**：先测滚轮半径、轴心高度/前后位置、有效宽度、球半径/质量，再记录空载/带球转速、吸入与持球、转身掉球、不同盘球时间的射门轨迹。
4. **完整负载**：在目标比赛机上测 800 Hz 物理 + 四相机 + 四策略 + 通信的帧率和温度，确认不是“本机 M5 Pro 能跑”就够。

### Wiki

- 在 [视觉进阶](../VisionAdvanced.md) 补当前标定链路、`CameraYawCompDeg`、球/底盘测距模型和验收数字。
- 在 [策略/编程进阶](../ProgramingAdvanced.md) 补 LunaPre 拆分后的入口、后台 `Pos2Pos` 语义和 `timer` 的已知缺陷。
- 模拟器专题补 RCJA profile、0.1.8 发布边界和 `df.0.1a` 的物理参数限制。

## 七、交接时最容易误用的结论

1. **“issue 关了 = 修好了”**：不是。#16 是后台 `Pos2Pos` 的间接保持，#15 只测了前相机，#21 主要在 SIM/面板验证，#43/#44 没有根因分析。
2. **“pytest 绿了 = 真机好了”**：现在连绿都不是；即使绿了，也只证明契约和单元行为，不证明相机、串口、底盘和整场比赛。
3. **“相机掉线是 USB”**：这次不是。根因是双视觉 + 热节流 + 固定 batch=4；USB 电气原因没有定案。
4. **“LINK 收到了 33 字节扩展帧”**：已回退。固件一致，原代码能处理；真实问题是一次采样只读一次，第一次调用返回 `POSE_NOT_FOUND`。
5. **“地面平面能测远距离”**：不能。9 组实测 RMS 4.0–4.1 cm，近场必偏 −7~−9 cm；球和底盘都改用已知尺寸。
6. **“后台 `Pos2Pos` 就是专用 hold_pose”**：不是。它只保证“上层持续下发同一目标时，到位后还会继续纠偏”；抓球分支仍会 `stop()`。
7. **“`df.0.1a` 就是真机盘球模型”**：不是。参数是仿真初值，尚未做滚轮/球/地面标定，800 Hz 的完整负载也没测。

## 参考提交与 issue

Software 主要提交：`8fdd710`、`3e2bb8a`、`0508776`、`22dada1`、`aac2085`、`c198fe5`、`e1e43a3`、`5fa806a`、`460eabc`、`1dd37b3`、`7dc513a`、`d985584`、`5b8a807`、`3ce3e2a`、`47e7323`、`a106be3`、`aca82b1`、`e1456f6`、`8de6e64`、`df30b0f`、`5488077`、`45d45af`、`40c2346`、`41a252e`、`7346534`、`354da17`、`e1ec254`、`64bf9b8`、`c91e6bf`、`815143a`、`40ade28`、`95bf59f`、`6aab8a2`、`c9737a9`、`e38eed8`、`31ea339`、`987de17`、`30a6a4c`、`8d216ab`、`081be6d`、`c642ab1`。

模拟器主要提交/发布：`bcea1a8`、`8e9453f`、`84a5c1c`、`bd8fd69`、`57bc9b6`、`1c9b580`、`329f857`、`952e9f7`、`c2190a9`、`634cc3b`、`2e9acdf`、`0a68ee0`、`fd320b6`、`45a3a50`、`78dcf10`、`b9b0446`、`v0.1.8`、`vdf.0.1a`。

Issue 索引：

- Software：[#14](https://github.com/RoboCupXelerators/Software/issues/14)、[#15](https://github.com/RoboCupXelerators/Software/issues/15)、[#16](https://github.com/RoboCupXelerators/Software/issues/16)、[#17](https://github.com/RoboCupXelerators/Software/issues/17)、[#18](https://github.com/RoboCupXelerators/Software/issues/18)、[#19](https://github.com/RoboCupXelerators/Software/issues/19)、[#20](https://github.com/RoboCupXelerators/Software/issues/20)、[#21](https://github.com/RoboCupXelerators/Software/issues/21)、[#22](https://github.com/RoboCupXelerators/Software/issues/22)、[#23](https://github.com/RoboCupXelerators/Software/issues/23)、[#24](https://github.com/RoboCupXelerators/Software/issues/24)、[#25](https://github.com/RoboCupXelerators/Software/issues/25)、[#32](https://github.com/RoboCupXelerators/Software/issues/32)、[#33](https://github.com/RoboCupXelerators/Software/issues/33)、[#34](https://github.com/RoboCupXelerators/Software/issues/34)。
- 模拟器：[#29](https://github.com/RoboCupXelerators/SoccerSimulatorForXels/issues/29)、[#30](https://github.com/RoboCupXelerators/SoccerSimulatorForXels/issues/30)、[#31](https://github.com/RoboCupXelerators/SoccerSimulatorForXels/issues/31)、[#32](https://github.com/RoboCupXelerators/SoccerSimulatorForXels/issues/32)、[#41](https://github.com/RoboCupXelerators/SoccerSimulatorForXels/issues/41)、[#42](https://github.com/RoboCupXelerators/SoccerSimulatorForXels/issues/42)、[#43](https://github.com/RoboCupXelerators/SoccerSimulatorForXels/issues/43)、[#44](https://github.com/RoboCupXelerators/SoccerSimulatorForXels/issues/44)、[#45](https://github.com/RoboCupXelerators/SoccerSimulatorForXels/issues/45)、[#46](https://github.com/RoboCupXelerators/SoccerSimulatorForXels/issues/46)。
