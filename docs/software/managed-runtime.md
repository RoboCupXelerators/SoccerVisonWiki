# 托管运行时：串口、视觉和策略分进程

> 本页综合本地 `Software/docs/MANAGED_RUNTIME.md`、`src/utils/uart_control.py`、`src/tools/run_strategy.py` 和 `deploy/systemd/managed/`（实核提交 `2c50e45`，2026-12-21）。
> 它说明的是 **main 当前主线新增的托管模式**；SIM、直接 `python Lsh-Macau.py` 和不安装服务的开发机仍可走原来的直接模式。

## 为什么多了一套入口

过去策略进程自己打开串口、初始化视觉、再启动面板，所以换策略要停整套进程，面板和策略也容易抢设备。托管模式把三项能力拆成常驻用户服务，策略只负责「决定」，可以反复换：

```text
xel-uart  ──独占串口、按节拍收发、归一化状态──┐
xel-vision ──独占相机，每个新样本最多供一次先验─┤
xel-panel  ──127.0.0.1:8080，默认只读────────┤
                                              ├─▶ xel-run 策略.py
                                              │      （登记 → 预检 → 撤销旧策略 → 首拍申请控制权）
```

**开机不自动运行策略。** 视情况在没有策略时也保持相机/面板可用，车轮和盘球由串口服务持续归零。

## 用 `xel-run` 启动和切换策略

装好三项服务和 `xel-run` 软链后（见下节）：

```bash
xel-run Lsh-Macau.py
# 或带参数、带全部路径
xel-run ./我的策略.py 参数1 参数2
```

- 不带目录的策略名先查当前目录，再查发布版 `src/`。
- CLI 先检查普通 Python 文件与语法；缺文件或语法错误在登记前就报错。
- 新进程登记后，服务撤销前一策略并尝试让它退出；**即使旧进程不响应，后续发出的动作也会被丢弃**（`strategy_superseded`）。退出不会恢复上一个策略。
- 按 `Ctrl+C` 退出当前策略即可，面板和四相机保持运行。
- 自写策略使用 `xel-run` 启动即可，使用 `LunaPre.chassis` 和 `peripheral` 时无需另写申请代码。直接模式和 SIM 入口保持原用法。

### MLP 的只读预检

`MLPStrategy.py` 在模块顶层声明 `STRATEGY_PREFLIGHT = "mlp-policy"`。`xel-run` 在 import `LunaPre` 和登记新策略之前，会只读检查权重包：存在性、压缩包可读、**5.3.0** 合同/schema、张量维度与类型、有限值和 checksum。失败时旧策略保持原授权与运行状态。

预检不是完整启动验证：没有被预检覆盖的运行时 import/初始化错误，仍可能发生在旧策略已被替换之后。策略模型没有随代码发布，缺权重时无法上场，也没有规则兜底。

## 三项常驻服务

| 单元 | 独占什么 | 关键事实 |
|---|---|---|
| `xel-uart` | 串口 | 取 `Settings.Ports.IceLoongPort`，也可显式 `--port`；打开串口并创建私有目录 `%t/xel`（0700）和 Unix socket `uart.sock`（0600）；内置 `IceLoongBits` 发/收/解码 |
| `xel-vision` | 四路相机 | 独占相机，从只读串口缓存供给位姿先验；HTTP 默认 `127.0.0.1:5007`（`XEL_VISION_SERVICE_PORT`） |
| `xel-panel` | 面板进程 | 只绑定 `127.0.0.1:8080`，经 Unix socket 用串口和共享视觉；默认只读，需页面显式接管 |

托管模式下：

- `XEL_UART_SOCKET` 指向 `$XDG_RUNTIME_DIR/xel/uart.sock`，`XEL_VISION_MANAGED=1` 开启共享视觉；显式非空 `XEL_UART_SOCKET` 仍优先，`XEL_VISION_MANAGED=0` 可关闭。
- 专用发布目录根可放空标记 `.xel-managed`：存在时，没有环境变量的面板和内置 Python 策略也默认走托管 socket 与共享视觉。**共享开发检出不要创建这个标记**，否则影响别的直接运行脚本。
- 直接模式下策略/面板/视觉互相争串口和相机的旧规则仍然适用；不要把未接入托管的老脚本和托管服务混跑。旧 `control_panel.py` 还可能自动停掉串口占用者；当前托管面板不会停常驻串口服务。

## 外设接口

已装配的 `peripheral.ShootBall` 接受旧档位或显式 `kick_time_ms`（互斥），通过 `uart_client` 发给 `xel-uart`，权限、闸门、时效与停车确认规则不变。`peripheral.showLED` 通过 `ShowAscii` 提交显示请求，不申请或续期运动控制权。模拟器和比赛分支的差异见[通信接口](modules/communication.md)。

## 控制权、授权与停车的语义

- `uart_control`（串口服务端）是唯一修改授权状态的地方；`Bits` 是串口状态唯一拥有者。授权时间、命令时间、截止时间都取服务端 `time.monotonic()`。
- 状态里的 `strategy` 只显示最新登记脚本名、pid 和连接，**不授予权限**。`owner` 是当前唯一控制者（角色、连接、截止时间）；`strategy_pending` 表示新登记策略的首次申请尚未消费。
- 手控由页面显式申请。策略在主线程第一次准备输出、各保护满足时申请一次；也可显式调用 `LunaPre.request_control()`。明确持有手控时新策略登记会失败，策略不能抢手控；手控可在零轮速和零盘球应答确认后接管策略。
- 后来的策略进程优先：比较 Linux 连接建立时取得的进程启动 tick，缺少 tick 或相同再按连接先后；新登记成功即推进策略序号、撤销旧授权并请求归零。服务只对已登记、可信同 UID pidfd 且启动 tick 未变的旧进程尝试发送一次 SIGTERM；发送失败仍撤权。
- 授权和每个执行轴的有效期都是 **150 ms**。主动提交新决策才续期（每次同值提交也算一次）；查询状态、相机轮询、串口重发不续期。过期、断连、裁判锁定、闸门失效、被手控接管、被新策略替换、服务重启都会撤权、清空旧目标/一次性动作并请求停车。
- 手控释放、授权到期、服务重启后旧策略不会自动接管。失权后需重新运行策略并再次申请。查 `owner`、`strategy_pending`、`last_revoke_reason`、`stop_ack`、`stop_pending` 判断状态。零轮速和零盘球应答不全时服务约每 100 ms 重试，确认前新申请返回 `stop_unconfirmed`。
- 面板 `POST /api/control/enable` 需要布尔 `enabled`。只有托管首次启用成功才向申请页返回一次 `control_token`；动作、停用、定位重置（`POST /api/pose/reset`）和提交速度参数（`POST /api/speed-profile/apply`）的请求体顶层都要带该 token。预览无需接管；刷新、隐藏、失焦、失权均结束本页授权，**另一标签页即使看到 `enabled=true` 也不继承 token**。手控页每 50 ms 提交输入，空闲提交零轮速。
- 串口状态用单调 `generation`/`stamp`；位姿与盘球电流看原采样时间，常规缓存时效 0.5 s。SharedVisionClient 按 `generation`+`sample_id` 去重，冻结样本反复轮询不会变新；超龄、缺时间或未来帧按无效处理。位姿先验 `frame_ts` 是单调秒，不能直接减 `capture_time_s`。

### 面板读数

| 状态 | 含义 | 现场操作 |
|---|---|---|
| 只读 | `comm.service.allow_motion=false`，脚本可登记运行 | 可以比较视觉和策略；所有运动申请被拒（`motion_disabled`） |
| 等裁判、已抑制或等授权 | 已登记，首拍申请未发出 | 核对裁判、抑制、闸门和通讯，等新主线程决策 |
| 控制中 | `owner.role=strategy` | 查看脚本名；悬停看 PID/连接编号 |
| 手控 | 面板持有授权 | 手控期间新策略启动会被拒，先停稳再释放 |
| 需重启 | 脚本仍在，但首次申请机会已用 | 确认安全后重跑 `xel-run` |
| 等停车、失联或串口异常 | 无法确认停车或最新状态 | 先确认设备、通讯应答与服务日志 |

托管策略持有控制权时，速度图的请求、约束结果和生效参数来自该策略，至多 10 Hz 随轮询上传；过期超过 0.3 s 或换权即失效。实测速度来自面板读取的底盘反馈，缺失显示不可用。**候选速度参数预览/应用仍针对面板本地 `Car`，不能远程改写另一个策略进程**（详见[速度曲线与速度参数](speed-profile.md)）。

## 安装（Linux、`systemd --user`）

以下命令来自本地官方文档，假定项目在 `~/Software`、解释器为 `~/Software/venv/bin/python`。串口仅 IL；SIM 用原入口。运行用户需设备权限和 `fuser`。

先记录原启动方式。**只在设备空闲且现场确认停稳时**停掉旧面板、视觉和直接策略，确认没有会自动拉起它们的旧单元；确认同名用户单元不存在再安装（下面安装循环拒绝覆盖）。单元把 `%h/Software` 写死，路径不同先在专用副本改好再校验。

```bash
cd ~/Software
fuser /dev/ttyTHS1 /dev/video0 /dev/video2 /dev/video4 /dev/video6
systemd-analyze --user verify deploy/systemd/managed/xel-*.service

unit_dir="$HOME/.config/systemd/user"
install -d "$unit_dir"
for unit in xel-uart xel-vision xel-panel
do
  if test -e "$unit_dir/$unit.service" || test -L "$unit_dir/$unit.service"
  then
    echo "已存在 $unit.service，先备份，未覆盖"
    exit 1
  fi
done
install -m 0644 deploy/systemd/managed/xel-uart.service \
  deploy/systemd/managed/xel-vision.service \
  deploy/systemd/managed/xel-panel.service "$unit_dir/"
systemctl --user daemon-reload
```

放置 `xel-run` 软链（不覆盖已有路径）：

```bash
mkdir -p "$HOME/.local/bin"
if test -e "$HOME/.local/bin/xel-run" || test -L "$HOME/.local/bin/xel-run"
then echo "已存在 xel-run，未覆盖"
else ln -s "$HOME/Software/src/tools/xel-run" "$HOME/.local/bin/xel-run"; fi
# 确保 ~/.local/bin 在 PATH，或直接调用完整路径
```

`~/Software` 若就是专用发布目录，可按官方文档创建空标记（不要覆盖已有文件）：

```bash
release_dir="$HOME/Software"
if test ! -e "$release_dir/.xel-managed" && test ! -L "$release_dir/.xel-managed"
then touch "$release_dir/.xel-managed"; fi
```

启动并确认：

```bash
systemctl --user enable --now xel-uart.service xel-vision.service xel-panel.service
systemctl --user is-active xel-uart.service xel-vision.service xel-panel.service
systemctl --user status xel-uart.service xel-vision.service xel-panel.service
journalctl --user -u xel-uart.service -u xel-vision.service -u xel-panel.service -n 80 --no-pager
test -S "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/xel/uart.sock"
curl -fsS http://127.0.0.1:8080/api/state | python3 -m json.tool
```

期望三项都 `active`，日志没有循环重启，socket 存在，`/api/state` 可读且 `stale=false`、默认 `allow_motion=false`、`owner` 为空。串口配置/占用失败退出码 2、抑制看门狗到时退出码 3，这两种状态不循环拉起；其他异常每 5 秒重启。无人登录也要启动时，检查 `loginctl show-user "$USER" -p Linger` 为 `Linger=yes`；未启用的机器由管理员运行 `loginctl enable-linger "$USER"`。

### 单独连面板或读共享缓存

已有 `xel-panel` 服务时直接访问 8080，不要另起面板。仅在单独调试且面板单元已停时：

```bash
cd ~/Software/src
export XEL_UART_SOCKET="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/xel/uart.sock"
export XEL_VISION_MANAGED=1
../venv/bin/python control_panel.py --host 127.0.0.1 --port 8080 --no-runtime
```

`--no-runtime` 只接状态和共享视觉，不能手控；需要同进程底盘诊断时去掉它。面板仅供可信用户，建议经本地回环或 SSH 转发访问；手控 token 只隔离不同页面的控制会话，不提供网络用户身份认证。

## 回滚

先退出策略并停稳；停用本次安装的用户单元（保留文件便于核对）：

```bash
systemctl --user disable --now xel-panel.service xel-vision.service xel-uart.service
systemctl --user is-active xel-panel.service xel-vision.service xel-uart.service
unset XEL_UART_SOCKET XEL_UART_ROLE XEL_VISION_MANAGED XEL_VISION_SERVICE_PORT
fuser /dev/ttyTHS1 /dev/video0 /dev/video2 /dev/video4 /dev/video6
```

确认设备释放后回原工作目录恢复原启动命令。卸载时只移走本次安装的三个单元、软链和自建空标记，恢复原备份并 `systemctl --user daemon-reload`；不要动其他用户单元。

## 验收边界：尤其别忽略失联停车

托管模式已有串口只读/归零应答实测（本地 `docs/reviews/issue90-serial.md` 等），但官方文档明确标注了**尚需独立验收**的部分：

- 不要跳过台架对最坏情况的验证：策略卡死、强杀、裁判锁定、串口服务强杀、拔线及重连。需要记录最后有效命令、零指令应答、实际轮速和盘球停止时刻。
- 官方文档核对过电子仓库某次提交的串口收包和主循环，未找到“无包后将轮速及盘球同时清零”的逻辑，且未核验实装固件版本。**强制杀死串口服务或拔线后，执行进程本身无法再保证发出停车帧**。不能仅凭上层撤权就宣称物理上一定停下。
- 安装样例默认只读；启用运动另受抑制、裁判、MotionGate、通讯健康和零指令应答要求约束。服务启动沿用 `safety.json`，若启用限时抑制，原看门狗仍会退出进程。
- 上述 `systemd` 安装与回滚命令未在本 Wiki 构建环境执行，属于本地官方文档的摘录；以实际机器验证为准。

## 延伸阅读

- [速度曲线与速度参数](speed-profile.md)：请求、约束、下发、实测四条线怎么分。
- [策略追踪与函数时间线](strategy-trace.md)：常驻服务下用 `xel-run` 启动的自定义策略如何录制函数时间线。
- [控制面板](modules/panels.md)、[上下位机通信](modules/communication.md)、[运维与发布](operations.md)。
- 原始文档：`Software/docs/MANAGED_RUNTIME.md`、`docs/reviews/issue90-strategy-handoff.md`、`docs/reviews/issue90-integration-acceptance.md`、`docs/reviews/issue90-serial.md`。
