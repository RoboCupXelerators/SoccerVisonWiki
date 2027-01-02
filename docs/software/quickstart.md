# 快速开始

> 这一页只做一件事：让你在最短时间内**跑通一次**——要么在 Unity 模拟器里，要么在架空/清场后的真机上。
> 环境用仓库自带的一键脚本准备，配置只改必要字段，示例按“先只读、再动底盘”的顺序推进。遇到不动的机器人，先看文末的[常见启动错误](#常见启动错误)。

## 先选路线

| 路线 | 你需要 | 配置 | 风险 |
| --- | --- | --- | --- |
| 模拟器（推荐第一次） | 电脑 + Unity 项目 `SoccerSimulatorForXels` + 本仓库 | `RoboInfo.Bit = "SIM"`，`Sim.UnityIP`、`Sim.RobotId` | 低：不会驱动真实电机 |
| 真机 `IL` | 机器人（Pi 5 8G + Hailo-8，或 Jetson TensorRT/Tuna）、串口权限、相机 | `RoboInfo.Bit = "IL"`，`Ports.IceLoongPort`、`Vision.CamPorts` | 高：轮速、盘球、踢球都会动 |

!!! note "直接模式与托管模式"
    SIM、开发机以及未安装托管服务的真机继续用本页的 `python src/<策略>.py` 直接入口。**已部署 `xel-uart` / `xel-vision` / `xel-panel` 的机器人不要再用直接入口抢串口**，而要用 `xel-run <策略.py>` 切换策略。托管服务的安装、控制权和验收边界见[托管运行时](managed-runtime.md)。

!!! warning "真机先架空、先清场"
    真机路线第一步不是跑策略，而是确认机器人**架空或锁死**、场地无人、裁判许可可控。不要在桌边直接跑 `Lsh-Macau.py`；先用只读示例确认位姿/球/相机都正常，再逐步放开运动。

## 环境准备

### 一键部署脚本

仓库根目录执行（需要 `sudo`，脚本会调用 `apt`/`dpkg`）：

```bash
cd Software
bash scripts/setup_env_auto.sh
source venv/bin/activate
```

脚本先检测平台，再走对应路径：

| 检测结果 | 判定条件 | 使用依赖 | 额外动作 |
| --- | --- | --- | --- |
| Raspberry Pi 5 | `/proc/device-tree/model` 含 `Raspberry Pi 5` | `scripts/requirements_hailo.txt` | 装 Hailo 驱动/runtime `.deb`、CH340 驱动；默认把 apt 源换成清华镜像 |
| Jetson | 存在 `/etc/nv_tegra_release` 或 model 含 `jetson` | `scripts/requirements_jetson.txt` | 装 CH340 驱动；`--jetson-with-cuda` 时才装 JetPack/CUDA/torch |
| 其他 | 两者都不匹配 | 不支持 | 脚本报错退出，需手动处理 |

| 常用参数 | 作用 |
| --- | --- |
| `--pi-no-mirror` | Pi 5 路径不修改 `/etc/apt/sources.list`（现场网络正常时更安全） |
| `--no-system-site` | 创建 venv 时不加 `--system-site-packages`（默认会加） |
| `--jetson-with-cuda` | Jetson 上安装 JetPack/CUDA + torch wheels（耗时长） |
| `--pi-skip-hailo-debs` | Pi 5 上跳过 Hailo `.deb` 安装（Python 依赖仍装） |

脚本会备份已有 `venv/` 为 `venv.bak.<时间戳>`，并配置用户级 pip 镜像（`~/.config/pip/pip.conf`）。

!!! warning "部署脚本有侵入性操作"
    Pi 5 路径默认会重写 apt 源并安装内核头文件、Hailo 驱动；这些步骤需要重启/重新登录才完全生效。第一次在比赛机器上跑之前，确认你接受这些系统级改动；只想装 Python 依赖时用 `--pi-skip-hailo-debs`，不想改 apt 源时加 `--pi-no-mirror`。

### 手动最小环境

不用脚本时，推荐 Python 3.12 + `requirements.txt`（本机验证 3.12.9，现场 Pi 5 venv 为 3.12.3）。注意部分 Jetson venv 仍是 3.10.12（见 `Software/deploy/systemd/README.md`），遇到语法/依赖差异以目标机 venv 为准。CI 从 2026-12-29 起在 **Python 3.11 与 3.12** 上跑离线测试（`598f63b`）：

```bash
python3 -m venv venv
source venv/bin/activate
python -m pip install -U pip wheel setuptools
python -m pip install -r requirements.txt
```

Jetson/Hailo 机器不要用 `requirements.txt` 代替平台依赖，必须用 `scripts/requirements_jetson.txt` 或 `scripts/requirements_hailo.txt`（Hailo 的 `.whl`/`.deb` 离线包就在 `scripts/` 下）。

## 首次启动

### 1. 确认配置

配置在 `src/ReasonData/data/config.json`（被 `.gitignore` 忽略，只存在于机器上）。`config.json` **只保存与默认值不同的覆盖项**，完整默认值在 `src/ReasonData/config.py` 的 `DEFAULT_CONFIG`。

最小 SIM 配置示例：

```json
{
  "RoboInfo": {
    "number": 1,
    "Bit": "SIM"
  },
  "Sim": {
    "UnityIP": "127.0.0.1",
    "RobotId": 1
  }
}
```

常用字段：

| 字段 | 作用 | 首次怎么填 |
| --- | --- | --- |
| `RoboInfo.Bit` | 后端：`SIM` / `IL` | 模拟器填 `SIM`，真机填 `IL` |
| `RoboInfo.Rec` | 视觉后端：`AI`（Hailo）/`TI`（TensorRT）/`XV`（Unity）/`SY`/`BB` | Pi5+Hailo 用 `AI`；Jetson 用 `TI`；Unity 用 `XV` |
| `Sim.UnityIP` / `Sim.RobotId` | Unity 地址与机器人编号 | 本机 Unity 填 `127.0.0.1`，编号 1～4 |
| `Ports.IceLoongPort` | IL 串口 | 默认 `/dev/iceloong`（udev 别名），Jetson 常见 `/dev/ttyTHS1` |
| `Vision.CamPorts` | 逻辑相机顺序（后、左、前、右） | 默认 `[0, 2, 4, 6]`，按实际 USB 口调整 |
| `Vision.PoseSource` | 位姿来源：`bits` / `vision` / `vision-only` | 平时保持 `bits`；纯视觉实验再切 |
| `Motion.RestrictedArea.*GuardEnabled` | 场地边界/球门禁区护栏 | 默认开启；只在标定排障时临时关 |
| `Trace.Enabled` | 自动记录结构化事件运行档案 | 默认 `true` |
| `Trace.Native` | VizTracer 原生函数时间线 | 默认 `false`；要“按函数走线”先显式设 `true`，并安装 `viztracer` |
| `Trace.NativeArgs` | 函数参数采集 | 默认 `false`，只有 `Native=true` 才生效，开销很大，仅暂停控制后诊断 |

### 2. 串口与相机权限（真机）

| 设备 | 处理 |
| --- | --- |
| Jetson `ttyTHS1` | `sudo bash scripts/ensure_ttyTHS1_permissions.sh /dev/ttyTHS1`（写 udev 规则 + ACL，重新登录/`newgrp` 后生效） |
| Pi 5 / CH340 | `bash scripts/install_ch340_driver.sh`（依赖 `scripts/ch341.ko`）；CH344 用 `install_ch344_driver.sh` |
| 串口别名 | `sudo bash scripts/udev-gen.sh` 可生成稳定 `/dev/xxx` 别名（交互式询问设备节点）；该脚本还会写入免密 sudo 配置，按需使用 |
| 四路 USB 相机 | 先 `ls -l /dev/v4l/by-path/` 核对；设备号漂移时可配置 `Vision.CameraDevices` 指定稳定路径（见 `docs/CAMERA_STABLE_PATHS.md`） |

同一条规则：**策略、控制面板、视觉子进程会抢同一套串口和相机**，同一时间只允许一套在跑。

### 3. 启动主策略

直接模式（SIM、开发机或尚未接入托管服务的真机）：

```bash
# 模拟器
python src/Lsh-Macau.py

# 或进入 src 目录后执行（两种写法等价）
cd src && python Lsh-Macau.py
```

`Lsh-Macau.py` 是当前比赛主策略，启动后会 `UnitedPosition.StartVision()` 并进入 20 ms 控制循环；退出（含 `Ctrl+C`）时会执行 `chassis.stop()` 与 `peripheral.Dribble(False)`。

已安装托管服务时，在机器人上用 `xel-run` 启动/切换策略，可以让串口、视觉和面板保持常驻：

```bash
xel-run Lsh-Macau.py            # 新进程登记后首拍显式申请接管；被替换的旧策略进入待恢复栈，不会收到 SIGTERM
xel-run MLPStrategy.py          # 需要合同 5.3.0 权重（XEL_MLP_MODEL 或默认路径）；缺权重不会启动
```

`MLPStrategy.py` 的 `STRATEGY_PREFLIGHT = "mlp-policy"` 会在 import/登记前只读检查权重；失败时旧策略仍保留授权。托管单元样例默认 `xel-uart --enable-motion`、`xel-panel` 监听 `0.0.0.0:8080`；控制权/恢复栈与面板「拿回控制权」见[托管运行时](managed-runtime.md)。不要同时混用 `xel-run`、旧 systemd 策略服务和直接启动脚本。

### 4. 启动控制面板

直接模式（托管模式已有 `xel-panel`，不要再起第二个面板）：

```bash
python src/control_panel.py
# 浏览器打开 http://<机器主机名或 127.0.0.1>:8080
```

面板默认监听 `0.0.0.0:8080`，支持 `--host`、`--port`、`--no-vision`、`--no-runtime`。要做**离线复盘**（不初始化运行时、不占相机）：

```bash
python src/control_panel.py --host 127.0.0.1 --port 8080 --no-runtime --no-vision
# 浏览器进入「策略追踪」页，读取 log/runs/<RUN_ID>/
```

### 5. 按函数走线看一次策略

1. 在 `src/ReasonData/data/config.json` 临时加 `"Trace": {"Enabled": true, "Native": true, "NativeArgs": false}`（默认 `Native=false`，只记 `events.jsonl`）。
2. 启动策略后打开控制面板 → **策略追踪**，选一条运行；运行中可点「保存现场」，让策略在下一个 step 边界写出 trace/coredumpy。
3. 点击左侧轨迹或拖动时间轴，右侧原生 VizTracer/Perfetto 会定位到对应函数区间；选择右侧函数/区间，左侧轨迹跳回对应时刻。用 `metadata.json` 的 `trace_mode.effective` 确认函数时间线真的生效。
4. 下载 `.xeltrace.zip` 可在另一台电脑用 `python src/control_panel.py --host 127.0.0.1 --port 8080 --no-runtime --no-vision` 离线导入。完整参数、CLI、`cause_id` 和实测开销见[策略追踪与函数时间线](strategy-trace.md)。

### 6. 安全停止

- 直接手动跑：`Ctrl+C`，策略的 `finally` 会停底盘、关盘球、释放视觉；
- 托管模式：`xel-run` 前台脚本按 `Ctrl+C` 停当前策略，`xel-uart`/`xel-vision`/`xel-panel` 保持运行；要停服务用 `systemctl --user disable --now ...`，见[托管运行时](managed-runtime.md)；
- systemd 跑：`sudo systemctl stop main.service`（显式 stop 不会被 `Restart=always` 拉起）；
- 面板的手动控制有 0.45 s 命令看门狗，停止操作后会自动归零，但**不要依赖它代替 `stop`**。

## 写第一个策略

### 坐标与单位

| 量 | 约定 |
| --- | --- |
| 场地坐标系 | 原点在场地中心，`[x_cm, y_cm, yaw_deg]`，`yaw=0` 指向 `+x`；进攻方向由比赛半场决定（`WorldState.attack_direction`） |
| 机体坐标系 | `[x_cm, y_cm]`，`x` 向前、`y` 向左，原点为机器人中心 |
| 底盘速度 | `RobotMoveVector(x, y, z)`：`x`/`y` 单位 m/s，`z` 单位 °/s；`FieldMoveVector` 为场地系 |
| 哨兵 | `BALL_NOT_FOUND=[0xFFF,0xFFF]`、`BALL_HELD=[0xDDD,0xDDD]`、`POSE_NOT_FOUND=[0xFFF,0xFFF,0xFFF]`，常量从 `LunaPre.strategy_tools` 导入 |

### 最小示例

```python
import time
from LunaPre import UnitedPosition, chassis, lockball, navigation, peripheral

try:
    while True:
        if navigation.RestrictedArea():
            ball = UnitedPosition.RobotBallPos()
            state = UnitedPosition.BallState(ball)   # "lost" / "held" / "free"
            if state == "lost":
                navigation.Pos2Pos([0, 0, 0])
            elif state == "held":
                peripheral.Dribble(0.7)
                peripheral.ShootBall(min_interval_s=0.2)
            else:
                lockball.LockBallSlip()
        time.sleep(0.03)
finally:
    chassis.stop()
    peripheral.Dribble(False)
    UnitedPosition.Stop()
```

`UnitedPosition.BallState()` 是 `BallStatus()` 的别名，返回 `"lost"` / `"held"` / `"free"`，不要在新代码里直接比较原始哨兵。`import LunaPre` 会**立刻初始化 SIM/IL 运行时**；只想跑纯技能测试时不要 import 它（见 `examples/07_offline_skills.py`）。

### 用示例学 API

`examples/` 是新人教程，不属于生产分层门禁。从 `Software` 根目录执行：

| 示例 | 内容 | 命令 |
| --- | --- | --- |
| `01_world_state.py` | 只读 `WorldState`、位姿/球/裁判/队友查询 | `python examples/01_world_state.py` |
| `02_motion_primitives.py` | 机体系/场地系速度原语、转向、停车 | `python examples/02_motion_primitives.py --seconds 1` |
| `03_peripherals.py` | 盘球功率、踢球、许可与看门狗 | `python examples/03_peripherals.py` |
| `04_navigation.py` | `Navigate2` / `Pos2Pos` / `Move2Path` / `RestrictedArea` | `python examples/04_navigation.py --seconds 10` |
| `05_skills.py` | `build_skill_assembly()`、锁球、绕球转、射门窗口 | `python examples/05_skills.py --seconds 15 --turn` |
| `06_minimal_strategy.py` | 一拍一份快照的 `step(state)` 策略骨架 | `python examples/06_minimal_strategy.py --seconds 20` |
| `07_offline_skills.py` | 无硬件、无 `LunaPre` 运行时的技能测试 | `python examples/07_offline_skills.py` |

真机上跑会动的示例必须加 `--yes`（脚本会 3 秒倒计时，可 Ctrl+C 中止）；默认不踢球，`--kick` 才触发。

!!! tip "先只读，再运动"
    新人不确定时按 `01 → 07 → 04 → 05 → 06` 的顺序跑：`01` 只读最安全，`07` 完全离线，`04/05/06` 才需要位姿/球。模拟器没开 Unity 时 `01` 仍能跑（输出哨兵），`04` 会按设计在运动前退出 2，这不是故障。

## 跑测试与自检

```bash
# 全量
python -m pytest src/tests -q

# 架构门禁
python -m pytest src/tests/test_architecture_layers.py -q

# 世界模型 + 技能层契约
python -m pytest src/tests/test_world_state_and_dag.py src/tests/test_skills_layer.py -q

# 示例 smoke + 离线技能
python -m pytest src/tests/test_examples.py -q
python examples/07_offline_skills.py

# 前端
node --test web/control_panel/tests/*.mjs
```

| 自检工具 | 用途 | 命令 |
| --- | --- | --- |
| `diagnose.py` | 现场诊断：信息/位姿/执行器/工具 | `python src/diagnose.py --info`、`--pose`、`--act` |
| `tools.comm_bench` | 串口命令节拍与时延（运动抑制、轮速恒 0） | `PYTHONPATH=src venv/bin/python -m tools.comm_bench --seconds 15 --rate 75` |
| `vision_pose_check.py` | 视觉定位与下位机位姿对照（只读面板接口，不需要停进程） | `python3 Tools/field_acceptance/vision_pose_check.py --static-s 10` |
| `strategy_trace` CLI | 列出/查看/导出/导入运行档案（不在的 `tools.review` 已过时） | `cd src && python -m strategy_trace show <RUN_ID> --limit 50`；`python -m strategy_trace --help` |

!!! note "本机与实车结果会不同"
    旧页面记录的 `1066 passed` / `1082 passed` 来自更早的 Pi 5 分支提交，不能当成本地 main（`58e9900`）或本次文档更新的重跑结果。测试是否通过看当前命令的 failed 与 skipped 原因；缺 `scipy`/`viztracer`/`torch` 时可能跳过对应项。函数时间线专项见[策略追踪页](strategy-trace.md)，MLP 5.3 专项见[MLP 连续策略](modules/mlp.md)。

## 常见启动错误

| 现象 | 常见原因 | 处理 |
| --- | --- | --- |
| `ModuleNotFoundError: skills` / 找不到模块 | 不在仓库根运行、没激活 venv、`PYTHONPATH` 没设 | 从 `Software` 根执行；`source venv/bin/activate`；手动跑测试时加 `PYTHONPATH=src` |
| 机器人完全不动 | `Bit`/`ROBOCUPX_BITS` 选错后端；Unity 没播放；裁判未放行；`MotionGate`/`safety.json` 抑制；串口被面板占用 | 先看 `chassis.CanMove()`、`UnitedPosition.Referee()`、`MotionGate()`；确认 Unity 在 Play、串口空闲、`safety.json` 的 `MotionInhibit.Enabled=false` |
| 一直看不到球（`BallState()` 返回 `"lost"`） | 相机没开/被占用；四路外参缺失；曝光锁定后开灯；纯视觉下位姿无效 | `sudo fuser /dev/video0` 看占用；确认 `Vision.CamPorts`；开灯后重启视觉；真机先跑 `examples/01_world_state.py` 看观测 |
| 机器人方向反了（前后/左右/转向） | 电机序号与 `Ports.*` 不符；机体系符号理解错；航向来源配置不当；Unity 端航向/镜头设置不对 | 先核对 `Ports.LeftFront/RightFront/...` 与实车轮序；机体系是 `x` 前 `y` 左；检查 `Vision.PoseYawSource`；模拟器侧检查 Unity 的航向/相机设置（具体开关以模拟器仓库为准） |
| 程序退出后机器人还在动 | 没有 `finally` 清理；进程被 `kill -9`；systemd 仍在拉起 | 策略必须有 `try/finally`：`chassis.stop()` + `peripheral.Dribble(False)`；`systemctl stop main.service`；必要时启用 `safety.json` 运动抑制 |
| 面板和策略互相抢串口/相机 | 两套进程同时初始化运行时 | 同一时间只留一套；离线复盘用 `--no-runtime --no-vision` 启动面板 |
| `config.json` 变短 / 自定义键消失 | 精简落盘：只保留与默认值不同的键，模板外键会被清掉 | 这是预期行为；自定义键先加入 `DEFAULT_CONFIG`，升级前备份 `src/ReasonData/data/` |
| 场地系命令被拒 | `IsFieldIMUReady()`/`GetYaw()` 未就绪、位姿门限未通过 | 等 IMU/定位就绪；检查 `Sensor` 日志与 `PoseSource` |
| 串口一开就报 CRC/长度/`BoardError` 或握手失败 | 上位机已是 USART1 协议（`Electronic-Design 61ac378`）而主板固件是旧版，或波特率不对 | 确认 `460800 8N1`；把主板固件与上位机同步切换，旧 `7d1f986` 固件不兼容当前 `main` |
| 球门颜色为空 / 一直 `POSE_NOT_FOUND` | Tuna 同帧原图判色证据不足；或 `Sensor.heading_recovery_pending` | 换角度/补光看门；航向恢复要回原位同向或连续 0.8 s 一致，恢复前不会出脚 |

## 下一步

- 想理解为什么代码这样拆：[架构总览](architecture.md)、[目录地图](directory-map.md)
- 想写技能/策略：[技能层](modules/skills.md)、[策略与运行时](modules/strategy.md)；写策略前先读仓库内 `src/STRATEGY_CODE_STYLE.md`
- 想调模型/MLP：[MLP 连续策略 5.3](modules/mlp.md)
- 想复盘“函数怎么走/场上怎么走”：[策略追踪与函数时间线](strategy-trace.md)
- 想换托管服务/调速度：[托管运行时](managed-runtime.md)、[速度曲线与速度参数](speed-profile.md)
- 想排查现场问题：[调试与排障](debugging.md)、[控制面板](modules/panels.md)
- 想部署/发布：[运维与发布](operations.md)、[版本记录](changelog.md)

参考源：`Software/README.md`（默认中文，英文版 `README.en.md`）、`Software/GETTING_STARTED.md`、`Software/scripts/setup_env_auto.sh`、`Software/deploy/`、`Software/新人成员连接与运行指南.md`、`Software/docs/releases/v9.0.0-rc.1-usage.md`。
