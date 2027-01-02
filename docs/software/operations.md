# 运维与发布

> 这一页面向“让机器人在比赛现场稳定跑起来”的人：配置怎么落盘、systemd 怎么装、日志在哪看、版本怎么发、回滚怎么做、赛前赛中赛后各查什么。
> 配置与部署部分以当前分支代码和 `Software/deploy/` 为准；发布规范以 `Software/docs/releases/README.md` 为准。

## 配置系统

### 默认值、覆盖项与落盘规则

配置只有两个来源：**代码里的 schema** 与**机器上的覆盖项**。

| 路径 | 内容 | 是否进版本库 |
| --- | --- | --- |
| `src/ReasonData/config.py::Preference.DEFAULT_CONFIG` | 完整默认值与唯一真源（各段注释写明了现场取值理由） | 是 |
| `src/ReasonData/data/config.json` | 只存与默认值不同的覆盖项 | 否（被 `.gitignore` 的 `data/` 规则忽略） |
| `src/ReasonData/data/cfg.cache.json` | 迁移前的旧配置备份 | 否 |
| `src/ReasonData/data/safety.json` | 独立的运动抑制开关（默认关闭；开启后抑制轮速/盘球/踢球，默认 30 s 后以退出码 3 结束进程） | 否 |
| `src/ReasonData/data/dribble_calib.json` | 盘球电流标定（算法输入，不是纠偏旋钮） | 否 |
| `src/ReasonData/data/Calibration/` | 相机内参/外参 | 否 |
| `XEL_RUNTIME_DATA_DIR` | 覆盖运行数据目录，测试/多实例推荐 | 环境变量 |

`Software` 主线的 `configs/` 配置快照目录已删除：现场配置只保留各机器 `src/ReasonData/data/config.json`
（不入库），默认值由 `src/ReasonData/config.py` 定义；换机器/赛前备份直接备份 `data/` 目录，不要再找
`configs/<robot>.json`。

环境变量的使用边界（`AGENT.md`）：**只用于部署事实**（端口、主机、实例号、SIM/IL 选择），不用来纠偏运动或坐标数值；出现偏差先修算法，不要新增 `*_offset`/`*_scale` 类旋钮。

启动时 `Preference` 的做法（`src/ReasonData/config.py`）：

1. 读取磁盘 `config.json`；
2. 用 `DEFAULT_CONFIG` 在内存里补齐完整配置；
3. 只把与默认值不同的覆盖项**原子写回**磁盘；
4. 模板外的旧键会被清掉；
5. 需要迁移时先把原文件保留为 `cfg.cache.json`。

所以升级后 `config.json` 变短是**正常行为**，不是丢配置。反过来说：**自定义键必须先进入 `DEFAULT_CONFIG`**，否则下次启动就会被清掉。

2027-01-01 的两处迁移要留意：

- `Chassis.YawRateScale` 已删除（开环 1.3 倍率与旋转比例都不再用）；首次启动会把旧 `config.json` 备份成 `cfg.cache.json` 再剪掉该键，原值不会生效。**不要手工把它加回去**，那会被再次清掉。
- 视觉模型用 `Vision.ModelName` 选择（如 `ArisuModel_v2.2n`）；旧的 1.2s TensorRT 配置在 Jetson 上自动换用 v2.2n。升级后看启动日志里的 `engine`/`batch`/`layout` 确认实际加载的模型。

### 常用配置段

| 段 | 关键键 | 什么时候动 |
| --- | --- | --- |
| `RoboInfo` | `number`、`type`（OP/DP）、`Bit`（SIM/IL）、`Rec`（AI/TI/XV/SY/BB）、`StartRole`（attack/defend） | 换机器/换角色/换视觉后端 |
| `Ports` | `IceLoongPort`、四个轮子端口 | 换串口/换接线 |
| `Comm` | `CommandHz`、`LinkPollHz`、`SlowPollHz`、`LinkTimeoutS`、`FlushAfterWrite` | 调串口节拍（默认 60 Hz，现场实测再改） |
| `Vision` | `CamPorts`、`CameraDevices`、`PoseSource`、`PoseYawSource`、`FieldLocalizeHz`、`FieldLocalizeEnabled`、`PureVisionMode`、`VisualBoundaryGuardEnabled`（像素防出界） | 调视觉/定位/纯视觉比赛 |
| `Motion.RestrictedArea` | `BoundaryGuardEnabled`、`GoalBoxGuardEnabled`、`XLimit`/`YLimit`、`Clearance`、`ProtectionLevel` | 场地/规则变化 |
| `Trace` | `Enabled`、`Native`、`NativeArgs` | 默认只录事件；要按函数走线显式开 `Native=true`；`NativeArgs` 仅诊断且开销大 |
| `Debug` | `FullLog`、`Beta` | 排障临时打开，赛后恢复 |

!!! warning "不要同时让两个进程写 config.json"
    策略侧 `Settings.refresh_if_changed()` 只做**只读热重载**（按 mtime 节流，默认 0.25 s），不会写盘；控制面板改参数时会写盘。同一个 `config.json` 同时被面板和另一份脚本改写会出现“改了又变回去”的假象。要批量调参时先停策略，改完再启动。

### 热重载与验证

- 改 `Comm`、守卫开关等参数后，通常**不需要重启策略**：`Settings.reload()` / `refresh_if_changed()` 会原地刷新配置树（只读，不写回）。
- 改视觉/相机/后端/串口这类初始化期参数，仍需重启进程甚至视觉子进程。
- 改完建议按顺序验证：

```bash
# 1) 配置读写与默认值合并的单元测试
python -m pytest src/tests/test_reason_data_config.py -q

# 2) 启动一次，确认日志里没有配置校验错误
python src/diagnose.py --info

# 3) 确认磁盘上只剩覆盖项、旧配置已备份
cat src/ReasonData/data/config.json
ls -l src/ReasonData/data/cfg.cache.json
```

## 部署与开机自启

!!! warning "先分清托管模式和直接模式"
    当前 main 是 Philia（Pi 5 + Hailo-8）与 Skemma（Jetson Orin Nano）的统一主线：常驻托管模式用 `xel-uart` / `xel-vision` / `xel-panel` 三项用户服务保持串口、四相机和面板可用，策略用 `xel-run <策略.py>` 启动/切换；它不再是“策略与面板只能二选一”。下面两套 `main.service` 方式属于**直接模式**（SIM、开发机或未启用托管服务的机器）。混跑会抢设备。托管安装、权限/占领规则、回滚和尚未完成的台架验收见[托管运行时](managed-runtime.md)。

### 仓库提供的两套安装方式

| 方式 | 入口 | 适合 |
| --- | --- | --- |
| 每机器人 systemd 单元 | `deploy/systemd/install.sh` | 场地四台机器，按 hostname 选单元，预检最完整 |
| 通用服务安装器 | `scripts/install_system_service.sh <策略入口>` | 临时/单机，生成 `ENDFIELD.service` |

两者都会写 `/etc/systemd/system/` 并 `enable`，但**不要混用**；场地机器以 `deploy/systemd/` 为准。

`scripts/install_system_service.sh` 的用法是 `bash scripts/install_system_service.sh src/Lsh-Macau.py`：它要求仓库根已有 `venv/bin/python`，把当前用户/目录写死进 `/etc/systemd/system/ENDFIELD.service`，`enable` 后立即 `restart`；换目录、换用户或换入口都要重装。

### `deploy/systemd/` 安装流程

```bash
cd ~/Software
sudo bash deploy/systemd/install.sh                    # 按 hostname 自动选
sudo bash deploy/systemd/install.sh --robot eleos --now
```

`install.sh` 会依次：

1. 按 hostname（或 `--robot`）选 `deploy/systemd/<robot>/main.service`；
2. 预检 `User`、`WorkingDirectory`、venv 解释器、`src/main.py` 是否存在，并对 `main.py` 做**只编译不执行**的语法检查；
3. 覆盖旧单元前备份到 `/etc/systemd/system/main.service.bak.<时间戳>`；
4. 写入单元、`daemon-reload`、`enable`；
5. 默认**只 enable 不启动**；`--now` 才立即启动。

| 参数 | 作用 |
| --- | --- |
| `--robot <name>` | 显式指定机器人单元（默认取 hostname 第一段） |
| `--now` | 安装后立即启动 |
| `--no-enable` | 只写单元，不设开机自启 |
| `--dry-run` | 只预检并打印将执行的命令 |
| `--force` | 预检失败仍安装（不推荐） |

四台机器的单元各自对好了用户/家目录/venv 路径（skemma、eleos 是 `nvidia`，philia 是 `philia`，neikos 是 `neikos`）。单元里的重启策略：

```ini
Restart=always        # 异常、exit 0、被 kill/SIGTERM 都会拉起
RestartSec=5          # 等 5 秒
StartLimitIntervalSec=0   # 不做启动限流
TimeoutStopSec=30     # 留给 safe_shutdown() 停底盘/关盘球/释放视觉
```

`Restart=always` 是特意选的：`on-failure` 不会在 Ctrl+C/SIGTERM 这类“干净退出”后重启。`systemctl stop` 是显式作业，不会被 `always` 重新拉起。

!!! warning "enable 之后开机就会动"
    `main.service` 启用后，机器人**开机即自动运行 `main.py`**。安装前确认机器人已架空/锁死、场地无人；只想装不跑就保持默认参数（只 enable 不 start），或加 `--no-enable`。

### 已知缺口（以 `deploy/systemd/README.md` 为准）

| 机器 | 缺口 |
| --- | --- |
| philia | `main.py` 默认 `--strategy offence`，但当前分支已删除 `offence.py`/`defence.py`/`teleop.py`，服务会 `ModuleNotFoundError` 并每 5 秒重启；需把入口改成实际在用的策略文件 |
| neikos | `~/Software/src/` 下没有 `main.py`，安装器会以退出码 3 拒绝安装；需补回 `main.py` 或改 `ExecStart` |
| skemma / eleos | 单元做过路径/语法预检与真机运行验证（2026-11-22）；换机器后仍要按“验证”步骤看 journal |

`src/main.py` **不在仓库里**（`.gitignore` 忽略），由每台机器本地提供；安装器只校验目标机器上的文件存在，不会从仓库生成。

### 与服务互斥的进程

- **直接模式**下 `main.service` 与控制面板不能同时跑：它们各自开串口/相机/底盘。启用前先关面板，反之亦然；托管模式由 `xel-uart`/`xel-vision` 统一持有，不要和这些直接入口混用。
- neikos 上还遗留一个 `robocup-control-panel.service`（当前 disabled），不要和 `main.service` 同时启用。
- 视觉只能有一套：`vision_utils.Vision.UnitedVision` 与 `LunaPre` 的 `VisionLink` 子进程不能同时存在（两套会抢相机和 GPU，导致过热/零检测）。

## 日志与运行档案

| 日志 | 位置 | 用途 |
| --- | --- | --- |
| systemd 标准输出 | `journalctl -u main.service -f` | 服务启动失败、崩溃、重启原因 |
| 应用日志 | `log/YYYYMM.log`（`ReasonData` 的 loguru 文件 sink） | 策略运行细节；5 MB 轮转、保留 1 天 |
| 运行档案 | `log/runs/<UTC时间_PID_随机编号>/` | `metadata.json`、`events.jsonl`、`file_info.json`、`source/`，以及仅在写入/保存时有内容的 `trace.json`、`scene.coredumpy` |
| 串口滚动遥测 | `log/uart/uart-<UTC开始>-<pid>-<段号>.jsonl(.gz)`（或 `XEL_RUNTIME_LOG_DIR/uart`） | `xel-uart` 的 battery/dribble 原始采样、约 1 Hz 快照、授权/健康/连接事件与原始警告；30 min/32 MiB 滚动，保留 24 h、总量 ≤384 MiB、最低剩余 768 MiB |
| 托管服务日志 | `journalctl --user -u xel-uart -u xel-vision -u xel-panel -n 80 --no-pager` | 服务启动、Hailo 掉线/重启、串口占用与看门狗退出 |
| 面板回放 | 控制面板「策略追踪」页 | 左侧轨迹与右侧 VizTracer 函数时间线双向定位；默认只记事件，Native 需显式开启 |
| 离线 CLI | `cd src && python -m strategy_trace show <RUN_ID> --limit 50` | 不连机器人；也可 `export` / `import` `.xeltrace.zip`；旧 `tools.review` 已移除 |

相关开关与环境变量：

```bash
# 关闭标准策略的自动事件档案（默认开启）
# config.json: {"Trace": {"Enabled": false}}
XEL_TRACE=0 python src/Lsh-Macau.py

# 指定档案目录（复盘时把别人的运行目录拷过来）
XEL_TRACE_DIR=/path/to/runs

# 覆盖日志目录与日志级别
XEL_RUNTIME_LOG_DIR=/tmp/xel-log XEL_LOG_LEVEL=DEBUG python src/Lsh-Macau.py
```

要录制原生函数时间线，必须安装 `viztracer` 并把 `Trace.Native` 显式设为 `true`（`NativeArgs` 默认 `false`，采集参数会明显拖慢控制环，只用于暂停控制后的诊断）。`XEL_TRACE=1/on/true` 只强制事件、不打开 Native。检查档案 `metadata.json` 的 `trace_mode.effective` 和顶层 `native` 判断实际是否生效；完整步骤与开销见[策略追踪与函数时间线](strategy-trace.md)。

!!! tip "现场先看三样"
    出问题时按 `systemctl status → journalctl -n 100 → log/runs/<最新>/metadata.json + events.jsonl` 的顺序看，通常能在 3 分钟内判断是“没启动”“启动后崩”“启动正常但策略分支不对”中的哪一类。

## 发布流程

### 版本号与文件

发布遵循 Keep a Changelog + SemVer（`Software/docs/releases/README.md`）：

| 变更 | 版本位 | 例子 |
| --- | --- | --- |
| 不兼容的运行时/接口/配置变更 | MAJOR | 删除旧策略入口、改射门契约 |
| 向后兼容的新功能 | MINOR | 新增视觉定位、数据集录制 |
| 向后兼容的修复/性能/文档 | PATCH | 修测距、修面板初始化 |

预发布用 `-rc.N`（如 `v9.0.0-rc.1`），**不在比赛中使用**。版本号只升不降；回滚用 git 回退，不重发同号。

```text
docs/releases/
├── README.md                 # 发布规范与版本索引
├── v<MAJOR>.<MINOR>.<PATCH>.md          # 发布说明
└── v<MAJOR>.<MINOR>.<PATCH>-usage.md    # 使用说明（现场/新人）
```

发布说明必须包含：版本/日期/分支/提交范围/代码规模、版本概述、Added/Changed/Performance/Fixed/Removed、兼容性与升级步骤、已知问题与限制、验证结果、变更注释、贡献者。使用说明必须包含环境/启动、配置、标定、视觉定位、数据集、面板字段、工具命令、测试验收、故障排查、升级回滚。

### 发布检查清单

```text
[ ] git status --short 干净（或只含本次发布文档）
[ ] HEAD 与发布提交一致：git rev-parse --short HEAD
[ ] 专项测试通过并记录数量
[ ] 全量 pytest 结果与已知失败清单已更新
[ ] 前端 node --test 通过并记录数量
[ ] CHANGELOG.md 的 [Unreleased] 已移到新版本
[ ] docs/releases/vX.Y.Z.md 与 -usage.md 已写完
[ ] README.md 的版本变更入口可点
[ ] 本机 src/ReasonData/data/config.json 与默认值无冲突（configs/ 快照目录已删除）
[ ] 已知问题、未做的验证已如实写明
[ ] git tag -a vX.Y.Z -m "Xelerators Software vX.Y.Z (YYYY-MM-DD)"
[ ] git push origin main && git push origin vX.Y.Z
[ ] GitHub Releases 引用发布说明正文
```

### rc 验证与正式版

1. 从要发布的提交切出 `-rc.N`，按上表写发布说明与使用说明；
2. 在至少一台现场机器上按“环境、示例、架构门禁、全量 pytest、Unity 闭环、真机运动、四相机长稳、通讯 60/75 Hz 对比”的顺序验证；
3. 把结果（通过数、失败项、未做的验证）写进发布说明的“验证结果”；
4. 验证通过后再合并/打正式 tag；rc 期间的已知问题必须保留到正式说明里。

!!! note "发布说明里的数字会过期"
    历史发布说明（例如 `v9.0.0-rc.1`）里的测试数量、文件数和命令是当时记录，可能引用已删除的测试文件。复盘时以当前 `Software/README.md` 与当次实际输出为准。

### 回滚

```bash
# 1) 停服务/策略，确认机器人安全
sudo systemctl stop main.service

# 2) 备份现场数据
cp -a src/ReasonData/data ~/Software-backups/data-$(date +%Y%m%d-%H%M%S)

# 3) 回退代码
git switch --detach v8.1.0        # 或上一个验证过的 tag/提交
source venv/bin/activate
python -m pip install -r requirements.txt

# 4) 恢复升级前的 src/ReasonData/data/
```

回滚三条硬规则：

- **IL 上位机与下位机固件必须配套**：协议命令映射变了一边就回滚，另一边也得回；不要只回退 `config.json` 而保留新策略代码。
- 回滚后先跑只读示例（`examples/01_world_state.py`）和 `diagnose.py --info`，确认位姿/串口/视觉正常再上场比赛。
- 若只是单个参数改坏，优先改回配置并重启，而不是整仓回滚。

## 现场 checklist

### 赛前（上电到上场）

| 检查项 | 命令 / 看哪里 | 通过标准 |
| --- | --- | --- |
| 供电 | 面板概览或 `diagnose.py --info` 的电池电压 | 电压有效（低于约 1.0 V 是固件的“电池无效”哨兵）；电量足够整场 |
| 相机 | 面板「视觉」页四路画面；`ls /dev/video*`、`ls -l /dev/v4l/by-path/` | 四路都在、方向正确、无黑屏/花屏 |
| 标定 | `src/ReasonData/data/Calibration/` 文件齐全、面板标定页可读 | 四路外参存在且是这台机器的 |
| 串口 | `sudo fuser /dev/ttyTHS1 /dev/ttyUSB0 2>/dev/null`；面板底层连接状态 | 只有一个占用者（策略或 `xel-uart`）；`LINK_GET` 正常；日志无 CRC/`BoardError`（USART1 帧与主板固件版本配套） |
| 视觉模型 | 启动日志 `engine`/`batch`/`layout`；`Vision.ModelName` | 与预期版本一致（Jetson 默认 `ArisuModel_v2.2n`） |
| 主板状态灯 | 车身上点阵灯色；`/api/state` 的 `status_led_enabled`/`led_ack` | 绿灯 `O` 呼吸=正常；红 `C` 查相机/识别帧，蓝 `L` 查定位；按过 PAGE 键会关闭自动灯效 |
| 磁盘 | `df -h`；`Records/`、`log/` 占用 | 剩余空间充足（数据集录制默认要求 ≥5 GB） |
| 服务 | `systemctl is-enabled main.service`、`systemctl is-active main.service` | 若走 systemd：enabled 且 active；若手动：无旧进程残留（`pgrep -f Lsh-Macau`） |
| 进程互斥 | `ss -lun \| grep 5005`、`pgrep -f control_panel` | 没有第二套视觉/面板在抢资源 |
| 日志 | `journalctl -u main.service -n 50`；`ls -lt log/` | 无配置校验错误、无循环重启 |
| 安全配置 | `src/ReasonData/data/safety.json` | `MotionInhibit.Enabled=false`（或明确知道为什么开着） |
| 托管服务（如已安装） | `systemctl --user is-active xel-uart xel-vision xel-panel`；面板概览页的服务状态 | 三项 active；`xel-panel` 监听 `0.0.0.0:8080`（局域网可开），`/api/state` 的 `owner` 与 `allow_motion` 符合预期；`xel-uart` 默认带 `--enable-motion` |

### 赛中（每局前/局间）

| 检查项 | 看什么 | 处理 |
| --- | --- | --- |
| 服务健康 | `systemctl status main.service`、`NRestarts` | 重启计数在涨 = 有崩溃，先看 journal 再继续 |
| 日志异常 | `journalctl -u main.service --since "10 min ago" \| grep -iE "error\|traceback"` | 记录时间点，赛后保留档案 |
| 定位/视觉 | 面板概览的位姿/球/`vision_pose_seen` 比例 | 纯视觉模式下位姿有效率明显下降就暂停排查 |
| 温度 | `cat /sys/class/thermal/thermal_zone0/temp`（除以 1000） | 关注趋势；参考基线 67.5 °C，接近热节流就要减载 |
| 磁盘 | `df -h`；`log/runs` 增长 | 空间不足前归档/清理旧 `log/runs`、`Records` |
| 运动许可 | 面板/裁判盒、`chassis.CanMove()` | 未放行时不要靠“没看到拒绝日志”推断正常 |

### 赛后

| 检查项 | 动作 |
| --- | --- |
| 安全停机 | `sudo systemctl stop main.service`（或 Ctrl+C），确认轮子/盘球停住 |
| 留证 | 拷走 `log/runs/<本场>` 与 `journalctl -u main.service --since ...` 到本地 |
| 配置快照 | 若本场调过参数，备份 `src/ReasonData/data/config.json` 并在团队记录里写明改动（`configs/` 快照目录已删除） |
| 串口遥测 | 如需复盘串口/授权事件，拷走 `log/uart/`（保留 24 h）；概览页可重启/停止 `xel-vision`、`xel-uart` |
| 标定 | 换过相机/镜头/安装位置就重新标定；标定文件不进 git |
| 版本记录 | 记录本场提交号（`git rev-parse --short HEAD`）与固件版本；有问题写进 `CHANGELOG.md` 的 Unreleased |
| 收尾 | 关闭服务自启（如需运输/借出）、断电、相机盖盖好 |

## 应急处理

| 情况 | 最快动作 |
| --- | --- |
| 机器人失控/持续乱动 | 物理断电；`systemctl stop main.service`；必要时 `safety.json` 开 `MotionInhibit.Enabled=true` |
| 服务反复重启 | `sudo systemctl stop main.service`，看 `journalctl -n 100`；确认 `main.py` 与入口文件仍在 |
| 面板/策略抢资源 | 先停策略再开面板；复盘用 `--no-runtime --no-vision` |
| 配置改坏 | 用 `cfg.cache.json` 或升级前备份恢复；重启策略 |
| 固件/上位机不匹配 | 不要混跑：当前需要 `Electronic-Design 61ac378` 的 USART1 协议与 `main` 配套；按发布说明把两边切到同一版本 |

继续阅读：[快速开始](quickstart.md) · [调试与排障](debugging.md) · [控制面板](modules/panels.md) · [版本记录](changelog.md) · [架构总览](architecture.md)
