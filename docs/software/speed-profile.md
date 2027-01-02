# 速度曲线与速度参数

> 本页综合本地 `Software/docs/SPEED_PROFILE.md`、`ReasonData/speed_profile.py` 与 `LunaPre/motion/chassis.py`（实核提交 `58e9900`，2027-01-01）。
> 它把「策略想要多快」「导航约束后给多快」「最终下发了什么」「底盘实测多快」拆成可分别检查的四层，并说明面板里调速度到底改了什么。

面板的 **总览 → 速度** 显示最近 6 秒的平移速度与本拍约束原因。展开 **候选参数 · 预览与应用**，改值后先点 **预览**，对照转向降速曲线、四轮输出和量程，再点 **应用**。看到“已申请”时仍以“当前生效参数”为准：真正写输出的线程还没取到快照时，申请会继续等待。

## 单一来源与默认值

默认数值只来自 `src/ReasonData/config.py` 的 `Preference.DEFAULT_CONFIG`（`MaxWheelRPM` 在 `Chassis`，其余在 `Motion`），`PROFILE_SPECS` 不再复制默认值。合法性、类型、单位、定义域由 `ReasonData/speed_profile.py` 的 `validate_speed_profile` 统一判定：**候选参数与内存配置共用同一口径**。

| 参数 | 单位 | 定义域 | 默认（`58e9900`） | 作用 |
|---|---:|---|---:|---|
| `MaxWheelRPM` | RPM | 1..1000 整数 | `1000` | 最终指令的绝对轮速上限 |
| `EnableTurnTranslationDerate` | — | bool | `true` | 转向平移降速开关 |
| `TurnTranslationScaleWz` | deg/s | ≥ 0 | `120` | 降速拐点；不超过 1e-6 时不降速 |
| `TurnTranslationMinScale` | — | 0..1 | `0.85` | 满载转向时平移保留比例 |
| `EnableCoupledWheelAllocator` | — | bool | `true` | 耦合轮速分配 |
| `WheelAllocatorSaturationMode` | — | `preserve_twist` / `turn_first` / `rotation_first` / `translation_first` / `planar_first` | `preserve_twist` | 超限时保留什么优先 |
| `NormalizeWheelOutput` | — | bool | `true` | 超限等比缩放（`false` 时逐轮截断） |
| `EnableWheelSlewLimit` | — | bool | `true` | 轮速斜率限制 |
| `TractionWheelSlewRate` | RPM/s | ≥ 0 | `6000` | 斜率上限 |
| `TractionDtMax` | s | 0..1 | `0.08` | 斜率最大步长 |

校验只接受实际 `bool`；数值拒绝字符串、NaN/Inf、超大整型；`MaxWheelRPM` 必须是 1..1000 的整数（旧配置里的整数值浮点如 `500.0` 会归一化为整数）。非法已加载值回落到默认值，唯独非法 `MaxWheelRPM` 会让上限归零。IL 还受装配时硬件配置约束，预览和申请都不能把上限提高到启动值以上。

## 状态归属与生效时机

- 每台 `Car` 持有私有、整张替换的参数快照（copy-on-write），**不修改共享 `Settings`**；`MotionBackend` 的 getter 与 `VelocityLoop` 读同一份快照。
- `chassis.ApplySpeedProfile(candidate)` 校验后发布 `pending`。校验失败保留生效快照和上次成功申请。连续成功申请取最后一份，以生效快照为基准合并；空 `{}` 取消未生效申请。
- 真正写输出的线程每个输出拍最多取一次快照：直接输出在 `RobotMoveVector` 入口选定，内部 `SetMotor` 不重复选；速度环在 `apply_velocity_loop` 的 `loop.step` 前选定；单独调用 `SetMotor` 也会选。
- `Apply` 返回的 `effective` 始终是当前实际执行快照；参数整体替换完成后才变化。官方文档明确说明：**调试结果只在内存中生效，重启恢复初始配置**。要持久化，应把已确认的参数写进受版本控制的默认/部署配置流程，而不是把面板调试当成自动落盘。

### 面板、同进程和托管模式

- 面板只访问同进程已装配的 `Car`，读曲线不抢占控制权、不启动设备；`--no-runtime` 未装配底盘时返回 `chassis_not_assembled`。
- 另一个策略进程有自己的参数快照。托管模式下策略持有控制权时，速度图上的请求、约束结果和生效参数由该策略以至多 10 Hz 上传；超过 0.3 s 或换权即失效。实测速度是面板读到的底盘反馈。
- **候选参数的预览、应用仍作用于面板本地 `Car`，不能远程改写另一个策略进程的参数。** 在托管串口模式中申请生效还需请求体顶层带当前手控页的 `control_token`。通过 `GET /api/state` 返回的 `GetVelocityDiagnostics` 诊断核对生效值；另一页提交或实际参数变化后要重新预览再申请。
- 网页入口仍在 `web/control_panel`，速度组件与样式由 `src/panel_static` 提供，两处要一起部署。

接口：`POST /api/speed-profile/preview`、`POST /api/speed-profile/apply`，候选放在请求体的 `candidate` 字段。例如预览可直接发送：

```json
{"candidate": {"MaxWheelRPM": 395}}
```

在已装配的应用中也可直接调用：

```python
chassis.PreviewSpeedProfile({"MaxWheelRPM": 395})   # 只计算预览
chassis.ApplySpeedProfile({"MaxWheelRPM": 395})     # 发布候选，在下一输出拍生效
diag = chassis.GetVelocityDiagnostics()
effective = diag["speed_profile"]["effective"]       # 复核真正生效的快照
```

## 从机体速度换算到轮速

**开环和速度环都直接发轮端物理 RPM**（2027-01-01 起，`e720762`）：机身到轮子的换算只用轮半径 `r` 和底盘半径 `R`（`Chassis.WheelRadiusM=0.029`、`RobotRadiusM=0.09`，单位 m），不再有旧版开环对全部电机乘的 1.3 倍率，也没有 `Chassis.YawRateScale`。忽略取整与限幅时，纯前进每轮 `|vx| × 60 / (2πr)` RPM，纯转向每轮 `|wz_deg_s| × R / (6r)` RPM；例如 `r=0.029`、`R=0.09` 时 100 °/s 约每轮 52 RPM。直连与托管串口共用同一套电机方向映射和最终 RPM 限幅（按电机安装方向变号）。反馈仍用传感器实测值。

升级后首次读到旧 `config.json`，迁移逻辑会把它备份成 `cfg.cache.json` 并删掉失效的 `YawRateScale`；旧值不会参与换算。

### 迁移旧策略里的速度请求

下表只用于估算怎样保留旧版**稳态轮速**；新代码直接传目标 m/s 与 °/s，**不要再乘旧系数**。

| 旧运行方式 | 纯平移请求 | 纯转向请求 |
|---|---:|---:|
| IL 开环，旧旋转比例 1.0 | ×1.30 | ×1.30 |
| IL 开环，旧旋转比例 0.72 | ×1.30 | ×0.936 |
| IL 速度环，旧旋转比例 1.0 | 不变 | 不变 |
| SIM 直接输出机体速度 | 不变 | 不变 |

旧版 IL 开环在轮速取整后乘 1.3，旋转分量在取整前还乘旧旋转比例；速度环没有 1.3。混合运动时转向降速、加速度斜坡和轮速上限都会影响结果，别批量放大 PID 或限速阈值。

### Eleos 的开环参数档

主机短名 `eleos`、IL 后端、`Motion.VelocityLoop.Enabled=false` 时，`ReasonData/skill_profile.py:use_eleos_open_loop()` 为真，各技能启动即用下表（`eleos_open_loop_tuning()` 等）；其他机器、SIM 与速度环路径保留通用默认值。直接调 `RobotMoveVector`/`RobotMoveTwist`/电机接口仍用原始物理单位。

| 入口 | Eleos 开环 | 约束 |
|---|---|---|
| MLP（`EleosOpenLoopExecutor`） | 平移斜率 3.25 m/s，航向 3.9 /s | 合速度 2.5 m/s，角速度 360 °/s，目标航向 ±120° |
| `Navigation.Pos2Pos` | 平移比例 0.0208，微分 0.000065，巡航上限 1.885 m/s | 行进转向 7.8 /s，最高 195 °/s；策略可临时压低上限 |
| `LockBallSlip` | 前向 0.0585，横向 0.0286，转向 3.64 /s | 上限 1.755 m/s、0.754 m/s、364 °/s；吃球速度 0.312 m/s |
| `Lsh-Macau` 近区 | 进近 1.30 m/s，交接 0.325 m/s，滚动接球末速 0.195 m/s | 进近转向 3.9 /s、最高 156 °/s，16 cm 交给锁球控制器 |

刹车曲线 `v² = v_end² + 2ad` 的减速度项按速度比平方换算（底盘斜坡与轮速上限不变）；`Pos2Pos` 到点还留 0.18 s 给响应与迟到的一拍，按 `v×0.18 + v²/(2a) ≤ 剩余距离` 限高增益请求。这些数字是按取消倍率前的响应推算的，**未在真车复测**；面板或本机 JSON 若热更新追球 PID，注意会覆盖这些值。

## 从机体系目标到轮速

1. `RobotMoveVector` 接受机体系 `(vx, vy, wz)`，前、左为正，平移 m/s，角速度 °/s。**导航保护先限制目标**，然后分配器把平移与旋转换算成四轮 RPM。
2. 耦合分配开启时，平移轮速先乘 `1 − min(1, |wz| / 拐点) × (1 − 最小比例)`。关闭降速、或拐点不超过 1e-6 时系数为 1。以拐点 120 °/s、最小比例 0.6 为例：wz 为 0、60、120、180 °/s 时比例依次是 1、0.8、0.6、0.6。
3. 超限时按模式保留合成比例（`preserve_twist`），或优先给某种运动分配余量。关闭耦合时直接相加。最后按轮口排序，执行归一化或截断、斜率限制、舍入和绝对上限校验；IL 在电机方向与增益变换后再次限幅。
4. 物理限幅 `limit_wheel_command` 先舍入，再按整数轮速上限钳位。调试旁路 `bypass_wheel_limits` 可跳过中间分配与斜率限制，**最终限幅始终生效**。上限无效时四轮都输出零。

`Motion.VelocityLoop` 默认 `Enabled=false`；它与上面这组速度参数是不同层：速度环加入加速度受限参考和反馈 PI，轮速分配/降速/限幅始终存在。反馈超过 `FeedbackMaxAgeS` 不参与闭环（默认 0.08 s）。

## 只读诊断 `GetVelocityDiagnostics()`

只读内存缓存/快照与可选 `VelocityProvider`，不读串口、不发指令、不改变状态。字段含义：

- `requested_body` / `applied_body`：m/s、m/s、deg/s。`applied_body` 是**导航约束后**的目标。`applied_is_measured` 恒为 `False`，`applied_source` 标明来源；超过 0.3 秒未更新时两者同时消隐，不能把旧值当当前指令。
- `constraint_reason`：当前约束/拒绝原因。直接控制、stop、拒绝、guard error、stale 都不残留上一帧成功的 `requested`/`applied`。
- `measured_body` / `measured_available` / `measured_source`：IL 把 0x03 报文的 ESKF 场地速度按缓存 yaw 旋回机体系。样本超过 0.5 秒、分量非有限或缺测时曲线留空；角速度源于 yaw 差分，无法计算时单独留空。
- `last_wheel_output`：底盘最近一次交给输出回调的四轮整数 RPM；实际串口写入和应答另查通讯诊断。`wheel_limit_reason` 可为 `max_wheel_rpm_cap` / `max_wheel_rpm_invalid` / `invalid_wheel_value` / `permission_denied` 或 `None`。
- `speed_profile`：`effective`（私有快照）、`pending`、`last_apply`。
- `limits`：与预览共用 `wheel_speed_limits`，含线/角量程与 `wheel_rpm_cap`。

!!! tip "先分清四条线"
    `requested_body` 是策略/导航下发的请求，`applied_body` 是导航速度护栏允许的目标，`last_wheel_output` 是底盘交给输出回调的整数轮速，`measured_body` 才是反馈实测。它们不相等是排查线索，不是同一个数字的四种别名。`applied` 不是实测，`last_wheel_output` 也不是物理轮速。

## 复现与回归

基准命令在 `Software` 仓库根目录执行，强制使用回环 SIM、内存桩输出和注入的 ESKF 样本，不写硬件：

```bash
cd src
python -m tools.velocity_bench --samples 20000 --warmup 500
```

2026-12-17 在 Orin Nano Super 上各跑三轮，每轮预热 500 次、计时 20,000 次。计时是 Python 函数调用，不含网络、浏览器绘制和物理延迟；偶发最大值仍可能超过预算。

| 调用 | 三轮 p99（ms） | 全部轮次最大值（ms） |
|---|---:|---:|
| 无反馈诊断 | 0.0420 / 0.0418 / 0.0423 | 1.8594 |
| 有反馈诊断 | 0.0480 / 0.0481 / 0.0485 | 0.2049 |
| 参数预览 | 0.1619 / 0.1608 / 0.1631 | 2.0528 |

三轮诊断 p99 均低于 #20 的 0.5 ms 预算；这不等同于实车物理闭环或比赛验收。原始数据见本地 `docs/reviews/issue20-skemma.json`。回归：

```bash
python -m pytest -q src/tests/test_speed_profile.py src/tests/test_panel_speed_profile.py
node --test web/control_panel/tests/velocity.test.mjs
```

速度组件与样式在 `src/panel_static`，前端测试入口当前仍在 `web/control_panel/tests/velocity.test.mjs`；两处要一起部署。

## 延伸阅读

- [运动控制](modules/control.md)：速度原语、速度环、安全链与常见抖动/方向问题。
- [托管运行时](managed-runtime.md)：跨进程状态、手控 token 与停稳语义。
- [策略追踪与函数时间线](strategy-trace.md)：把速度诊断和策略决策、函数调用放进同一时间线。
- 原始文档：`Software/docs/SPEED_PROFILE.md`、`Software/docs/reviews/issue20-skemma.json`；函数签名和参数类型见 API 参考与 `strategy_trace` 同级的源码参考。
