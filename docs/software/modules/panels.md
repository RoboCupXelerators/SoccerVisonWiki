# 控制面板

控制面板是机器人的现场单页控制台：`src/control_panel.py` 在本机启动一个 HTTP 服务。当前实际装配的页面组件和样式在 `src/panel_static/`（无构建步骤的原生 ES modules）；`web/control_panel/` 保留入口页、文档与前端测试。默认端口 `8080`，默认监听 `0.0.0.0`；相机画面、雷达/里程、速度曲线、标定、手动控制、配置表单和策略追踪都在同一个页面体系里。它既是调参入口，也是现场排障时判断「软件看到的世界对不对」的第一手证据。

!!! warning "直接模式先停策略；托管模式别另起面板"
    **直接模式**下面板启动会调用 `stop_serial_port_users()`：如果串口被正在跑的策略占着，它会先 `systemctl --user stop lsh-macau`（或对进程发 `SIGINT`）把策略停掉；用完要手动恢复策略，不要在比赛进行中随手点开面板。**托管模式**不是这个语义：三项用户服务中已有 `xel-panel`，经 socket 接常驻串口/共享视觉，默认只读，策略用 `xel-run` 独立启动/切换。常驻串口服务不会被直接面板停掉；直接模式会把占用的常驻服务当成冲突并提示改用 `XEL_UART_SOCKET`。详见[托管运行时](../managed-runtime.md)。

## 启动与端口

在机器人上（推荐）：

```bash
source venv/bin/activate
python src/control_panel.py            # 默认 0.0.0.0:8080
```

托管模式已运行 `xel-panel` 时，单元默认监听 `0.0.0.0:8080`，局域网可直接打开 `http://<hostname>.local:8080`（也可用 SSH 转发），**不要按上面命令再起一个**；只允许本机时把单元 `ExecStart` 的 `--host` 改回 `127.0.0.1` 并重启。面板没有网络身份认证，手控令牌只隔离页面会话，仅供可信网络使用。单独调试/离线复盘才使用 `--no-runtime --no-vision` 的只读本机实例。

只读回放（在本机看下载的档案，不连机器人）：

```bash
python src/control_panel.py --host 127.0.0.1 --port 8080 --no-runtime --no-vision
```

| 参数 | 默认 | 用途 |
| --- | --- | --- |
| `--host` | `0.0.0.0` | 监听地址；只在被信任的队内网络使用 |
| `--port` | `8080` | HTTP 端口，页面地址 `http://<机器人地址>:8080/` |
| `--idle-timeout-seconds` | `0` | 超过该秒数没有浏览器请求就退出（Kaiser 用 `120`）；`0` 表示常驻 |
| `--jpeg-quality` | `75` | 相机/MJPEG 画面质量 |
| `--web-dir` | `web/control_panel` | 前端静态文件目录 |
| `--no-vision` | 关 | 不附加视觉，只跑面板 |
| `--no-runtime` | 关 | 不初始化 LunaPre 运行时，位姿不可用；适合离线看档案 |
| `--attach-runtime` | 关 | 已废弃的兼容参数，运行时默认就会初始化 |

控制面板是**单进程**：HTTP 服务、视觉附加、手动控制、标定、档案接口都在一个 Python 进程里。浏览器只是客户端，页面本身没有构建产物，断网也能在机器人局域网内使用。

## 页面与默认功能

前端按 hash 路由分成六个主页面，每个页面导出 `{ title, stateIntervalMs, mount(root) }`，离开页面时统一清理定时器和监听器：

| 页面 | 内容 | 主要后端接口 |
| --- | --- | --- |
| `#/overview` | 整合雷达（可叠加车周影像背景）、球/自身/队友读数、速度曲线与候选参数、四向墙距、四路缩略图、托管服务控制 | `/api/state`、`/api/surround/frame`、`/api/speed-profile/*`、`/api/services*` |
| `#/vision` | 四路相机与车周环视两段，检测框、耗时、相机状态 | `/api/cam/<slot>`、`/api/state` |
| `#/control` | 手动控制参数与说明、定位重置、底层连接状态 | `/api/control/*`、`/api/pose/reset` |
| `#/calibration` | 相机标定（内参/外参/AprilTag 校验）、盘球实时电流曲线与功率调节、功率曲线 | `/api/calib/*`、`/api/dribble/*`、`/api/lockball/curve` |
| `#/trace` | 策略运行档案：轨迹回放 + VizTracer 查看器 | `/api/traces*`、`/trace-viewer/*` |
| `#/settings` | 由 `/api/config/schema` 生成的配置表单、追球测试入口 | `/api/config`、`/api/config/schema`、`/api/lockball/test` |

旧链接 `#/surround`、`#/dribble`、`#/lockball` 仍然可用，会落到对应页面的对应分段。配置写入走 `/api/config`，只保存与默认值不同的覆盖项；`/api/config/schema` 负责生成表单，不在前端硬编码字段。

### 托管服务重启/停止（概览页）

托管运行模式（`xel-panel` 单元设置了 `XEL_UART_SOCKET` / `XEL_VISION_MANAGED=1`）下，总览页提供
`xel-vision`（`id=vision`）和 `xel-uart`（`id=uart`）的重启/停止按钮：

| 接口 | 作用 |
|---|---|
| `GET /api/services` | 每项服务的 `unit`、`managed`、`available`、`active_state`、`main_pid`，以及正在进行的 `operation` 与最近一次 `last` |
| `POST /api/services/vision/restart` / `stop`、`POST /api/services/uart/restart` / `stop` | 通过 `systemctl --user` 在后台线程执行，HTTP 立即返回；同一时间只允许一个服务动作 |

直连面板或模拟器下返回「仅托管运行模式可用」，不会去操作 systemd（视觉/串口归本进程所有）。
停止 `xel-uart` 会断开串口控制，先确认机器人停稳再点。

!!! note "雷达图层已经收窄"
    前端 README 明确：雷达**不再叠加 LiDAR 点云**，后端只提供四向墙距，点云接口和紫色墙段绘制已移除；墙距仍在总览和视觉页显示。球门显示的是 `x=±109.5, y=0` 的几何门位，颜色侧由视觉观测的场地 x 符号学习，视觉观测值只保留在 tooltip 和 `/api/state` 里供诊断。

## 相机与视觉监控

- 四路相机画面走 `/api/cam/<slot>`，支持 JPEG 质量参数；视觉页会同时显示检测框和每路推理耗时。
- 面板不自己 `new` 一套视觉，而是通过 `SharedVisionClient` 连接到共享视觉服务；如果没有生产者，才由面板拉起一份，并在进程退出时按所有权 PID 回收（`XEL_VISION_OWNER_PID`）。这样避免「面板 + 策略各起一套视觉」抢相机和 GPU。
- 车周环视由后端后台线程按 8 Hz 拼帧缓存，前端 100 ms 轮询最新帧，单帧端到端约 50–150 ms；标签页隐藏或关掉「车周影像」后，后台线程 5 s 内停手。
- 曝光初始化是流程而不是一次参数：等待稳定 → 读取保存的曝光偏置 → 按亮度/高光补偿 → 重启后继续使用持久化配置。高光压缩曾被加入又回退，**当前默认行为以 `PreProcess.py` 与 `merged_settings.py` 的实际配置为准**。
- 相机设备名可能因 USB 重枚举变化。需要固定到某一路时，在 `Vision.CameraDevices` 里写 `/dev/v4l/by-path/` 或 `/dev/v4l/by-id/` 的完整路径，不要把稳定路径直接写进 `CamPorts`。

!!! warning "视觉只能有一套"
    两套视觉同时存在会抢四路相机和 GPU：实测出现过温度 98.8 °C、热节流 1638 次、TRT 因 batch 从 4 变 3 直接报错、四路一起停更。面板和策略必须共用同一套视觉服务；排障时先 `pgrep` 看有没有重复进程。

## 雷达、定位与车辆状态

`/api/state` 是前端唯一的周期轮询源，一次返回机器人、球、队友、底盘、运动闸门、视觉链路和定位结果。和调试最相关的字段（以 `control_panel.py` 的实际键名为准）：

| 字段 | 来源 | 用途 |
| --- | --- | --- |
| `robot_x_cm` / `robot_y_cm` / `robot_yaw_deg` / `robot_pose_valid` | Bits 位姿 + 仲裁 | 判断机器人是不是「有定位」 |
| `robot_heading_*` | 朝向候选、来源与运动可用性 | 方向/IMU 相关问题 |
| `vision_pose` | 场地线视觉定位 | 与下位机位姿对账；看 `valid`、`reason`、`sigma`、`inlier_ratio` |
| `ball_pos_cm` / `has_ball` | 视觉 + 持球融合 | 球机体系位置与持球标志 |
| `chassis_list_cm` / `peer_pose_field_cm` / `peer_online` / `peer_missing` | 检测层 + 身份层 | 场上其他机器人与队友身份 |
| `vision_status` | 共享视觉 | 视觉是否在出帧、哪一路失败 |
| `motion_gate` | 运动闸门快照 | 裁判/安全闸门是否允许运动 |
| `ball_pos_raw` / `ball_pixel_point` / `ball_pixel_points` | 视觉原子发布的原始机体系球坐标与四路 letterbox 坐标（#150） | 区分「输出位置错」与「检测/投影错」；与 `ball_pos_cm` 同批 |
| `status_led_enabled` / `led_ack` | 串口服务状态（自动状态灯开关与最近一次灯指令应答） | 灯不亮/不切换时先看是否被 PAGE 关闭 |
| `owner` / `suspended_owners` / `strategy_pending` / `strategy_retry_pending` / `last_revoke_reason` | 托管控制权快照 | 谁在控制、为什么失权、是否在等停车或裁判 |

定位重置走 `POST /api/pose/reset`（界面在 `#/control`）。视觉定位的排障重点不是「数字对不对」，而是先看 `reason`：`no_extrinsics`、`too_few_points`、`no_prior`、`poor_fit`、`ambiguous`、`error: …` 分别指向标定、场景、先验、拟合或歧义问题；面板只在有完整位姿时才向视觉推送先验（10 Hz）。

本轮新增：

- **车周环视/鸟瞰改按采集时间取位姿**（`8da1465`）：`surround_frame_with_pose` 用每帧采集时刻（面板 `_panel_pose_for_capture` 的历史位姿，或 `GetPoseAt`）对齐球/环视投影，鸟瞰图改由三维 `CameraModel` 反投地面，不再用“最新位姿贴旧图”。
- **纯视觉模式下不再伪造场地位姿**（`5d9559d`、#128）：拿不到有效场地系位姿时接口返回不可用，前端状态栏显示「位姿不可用」而不是显示旧值或 `(0,0,0)`。
- **状态栏区分裁判锁定与“未持权”**（`6ed042a`、#118）：裁判锁定/运动受抑制优先显示对应状态；只有一个已登记策略且不在持权时显示“未持权”，不再猜“需要重启策略”；观察者连接上的 `resuming` 不会被算到策略头上。
- **运行时长用单调钟并显示天**（`b62eaf1`、`c04fbce`）：系统时间被校时会跳变的问题已修，长运行显示 `Nd`。

## 标定与盘球

`#/calibration` 把三类现场标定合到一个页面：

| 分段 | 能做什么 | 后端 |
| --- | --- | --- |
| 相机标定 | fisheye 内参三步向导、AprilTag 一键外参、校验；保留旧棋盘格手动外参兜底 | `/api/calib/start`、`/api/calib/capture`、`/api/calib/auto`、`/api/calib/save-intrinsics`、`/api/calib/extrinsics/*` |
| 盘球电流 | 实时电流/球距 + 实时电流折线图（`GET /api/dribble/current`）、功率滑动条、带载与空转 JSON 采集、一键分析和标定落盘 | `/api/calib/frame`、`/api/dribble/current`、`/api/dribble/calib/*` |
| 功率曲线 | 拖点编辑盘球功率曲线，按 mtime 热更新 | `/api/lockball/curve` |

标定文件保存在 `src/ReasonData/data/Calibration/`，旧文件会被备份而不是就地覆盖。**四路标定全部通过之前，不要把某台机器的偏置复制到另一台**；2026-10 的现场记录里只有前相机的 yaw 与横向偏置做过实测补偿。

## 手动控制与安全边界

手动控制的唯一入口是顶部状态栏的「手动控制」开关。打开后任意页面都能用 W/A/S/D、空格射门、R 盘球，鼠标左右移动转向，手柄跟随同一个开关；按 Esc 释放鼠标。

| 安全机制 | 行为 |
|---|---|
| 指令心跳 | 前端约 100 ms 续一次；后端超过 `CONTROL_COMMAND_TIMEOUT_S = 0.45 s` 没收到新指令就执行失联停车 |
| 页面隐藏/关闭 | 自动停用并释放鼠标；切到别的窗口会松开所有输入；输入框聚焦时不响应驾驶键 |
| 运动权限 | 裁判未放行时，手动控制同样被运行时权限门控拦截 |
| 进程退出 | 面板退出时停手动控制、关盘球；但普通 `Ctrl+C` 不能替代策略里的 `finally: chassis.stop()` |
| 标定/外参期间 | 正在跑外参标定时，手动控制相关接口会被拒绝 |
| 追球测试 / 盘球标定（#103） | 必须先启用手控（直连模式也要）；托管模式还要本页 `control_token`。二者互斥；停用手控、手动操作、定位重置、失权或关闭面板会立即停车并结束任务 |
| 临时被策略接管 | 面板保留 `enabled=true` 与页面令牌，状态 `suspended=true`，页面显示「拿回控制权」，暂停发送手控指令，可随时显式接管 |

手动控制的底层仍是 `chassis.RobotMoveVector`，不是绕过运行时的「直连」。浏览器只决定输入意图，限幅、失联保护和输出清零都在后端完成。

盘球标定在托管模式下会全程续发盘球功率（原来只发一次，滚轮约 0.15 s 后就停转）；**用托管面板做过的旧标定需要用新版本重做**。

托管手控令牌在 2026-12-30 前有个死锁：启用请求遇到瞬时错误（如停车未确认、裁判锁定）时页面拿不到令牌却已进入“已启用”，后续所有动作被拒且无法自愈（`56cd84c`）。现在失败不会卡死，重试或刷新后可用；如果页面卡在“已启用但动不了”，先确认版本再点停用重开。

## 策略追踪

`#/trace` 页由 `src/trace_panel.py` 提供只读接口，**不导入 LunaPre、不连接设备**：

| 接口 | 作用 |
| --- | --- |
| `/api/traces` | 列出运行档案 |
| `/api/traces/<run>/data` | 档案元数据与轨迹 |
| `/api/traces/<run>/localtrace`、`/file_info` | VizTracer 时间线与源码索引 |
| `/api/traces/<run>/core` | `scene.coredumpy` 下载 |
| `/api/traces/<run>/dump` | 导出 `.xeltrace.zip` |
| `/api/traces/import` | 导入档案（1 B–128 MiB），只读 JSON/源码，不执行档案里的 Python |
| `/trace-viewer/*` | 由已安装的 VizTracer 包提供同源 Perfetto 资源，不依赖公网 CDN |

注意 `/api/traces/<run>/checkpoint` 是唯一会向运行中的策略进程发信号的接口（请求保存现场）；`/api/traces/import` 只写本地档案文件，其余接口不触达设备或运行中的策略。用法与离线打开方式见[调试与排障](../debugging.md)的策略运行档案一节。

当前页面的核心是**按函数走线**：左边是场地时序轨迹（自身/球/其他底盘，按时间蓝到橙，不同类型线型不同），右边是 VizTracer 1.1.1 原装 Perfetto v52 函数时间线。点击轨迹/拖时间轴会定位右侧的函数区间；选择右侧函数/时间范围会跳回左侧对应时刻。原生 viewer 由安装的 VizTracer 包在同源 `/trace-viewer/` 提供，不依赖公网 CDN；`src/panel_static/js/components/trace-bridge.js` 绑定它的选择/窗口消息，升级依赖要复验双向适配。

- **默认只记事件**（`events.jsonl` + 退出/异常时 `scene.coredumpy`）。函数时间线需在 `config.json` 显式设 `Trace.Native=true`，并安装 `viztracer==1.1.1`；实际是否生效看 `metadata.json` 的 `trace_mode.effective`。`Trace.NativeArgs=true` 会采集参数且实测明显超期，只能暂停控制后诊断。
- 运行中“保存现场”只在策略下一个 step 边界冻结函数采集并写 trace/coredumpy，可能等待；不是零开销。运行中下载 `.xeltrace.zip` 是已写记录快照，保存现场前可能没有 `trace.json`。
- 左侧轨迹遇缺失位姿不连线，预测箭头不是命中概率；其他底盘编号是观测轨迹编号，不代表敌我身份。详见[策略追踪与函数时间线](../strategy-trace.md)。
- 追踪页/接口结果只用于回放和排查；导入不执行档案中的 Python，也不会重放物理输出或连接设备。

## 配置、记录与系统状态

`#/settings` 页完全由后端 schema 驱动，前端不硬编码配置字段；保存时只把与默认值不同的键写回 `config.json`（v9.0.0-rc.1 起还支持 `Settings.reload()` / `refresh_if_changed()` 热重载）。

| 接口 | 用途 | 是否写盘 |
| --- | --- | --- |
| `/api/config` + `/api/config/schema` | 读当前配置、生成表单、保存覆盖项 | 保存时写 `config.json` |
| `/api/guards` | 边界守卫 / 球门禁区守卫开关 | 保存时写配置 |
| `/api/dynamic-options` | 相机、标定文件等运行时选项列表 | 只读 |
| `/api/system-info` | 面板所在机器的本地 IP、主机名、是否模拟器 | 只读（不要把真实值贴进公开文档） |
| `/api/simulator-state` | Unity 模拟器场景状态 | 只读 |

旧的 `/api/recording/*`、`/api/sessions*` 比赛记录接口从不写数据，已删除；要复盘请用[策略档案](../strategy-trace.md)。

配置保存有风险：模板外的旧键会被运行时迁移机制剪掉，升级前应备份 `src/ReasonData/data/`；改完配置后优先重启对应进程，而不是假设所有模块都会立即重读。

## Kaiser 接入与自动释放

Kaiser 场务系统远程启动机器人上的面板时传入 `--idle-timeout-seconds 120`：

| 行为 | 说明 |
| --- | --- |
| 自动退出 | 最后一次浏览器请求完成后 120 s 内没有新访问，面板正常退出，停止手动控制并释放相机/运行时资源 |
| 续期 | 多个浏览器共同续期；仍有请求在处理时不回收；Kaiser 的进程检查与 `GET /api/panel/lifecycle` **不会**续期 |
| 重开 | 重新打开或刷新面板首页时，Kaiser 按配置重新启动面板与 SSH 转发 |
| 常驻 | 自己直接运行 `python src/control_panel.py` 默认不退出；只有显式带超时参数的实例会退出 |
| 其他进程 | Kaiser 不会杀其他 Python 程序；更新前已运行的面板保持原行为，下次启动才启用超时 |

120 秒是**资源回收宽限期**，不是运动指令看门狗的超时；手动运动的失联保护始终是 0.45 s 量级。可在 Kaiser 配置里按机器人覆盖 `robot_panels.robots.<name>.idle_timeout_seconds`，`0` 表示不自动退出。本机只读状态可用 `curl http://127.0.0.1:8080/api/panel/lifecycle` 查看。

Kaiser 接入步骤（在机器人上确认 `--help` 支持超时参数、用专用 SSH 公钥、比对主机密钥指纹、再写入机器人配置）以 `docs/KAISER_PANELS.md` 为准。不同机器人可以都用远端 `8080`，但 Kaiser 侧的本地转发端口必须互不相同（例如 `19081`、`19082`）。

## 多人共用与资源冲突

面板不是「每人一份」的服务，而是机器人上的一份共享进程。多人同时看没问题，同时操作要按下面的边界来：

| 资源 | 冲突表现 | 建议 |
| --- | --- | --- |
| 串口（IL 常见 `/dev/ttyUSB0`，Jetson 常见 `/dev/ttyTHS1`） | 策略与面板只能有一个持有；面板启动会停策略，策略启动会抢回串口 | 先约定谁在调试；面板退出后手动恢复策略服务 |
| 四个相机节点 | 两套视觉抢相机与 GPU，触发过热和 batch 不匹配 | 只允许一套共享视觉；排障先查重复进程 |
| 视觉共享端口（UDP `127.0.0.1:5005`） | 多个视觉生产者互相覆盖 | 由 `SharedVisionClient` 统一入口，不手工起第二个 |
| `8080` 端口 | 第二个面板进程 `Address already in use` | 一台机器人只跑一个面板；需要多实例改端口 |
| 手动控制 | 任何看到页面的人都能抢开关；同一时刻只有一套输入状态 | 车必须架空或确认周围安全；离开前关闭手动控制 |
| 页面只读 vs 下发 | 总览/视觉/追踪是只读；手动控制、配置保存、标定、追球测试会真的动硬件 | 现场围观用只读页；写操作前先确认机器人已架空或有人扶车 |

只读观察的典型用法：机器人跑策略时，另开一个 `--no-runtime --no-vision` 面板只导入档案看回放，不占串口和相机。需要看实时状态时，直接连机器人上的面板即可，不要在本机再起一套视觉。

## 本地预览与真机代理

| 工具 | 用法 | 作用 |
| --- | --- | --- |
| `Tools/dev_panel_sim.py` | `python3 Tools/dev_panel_sim.py --open` | 只用标准库起一个假面板（默认 `http://127.0.0.1:8770`），模拟运动、球、对手和四路画面，前端可离线开发 |
| `Tools/dev_panel_proxy.py` | `python3 Tools/dev_panel_proxy.py --ssh-host <机器人>` | 本地提供前端文件，把 `/api/*` 转发到机器人；默认只转发 GET，写操作需 `--allow-writes` |

代理默认拦截写操作并打印请求体，适合在不动硬件的前提下改前端。

## 排障速查

| 现象 | 先查 |
| --- | --- |
| 页面打不开 | 进程是否在跑、端口是否被占（`lsof -i :8080`）、`--host` 是否绑到预期网卡 |
| 有页面无画面 | `/api/state` 的视觉状态、`pgrep` 是否两套视觉、相机稳定路径是否失效；托管模式可在概览页重启 `xel-vision` |
| 手动控制没反应 | 开关是否打开、裁判是否放行、是否超过 0.45 s 心跳、浏览器是否失焦 |
| 手动控制开着但页面显示「拿回控制权」 | 策略或另一客户端显式接管，面板进入 `suspended`；点「拿回控制权」重新申请 |
| 手动控制“已启用”但所有动作被拒 | 旧版令牌死锁（`56cd84c`）或页面令牌丢失（被接管后由另一标签页接管会停用本页）；刷新/停用重开，确认后端 `owner` 与 `last_revoke_reason` |
| 状态栏显示「未持权」而不是“需重启” | 策略已登记但当前无人持权；看 `owner`、`suspended_owners`、`strategy_retry_pending`、`last_revoke_reason`，裁判锁定或抑制时先等条件恢复 |
| 鸟瞰/环视画面球位置整体滞后 | 采样时刻与位姿没对齐；确认版本含 `8da1465`/`7f7a0be` 且 `Calibration/BallPoseDelayMs.txt`（若存在）是实测值 |
| 灯色与现场状态不一致 | 看 `state.status_led_enabled`/`led_ack`、是否按过 PAGE 键；串口静默或雷达停转但惯导仍更新时灯不会变 |
| 追球测试/盘球标定按钮不可用 | 未启用手控；托管模式还要求本页令牌，先打开手控再启动 |
| 服务控制显示「仅托管运行模式可用」 | 当前面板不是 `xel-panel` 托管实例，直连面板不会操作 systemd |
| 页面自动退出 | 是否为 Kaiser 启动的实例、`/api/panel/lifecycle` 的 `idle_timeout_seconds` |
| 策略没起来 | 面板启动时把串口占用的策略停掉了；手动 `systemctl --user start lsh-macau` |
| 档案页 503 | 机器人上没装 `viztracer`；按 `requirements.txt` 安装；仅事件模式不需要函数时间线也能回放 |

## 延伸阅读

- [调试与排障](../debugging.md)：先用面板看哪些量，再去翻策略档案。
- [策略追踪与函数时间线](../strategy-trace.md)：函数时间线、轨迹双向定位、dump 与开销。
- [速度曲线与速度参数](../speed-profile.md)：面板的预览/应用、token 与四条速度线。
- [测试与验收](../testing.md)：控制面板前端 `node --test` 与后端 `test_control_panel_*` 的跑法。
- [快速开始](../quickstart.md)：首次部署与启动顺序。
- [运维与发布](../operations.md)：systemd、Kaiser 与长时间运行。
- 团队日志：[2026-09 技术大更新总览](../../team/log/2026-09-07_主要技术大更新总览.md)（面板资源生命周期与曝光流程的背景）。
