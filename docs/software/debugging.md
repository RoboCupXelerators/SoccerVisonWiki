# 调试与排障

现场排障通常只有两个问题：**代码到底走到哪**，以及**当时的世界状态是什么**。前者靠策略侧调试导航与分层审计，后者靠控制面板和策略运行档案（`STRATEGY_TRACE`）。本页把这两条线收成一条可执行的路径：先看接口语义，再按症状进入排障树，最后用档案对账。

!!! tip "先固定证据，再改代码"
    任何「机器人不动 / 丢球 / 方向反」的结论，都要先能指出是哪一拍、哪个分支、哪个原始观测导致的。策略运行档案就是为了回答这个问题；没有档案时，先让控制面板的 `/api/state` 和日志跑起来，再动手改。

## 策略侧调试导航：五类间接层

`LunaPre` 在运行时做装配，编辑器只认类型和 import，所以 Cmd+click 经常停在「声明处」而不是实现处。排查顺序固定为下表五类：

| # | 间接层 | 仓库里的例子 | Cmd+click 停在哪 | 正确走法 |
| --- | --- | --- | --- | --- |
| 1 | facade 转发 | `UnitedPosition.RobotVelocity()`、`GetWorldState()`、`PeerState()` | `LunaPre/positions.py` 的一行 `return` | 看方法体内的 `# impl:`；或把 `_active_providers().get_xxx` 的字段名当符号去 `runtime.py` 搜注册点 |
| 2 | 注入 callable 字段 | `PositionsProviders.get_robot_velocity`、`SkillWorld.robot_ball`、`NavigationProviders.get_chassis` | `Callable` 类型注解，没有实现 | 去组合根 `configure_positions(...)` / `build_skill_assembly()` 找该关键字实际绑定的**具名函数** |
| 3 | 组合根 lambda | 历史上 `configure_team_link(TeamLinkProviders(get_bits=lambda: Bits, ...))` | `lambda` 本身，没有可点的函数体 | 现在已改成具名 `get_bits` / `_robot_ball` 等，搜函数名即可；门禁禁止新增 lambda |
| 4 | `getattr` 字符串 | `positions._get_chassis_pos()` 里的 `"GetChassisPos"`、`runtime.py` 的 `"GetFreshYaw"` | 字符串字面量 | 把字符串当符号再搜；技能字段的 `getattr` 计数应为 0，禁止新增 |
| 5 | 模块级全局句柄 | `LunaPre/__init__.py` 顶部 `chassis: Car` / `UnitedPosition = Positions()` | 注解声明处或 `None` | 构造在 `runtime.py` 的 `_build_sim_backend` / `_build_iceloong_backend`；单例在 import 时实例化 |

经验规则：**一行调用出现在策略里，而它的实参/返回值是 `_skills`、`UnitedPosition`、`ctx`、`*_providers`，那它大概率要经过组合根。** 先去组合根找注册点，再找类实现。

## 目标：策略侧公开调用最多两跳

分层不是为了让人多点几层，而是要求「从策略公开调用点到具体实现最多两跳」：

| 跳数 | 落点 | 例子 |
| --- | --- | --- |
| 第 1 跳 | facade 转发行 / 组合根具名 provider 的 `def` 行 | `UnitedPosition.RobotVelocity()` → `positions.py` 的转发行（旁边是 `# impl:`） |
| 第 2 跳 | 按 `# impl:` 注释或 provider 注册跳到具体实现 | `runtime.py: get_robot_velocity` → `Bits.GetVelocity`；IL 板不报角速度时返回零向量，这是硬件边界 |
| 第 3 跳 | 说明又多了一层间接 | 返回去按约定重构，而不是继续加注释 |

facade 新增转发方法时，必须在方法体内写一行真实注释：

```python
def RobotVelocity(self):
    # impl: LunaPre/runtime.py get_robot_velocity -> utils/XeleratorSimBits.py GetVelocity（IL 无角速度）
    return self._active_providers().get_robot_velocity()
```

门禁测试 `test_positions_hot_entries_have_impl_hint` 会检查高频 facade 方法都有 `# impl:`；docstring 里的文字不算。新增 provider 时优先注入模块级具名函数；如果测试/REPL 需要按名字 monkeypatch，写一个同文件具名 wrapper 按名字调用全局，保留晚绑定。

## 审计与追踪命令

| 目的 | 命令（在 `Software/` 下） |
| --- | --- |
| 按符号追踪 | `bash scripts/debug/trace_symbol.sh RobotVelocity src` |
| 看间接层明细 | `python3 scripts/debug/audit_navigation.py src` |
| 机器可读计数 | `python3 scripts/debug/audit_navigation.py src --json` |
| 对照基线 | `python3 scripts/debug/audit_navigation.py src --check scripts/debug/navigation_baseline.json` |
| 防回归门禁 | `cd src && PYTHONPATH=. PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 ../../venv/bin/python -m pytest -q tests/test_navigation_hostile_patterns.py` |

审计输出三类计数：`facade_public`、`provider_lambda`、`skill_getattr`。约定是后两者保持 `0`，`facade_public` 不超过基线；**不要为了「让测试过」而用 `--write-baseline` 放宽基线**，新增间接层被挡下时先按上一节消除，确认不可避免才由集成阶段重新生成并在 PR 说明。基线文件是 `scripts/debug/navigation_baseline.json`。

!!! warning "命令行里的 `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1` 不是可选项"
    venv 里的 anyio 插件与当前 pytest 版本不兼容，禁用插件自动加载是仓库文档给出的固定跑法；漏掉它会得到与代码无关的收集错误。

## 接口语义：先对齐名字，再对数字

### Pose vs Position

| 名字 | 含义 | 形状 |
| --- | --- | --- |
| `Pose` | 位置 + 朝向 | `[x, y, yaw]` |
| `Position` | 只有坐标 | `[x, y]` |
| `Robot*` | 机体系，相对机器人中心 | `[x_forward, y_left]` |
| `Field*` | 场地系，相对场地中心 | `[x_forward, y_left]` |
| `Direct*` | 原始传感器方向/顺序 | 与传感器相关 |

常用公开接口：`FieldRobotPose()` 返回场地位姿 `[x_forward, y_left, yaw_deg]`；`RobotBallPos()` 返回机体系球位或哨兵；`FieldBallPos()` 返回场地球位或哨兵；`PredictBallLanding()` 返回短时拦截预测 dict；`FieldBallLandingPos()` / `RobotBallLandingPos()` / `PredictBallStop()` 是坐标捷径。机体系约定是 **x 前、y 左**；场地位姿的 yaw 是度。

### 球状态与哨兵

| 值 | 语义 |
| --- | --- |
| `BALL_NOT_FOUND = [4095, 4095]` | 丢球 / 无效 |
| `BALL_HELD = [0xDDD, 0xDDD]` | 旧版持球哨兵 |
| 其他 `[x, y]` | 自由球 |

新代码优先用 `UnitedPosition.BallStatus()`（别名 `BallState()`）返回 `"lost"` / `"free"` / `"held"`，需要常量时从 `LunaPre.strategy_tools` 导入，不要在策略里硬编码原始哨兵。持球判定融合视觉窗口、捕获窗口和盘球电流；`BALL_STATUS_REQUIRE_LOAD=False` 时窗口内默认持球，电流只作辅助诊断。

### 预测 API

| 接口 | 返回 | 无效时 |
| --- | --- | --- |
| `PredictBallLanding(horizon_s=0.45)` | dict：`valid`、`field_pos`、`current_field_pos`、`velocity_cm_s`、`speed_cm_s`、`reason`、置信度字段 | `valid=false`，按 `reason` 分支 |
| `FieldBallLandingPos(horizon_s=0.45)` | 场地系 `[x, y]` | `BALL_NOT_FOUND` |
| `RobotBallLandingPos(horizon_s=0.45)` | 机体系 `[x, y]` | 位姿不可用时 `BALL_NOT_FOUND` |
| `PredictBallStop()` | 摩擦减速后的停点 `[x, y]` | 会先出界时 `BALL_NOT_FOUND` |
| `PredictBallAt(t_s)` | 未来 `t_s` 秒的位置/速度/phase 与停点/出界点 | `valid=false`，`reason` 为 `no_history` / `held` / `stale` / `horizon` / `out_of_field` |

预测器用 alpha-beta 滤波 + 滚动摩擦模型（默认减速度 `98 cm/s²`，低于 `5 cm/s` 视为停止并锁位）。**只有 `valid` 为真才用 `field_pos`**；调用方已经持有本拍场地球位时传 `field_ball_pos`，避免同一控制拍二次读传感器。

### Snapshot 纪律

`GetWorldState()` 每拍返回一份不可变快照；不要再把派生字段塞回共享快照。推荐的 MLP 特征命名是 `robot_pose`、`robot_position`、`ball_robot_pos`、`ball_field_pos`、`ball_state`，由策略/编码器按需派生。一拍内需要多个量时只调一次 `GetWorldState()`，不要在同一拍里散落多次采样。

## 现场排障树

### 机器人不动

| 顺序 | 检查 | 命令 / 证据 |
| --- | --- | --- |
| 1 | 裁判是否放行 | `/api/state` 的 `motion_gate`；`UnitedPosition.MotionGate()` 快照 |
| 2 | 位姿是否有效 | `/api/state` 的 `robot_pose_valid`；`WorldState.pose` 的 `valid` / `pose_dead` / `source`；首次采样可能返回 `POSE_NOT_FOUND`，连续采 2–3 次再判断 |
| 3 | 是否在禁区/被护栏限速 | 面板雷达与禁区几何；执行分支里的 `restricted_recovery` |
| 4 | 输出有没有下发 | 策略档案本拍的事件与函数时间线：许可、`RobotMoveVector` 请求、`velocity_guard` 裁剪和底层返回；四条速度线见[速度曲线与速度参数](speed-profile.md) |
| 5 | 托管模式谁持有控制权 | `/api/state` 的 `owner`、`suspended_owners`、`strategy_pending`、`strategy_retry_pending`、`last_revoke_reason`；策略档案的 `MotionPermission.*` 与 `UartService.<op>` 事件及 `permission_reason`，见[命令为什么没有生效](strategy-trace.md#托管运行时命令为什么没有生效) |
| 6 | 串口/端口是否被占 | 模拟器机器人 1 命令端口 `20001` 是否被占；`lsof -i :20001`；面板会停掉占串口的策略；有托管服务时不要把直连脚本混跑 |
| 7 | 配置后端是否匹配 | `RoboInfo.Bit` 是 `IL` 还是 `SIM`；`config.json` 与固件协议是否配套 |
| 8 | 串口协议是否配套 | 新上位机配旧固件（`Electronic-Design 61ac378` 之前）会一直 CRC/握手失败；看日志 `BoardError(code, offset)`/CRC 错；上位机与固件必须同批切换 |
| 9 | 是不是被 post-gap 航向恢复挡住 | `Sensor.heading_recovery_pending`、`pose_mode_reason=post_gap_yaw_jump`；恢复未决时 `GetPose()` 返回 `None`，导航不会按旧坐标闭环 |

### 有球却判丢球 / 丢球

先分清「视觉没看到球」还是「持球判定没通过」：看 `BallStatus()` 的输入（机体系球位、盘球电流、捕获窗口）与 `/api/state` 的 `ball_pos_cm` / `has_ball`。常见分支：球在嘴前窗口外、电流未受载且 `BALL_STATUS_REQUIRE_LOAD=True`；若走 MLP 策略，还要看踢球后的重新武装窗口（`KICK_REARM_S = 1.0 s`）。在档案里按时间轴定位到对应一拍，核对原始观测、显式决策事件和函数时间线；业务持球判断若未用 `trace.decision` 标注，就只能看到原始值，不能期待旧版 `BallStatus` 组件界面。

### 机器人方向反了

| 可能原因 | 检查 |
| --- | --- |
| 机体系约定用反 | 代码里是 x 前、y 左；相机/检测结果转到机体系时用 `_to_robot_frame`，前相机是 `(plane_y, -plane_x)` |
| 电机/端口配置 | `config.json` 的电机端口与方向配置；换机后不要复制旧机配置 |
| 场地系镜像 | 进攻方向由 `attack_direction` 决定；`Field*` 与 `Robot*` 不要混用 |
| 标定/安装角 | 标定页确认前相机 yaw 与横向偏置；四路外参没全过之前，方向问题先查观测 |

早期 FAQ 里提到的 `invertYawSignForSoftware` 在当前 `ReasonData/config.py` 中**没有找到**，属于待验证项；同时 `AGENT.md` 的硬约束是**不要新增 `*_offset` / `*_scale` / `XEL_*` 纠偏环境变量**来把方向「拉回来」——先在坐标变换或配置里改对，再加旋钮只会让问题复发。

### 程序退出后机器人还在动

| 检查 | 说明 |
| --- | --- |
| 策略有没有 `try/finally` | `finally: chassis.stop(); peripheral.Dribble(False); UnitedPosition.Stop()`，见 `GETTING_STARTED.md` |
| 是否被 SIGKILL / 断电 | Python 退出处理不保证执行；死亡进程不会替你停车 |
| 部署方式 | systemd 服务被停后是否还有残留的旧进程/旧面板占着串口 |
| 面板手动控制 | 面板退出会停手动控制并关盘球，但普通 `Ctrl+C` 不能替代策略里的安全收尾 |
| 新版本修复 | v9.0.0-rc.1 的 CHANGELOG 记录了「退出/关停强制零执行器（#82）」，确认目标机是否带该修复 |

排查命令：`pgrep -af "Lsh-Macau|MLPStrategy|control_panel|vision_utils"` 看残留进程；`sudo fuser /dev/ttyUSB0`（或 Jetson 的 `ttyTHS`）确认串口占用；必要时先断电再重启运行时。

### 视觉跳变

| 现象 | 先查 |
| --- | --- |
| 检测框位置对不上 | 640×640 补边后的检测 y 不是 640×480 的像素 y：`raw_y = det_y - 80`（640×480 输入）；先映射回原图再裁图验证 |
| 跑久了「视觉坏了」 | 是否两套视觉抢相机/GPU；单路掉帧后 batch 是否补齐到 4 |
| 终端报「Hailo 掉线 / 正在重连 / 已恢复」 | 快照 `hailo.state`/`hailo.reason`、`xel-vision` 重启记录；恢复顺序是先重扫 PCIe、失败立刻重绑 host、3 s 关不掉旧连接则退出进程由 systemd 1 s 拉起；只在假设备上验证过 |
| 终端报「USB 掉线」或「USB 没接上」 | 日志里的设备名（哪路摄像头 / CH340 / 摄像头 hub）与断开时长、`lsusb`；提示只报告不重连 |
| 某一路相机消失 | USB 重枚举导致 `/dev/videoN` 变化；用 `by-path` / `by-id` 稳定路径并在 `Vision.CameraDevices` 显式配置 |
| 观测过期仍被当有效 | 查视觉结果时间戳与新鲜度门限；`test_vision_stale_results` 覆盖此类回归 |
| 球门距离明显偏近 | 地面单应远距离外推不可信；雷达与球门表使用几何门位，视觉只保留遮挡扇区/检测框 |
| 球门颜色突然全空 | 同帧原图色块证据不足（`goal_color.confirm_goal_color` 返回 `None`）；换角度/补光，别绕过颜色确认 |
| 球位比实车偏近（横向运动时） | 旧版横向模糊会把球宽拉大；确认含 `36c1663`/`7f7a0be`，再看 `sigma_cm` |
| 球坐标整体滞后/超前 | 位姿未按采集时刻对齐或 `Calibration/BallPoseDelayMs.txt` 填错；默认 0 表示未校准 |

### 定位漂移

| 证据 | 判读 |
| --- | --- |
| `/api/state` 的 `vision_pose.reason` | `no_extrinsics`（缺外参）、`too_few_points`、`no_prior`、`poor_fit`、`ambiguous`、`error: …` |
| `sigma` / `inlier_ratio` / `n_inliers` | 内点率 `< 0.3`、`σxy > 5 cm`、`σyaw > 3°` 不输出解 |
| 场地 180° 对称 | 没有先验且无可跟踪解时视觉定位会拒绝输出；先验航向用于区分 180° |
| 下位机单帧跳变 | 超过 `15 cm` 的跳变若视觉不支持新值，保持上一可信值 |
| 视觉修正开关 | `VisionPoseCorrection` 默认关闭；航向从不被视觉修改，运动控制直接读 IMU |
| 航向镜像/丢位姿后恢复不了 | 看 `heading_recovery_pending`、`vision_heading_conflict`、`_pose_gap_pending`；恢复要求回到原位同向或候选连续 0.8 s 一致（`YawContinuityGate`），期间 `GetPose()` 为 `None` 且不喂视觉先验 |
| 裁判已 STOP 却报定位冻结 | 旧版把三元组重复直接当 ESKF 停摆；现只有未确认停车才算 `stall`，恢复要两次不同新更新（#113） |

验证工具：`Tools/calibration_check/rotate_in_place.py` 原地转圈，对比 `vision_pose` 与下位机位姿；`Tools/field_acceptance/vision_pose_check.py` 通过面板 HTTP 接口统计有效率、抖动与单帧跳变。更完整的现场教训见团队日志中「标定和测距」一节。

!!! warning "不要用参数补偿掩盖定位问题"
    `AGENT.md` 明确禁止新增补偿/缩放/偏置类可调参数、`XEL_*` / `ROBOCUPX_*` 纠偏环境变量，或靠落盘标定/采集数据在运行时「拉回」结果；唯一例外是盘球电流检测的 `dribble_calib.json`。先定位算法或标定问题。

## 策略运行档案（STRATEGY_TRACE）

完整的字段、配置矩阵、双向定位、离线导入和开销数据见[策略追踪与函数时间线](strategy-trace.md)。现场最小流程（在 `Software/src` 下）：

```bash
# 默认 Trace.Enabled=true：自动记 events.jsonl + 退出/异常时的 scene.coredumpy
python Lsh-Macau.py

# 要按函数走线，在 config.json 显式开启（默认 Native=false）：
# {"Trace": {"Enabled": true, "Native": true, "NativeArgs": false}}

python -m strategy_trace show <RUN_ID> --limit 50
python -m strategy_trace export <RUN_ID> /tmp/run.xeltrace.zip
python -m strategy_trace import /tmp/run.xeltrace.zip
```

每次运行默认写 `log/runs/<UTC时间_PID_随机编号>/`（`XEL_TRACE_DIR` 可改父目录；`XEL_TRACE=0/off/false` 最高优先，关闭全部记录；`XEL_TRACE=1/on/true` 只强制事件，不改变 Native）。是否真正录到函数时间线，以 `metadata.json` 的 `trace_mode.effective` 和顶层 `native` 为准；缺 VizTracer 或初始化失败时保留事件并写降级原因，不会假装有 `trace.json`。旧的 `XEL_TRACE_COMPONENTS`、`tools.review`、组件复盘字段已经退出主线，不要照旧命令跑。

下载 `.xeltrace.zip` 后，在另一台电脑用只读面板导入：

```bash
python src/control_panel.py --host 127.0.0.1 --port 8080 --no-runtime --no-vision
```

浏览器打开「策略追踪」页导入 `.xeltrace.zip`。导入只读 JSON/源码，不执行档案中的 Python。**点击左侧轨迹/拖时间轴 → 右侧 Perfetto 定位到对应函数区间；选择函数/区间 → 左侧轨迹回到对应时刻。** 运行中点「保存现场」只在下一个 step 边界冻结函数采集并写 coredumpy，不是每帧零开销操作；运行中「下载 dump」可能还不含 `trace.json`。

档案回答三类问题：

| 问题 | 先看 |
| --- | --- |
| 场上怎么走、这一拍调用了哪些函数/多久 | 左侧轨迹 + 右侧 VizTracer 函数时间线；`file_info.json` 保留启动时源码行号 |
| 业务为何选这个分支、输出了什么 | `events.jsonl` 中显式 `decision`/`output`/`constraint` 事件及其 `cause_id`（策略需用 `trace.decision`/`trace.because` 标注；原生调用不等于任意 `if` 的数据流） |
| 没装 VizTracer、只有事件时为何没动 | `strategy_trace.navigation_calls(events, metadata)` 按 `cause_id` 复盘 `Pos2Pos`/`velocity_guard`；样例在 `src/tests/fixtures/issue96_navigation/` |

!!! note "档案的边界"
    调用过某方法不代表策略用了它的返回值；**输出记录不证明车轮实际运动**。`tick=0` 的启动/退出/后台线程记录不是周期号。Native 含参数实测会明显超期（P50 约 26 ms），只应在暂停控制后诊断；Native 无参数也有额外开销。默认只开事件；缺函数时间线、页面 503、误用 `tools.review` 时先按[策略追踪页](strategy-trace.md)核对。

## 证据纪律

- **采样要多次**：`FieldRobotPose()` / `FieldPeerPose()` 第一次调用可能返回 `POSE_NOT_FOUND`，至少连续采 2–3 次再判断链路坏了。
- **协议读源码**：字节布局、帧长、CRC、字段顺序先读固件，不要从现象反推协议。
- **视觉只有一套**：面板和策略共用 `SharedVisionClient`；两套同时跑会抢相机和 GPU。
- **测完收资源**：相机、串口、视觉 UDP 端口都是独占的；用完 `pgrep` 确认进程已退出，`fuser` 确认设备已释放。
- **先修算法，再谈参数**：参数只能用于物理上无法建模的量，不能用来掩盖坐标、标定或时序错误。

## 延伸阅读

- [架构总览](architecture.md)：五层边界与组合根。
- [控制面板](modules/panels.md)：面板字段、手动控制与策略追踪页。
- [测试与验收](testing.md)：门禁测试与实机验收命令。
- 接口语义：对应 Software 仓库的 `docs/interface_semantics.md`（公开站不提供该文件链接，按反引号路径在仓库内查找）。
- 团队日志：[2026 年 9—10 月 Software 与模拟器工作日志](../team/log/2026-10-19_Software与模拟器工作日志.md)（相机事故、标定、射门与 LINK 的现场复盘）。
