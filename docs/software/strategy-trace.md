# 策略追踪与函数时间线

> 这一页讲的是 **按函数走线**：机器人一拍里「场上怎么走」和「代码里执行了什么函数」现在可以互相对照。
> 内容依据本地 `Software` 的 `docs/STRATEGY_TRACE.md` 与 `strategy_trace.py`（实核提交 `58e9900`，2027-01-01）。

在控制面板 **策略追踪** 页，左边是对局回放（自己、球、其他底盘的时序轨迹），右边是 **VizTracer 1.1.1 原装 Perfetto v52** 的函数调用时间线。点击左侧轨迹上的点或拖动时间轴，右侧自动定位到对应的函数区间；在右侧选中函数或时间范围，左侧也会跳回对应的轨迹时刻。两条线用同一份运行编号、同一个 tick 和同一套微秒时钟串起来，不再靠人工对表。

```text
左侧：场地轨迹 / 时间轴  ──点击或拖动──▶  右侧：函数调用区间
左侧：定位到对应时刻         ◀──选中函数/区间──  右侧：Perfetto 时间线
                              │
                metadata.json + events.jsonl + trace.json
```

!!! warning "函数时间线默认不采集"
    `Trace.Enabled=true` 默认只写**结构化事件**（`events.jsonl` 和退出/异常时的 `scene.coredumpy`），不会生成 `trace.json`。要看到原生函数时间线，必须在 `config.json` 里显式设置 `"Trace": {"Enabled": true, "Native": true}`，并安装 `viztracer==1.1.1`。是否真的生效以 `metadata.json` 的 `trace_mode.effective` 为准，不能把“配置要求 Native”当成“已经录到函数”。

## 1 分钟跑通

在已安装依赖的 `Software` 目录：

```bash
# requirements.txt 已包含可选追踪工具：viztracer==1.1.1、coredumpy==0.5.0
python -m pip install -r requirements.txt

cd src
python Lsh-Macau.py
```

直接运行 `Lsh-Macau.py` 时会自动创建一份运行档案；导入策略作为库、运行测试、面板/视觉子进程时不自动录制。托管运行时用 `xel-run 任意目录/我的策略.py` 启动的脚本同样自动录制，不要求放在 `src/`，沿用同一套开关；退出时先停车并释放控制，再保存档案。`metadata.json` 的 `status` 区分 `completed`（正常结束）、`interrupted`（Ctrl+C、SIGTERM，包括被新策略替换）和 `crashed`（异常或非零退出码）。直连模式下的新增/自定义策略使用下面入口：

要录函数时间线，在 `src/ReasonData/data/config.json` 加覆盖项（不要改默认 schema 之外的自造键）：

```json
{
  "Trace": {
    "Enabled": true,
    "Native": true,
    "NativeArgs": false
  }
}
```

自定义入口或脚本用 `strategy_trace` 包起来跑：

```bash
cd Software/src
python -m strategy_trace run my_strategy.py arg1
```

每次运行默认写到 `log/runs/<UTC时间_PID_随机编号>/`。`XEL_TRACE_DIR` 指定别的档案父目录，`XEL_LOG_LEVEL=DEBUG` 展开 CLI 调试消息以及每条判断的原值/阈值/结果。

## 开关与优先级

直接运行策略和 `python -m strategy_trace run` 共用同一套解析，实际生效值写入 `metadata.json` 的 `trace_mode`（包含启动方式、是否强制、降级原因）。`requested` 是你要求的开关，`effective` 才是实际生效值。

| 配置 / 环境变量 | 实际行为 |
|---|---|
| 默认（`Enabled=true, Native=false`） | 只记结构化事件：`events.jsonl` + 退出/异常时的 `scene.coredumpy`，**没有** `trace.json` |
| `Native=false` + `XEL_TRACE=0/off/false` | 不创建 recorder 或 tracer；环境变量优先级最高 |
| `Enabled=false, Native=false` + `XEL_TRACE=1/on/true` | 只记结构化事件；`1` 只强制开启事件，不改变 Native |
| `Enabled=true, Native=true, NativeArgs=false` | 有函数时间线，无函数参数 |
| `Enabled=true, Native=true, NativeArgs=true` | 有函数时间线与函数参数，**仅诊断用**，开销明显增加 |

- `Trace.Enabled`：结构化事件总开关，默认 `true`。
- `Trace.Native`：VizTracer 函数时间线开关，默认 `false`；文件体积和单拍开销都明显增加。
- `Trace.NativeArgs`：函数参数采集，默认 `false`，且只有 `Native=true` 时生效。
- VizTracer 导入或初始化失败时保留 `events.jsonl`；`requested.native` 仍可为真，但 `native`/`native_args`/`effective` 必须为假，降级原因写入 `trace_mode.degrade` 与 `warnings`。
- `XEL_TRACE_COMPONENTS` 与 `tools.review` 是旧文档里的过时入口，当前主线已不存在；请用本页的面板/CLI 和 `strategy_trace` API。

## 一份档案里有什么

| 文件 | 内容 |
|---|---|
| `metadata.json` | 运行状态、时间原点、后端、源码版本、实际配置、容量和丢失标记、`trace_mode` |
| `events.jsonl` | 原始位姿/球/底盘观测、策略 tick、判断操作数/结果、输出、CLI 日志与调用位置 |
| `trace.json` | 仅 Native 成功时有：VizTracer 函数调用、参数、业务瞬时事件与源码信息；rc.2 起关闭通用返回值采集以避开原生崩溃 |
| `file_info.json` | 启动时源码快照的索引，编辑工作区后仍能按原行号查看 |
| `scene.coredumpy` | 正常退出最后一帧、异常现场或手动保存时的栈/变量 |
| `source/` | 启动时的软件源码副本；外部策略另存为 `entry.py` |

判断和轨迹使用同一 VizTracer 微秒时钟并关联到同一运行编号、同一 tick。**跨函数因果用显式 `cause_id`，不按时间先后猜测。** 坐标函数只记录已读到的原始返回值，不会为日志重新查询硬件或重新计算策略条件。

## 在面板里看一次运行

1. 运行已自动开启档案的标准策略（直接运行或由 `xel-run` 启动均可）。打开控制面板的 **策略追踪** 页；自定义入口按上文用 `python -m strategy_trace run`。
2. 在运行列表中选择一条档案。运行中的页面只轮询小型元数据，完整事件/函数区段在保存现场或结束后再取，避免反复下载整场日志挤占视觉和控制资源。
3. 想立刻保留当前现场时点 **保存现场**：策略在下一个 `tick()` 或坐标观测的主线程边界短暂暂停函数采集，写出 trace 与 coredumpy。这是高开销操作，不要当作每帧操作；若策略卡在 C 调用或阻塞 IO 中，请求保持等待，面板不会在 HTTP 线程里冻结设备。运行中尚未保存现场时，“下载 dump”里可能还没有 `trace.json`。
4. 点击左侧轨迹或拖动时间轴，右侧原生 Perfetto 查看器定位到对应函数区间；选择右侧的函数/时间区间，左侧回放跳到相应轨迹时刻。函数源码与行号由 `file_info.json` 提供，不依赖当前工作区是否已改动。
5. 点 **下载 dump** 得到 `.xeltrace.zip`。它在导出时打包已经写出的记录；**运行中导出不是原子内存快照**，新帧仍在生成。
6. 正常退出或主线程未捕获的 Python 异常也会自动保存。SIGKILL、断电或原生崩溃不保证触发退出处理，最多保留已写出的事件和最近一次手动现场。

离线打开不需要机器人，也不会导入 `LunaPre` 或连接设备：

```bash
python src/control_panel.py --host 127.0.0.1 --port 8080 --no-runtime --no-vision
```

浏览器打开面板，进入 **策略追踪** 页并导入 `.xeltrace.zip`。导入只读取 JSON、源码和 trace 文件，**不执行档案中的 Python**。如果面板报 503，先确认目标 Python 环境装了 `viztracer`；`/trace-viewer/*` 静态资源由已安装的 VizTracer 包在同源提供，现场不需要公网 CDN。

也可在终端操作（在 `Software/src` 下）：

```bash
python -m strategy_trace show RUN_ID --limit 50
python -m strategy_trace export RUN_ID /path/run.xeltrace.zip
python -m strategy_trace import /path/run.xeltrace.zip
coredumpy peek /path/to/scene.coredumpy
coredumpy load /path/to/scene.coredumpy
```

在 Python 里做同样的事，可用 `export_run` / `import_run` 转移 `.xeltrace.zip`，用 `list_runs` / `read_run` 只读枚举与读取，并用 `run_path` 校验运行目录；这些接口和 CLI 都不连机器人，也不执行档案里的代码。

### 回放能看到什么

- 自身、球和其他底盘的轨迹按实际时间从蓝色渐变到橙色，用实线、点线和虚线区分；和总览共用场地尺寸与投影（`+X` 朝上、`+Y` 朝左）。
- 位姿 `(0,0,0)` 合法；缺失哨兵和超过 0.5 秒的定位间断**不连线、不补零**。没有定位时保留原场地，但不伪造机器人位置。机体球的观测只有在当时有最近有效位姿时才能转换到场地；不会为补齐轨迹额外查询视觉。
- 其他底盘按 200 ms 内一对一最近邻关联成**观测轨迹编号**，不代表机器人身份或敌我；空帧、交叉歧义、定位缺失会断开。没有底盘数据的旧档案仍可打开。
- 每次改变回放时刻，只用此刻之前最多 250 ms 的连续球观测做短窗直线拟合，按滚动减速度 98 cm/s² 外推 0.30 秒，显示方向箭头和半透明预测点。透明表示观测年龄与拟合残差，**不是命中概率**；缺失、过旧、样本不足或异常跳变时不外推。这个展示估计不会写回档案，也不是运行时的 `BallLandingPredictor`。
- 2 / 5 / 10 / 30 秒显示窗口，默认只显示游标前 5 秒；“全部”才展示整段。可开关视觉轨迹与未融合位姿；自身融合线是在浏览器重估的视觉偏置，仅供回放比较。“未融合位姿”展示档案里的 `pose`，真正下位机原始输入另记为 `pose_bits`，当前没有独立图层。

面板后端在 `src/trace_panel.py`（只读接口，不导入 `LunaPre`、不连设备）。`/api/traces/<run>/checkpoint` 是唯一会向运行中策略发信号的接口（登记保存请求）；`/api/traces/import` 只写本地档案，其余不触达设备。

## 用显式判断把业务语义接到函数线上

原生函数时间线能回答“执行了哪些函数、各花了多久、调用从哪里来”，但 **调用过某方法不代表策略用了它的返回值，也不会自动解释任意 `if`**。在策略里加 `decision` / `because`，就能把业务判断和下游动作连到带 `cause_id` 的事件：

```python
import strategy_trace as trace

trace.tick("my_strategy")
angle = existing_angle_calculation()       # 原逻辑只求值一次
aligned = angle <= limit
cause = trace.decision(
    "shot.angle", aligned,
    {"angle_deg": angle, "limit_deg": limit},
)
if aligned:
    with trace.because(cause):
        peripheral.ShootBall()
```

- 每拍由 `run_strategy_tick()` 在入口分配一次 `trace.tick`；`step` 和 `after_step` 同拍同号，外层嵌套时不重复编号。手写 `while True` 的旧脚本仍是 `tick=0`，不伪造周期号。
- `trace.observe(kind, value)` 可记录模型分支、输出、报告等业务观测；`trace.event()` 记录自定义事件；`trace.because(cause)` 让里面的事件自动带上 `cause_id`。
- 当前已为 `Lsh-Macau` 接入关键分支证据；其他策略能记函数调用、参数、原始位置和输出，新增业务判断需要调用上述接口。
- 射门档案区分请求、许可拦截、后端返回和物理反馈。`Kick` 返回 True 不会被标成“击球成功”。轮速记录保存调用请求、端口重排值和限幅/斜率限制后的实际下发值。

实际写代码时，`strategy_trace.decision` 记录一个结果并返回事件 ID；把依赖该结果的调用放进 `strategy_trace.because` 的上下文，就能得到带同一因果 ID 的输出事件。`strategy_trace.event` 记录没有业务判断名的现场事件，`strategy_trace.observe` 才用于坐标读数或每拍载荷。

### 常用公开接口

| 接口 | 用途 |
|---|---|
| `strategy_trace.tick(name="strategy", **values)` | 新控制周期；返回本拍 tick 编号；`values` 必须是本拍已读取的值 |
| `strategy_trace.decision(name, result, values=None, *, cause_id=None, stack=True)` | 记录显式业务判断；返回事件 ID，可作为后续 `cause_id` |
| `strategy_trace.because(event_id)` | 上下文管理器：把明确依赖该判断的事件/输出关联到它，不按时间先后猜因果 |
| `strategy_trace.event(kind, name, values=None, *, cause_id=None, stack=True)` | 记录自定义即时事件；传入显式 `cause_id` |
| `strategy_trace.observe(kind, value)` | 记录坐标原始值或每拍决策载荷；`orbit`/`mlp` 每拍保留一次，坐标类 20 ms 限频 |
| `strategy_trace.navigation_calls(events, metadata=None)` | 只按显式 `cause_id` 重建 `Pos2Pos`/`velocity_guard` 调用与 `outcome`；用于事件-only 导航复盘 |
| `strategy_trace.list_runs(directory=None)` / `strategy_trace.read_run(run_id, directory=None)` | 只读列出/读取运行档案（`read_run` 页面最多前 200000 条） |
| `strategy_trace.run_path(run_id, directory=None)` | 校验运行 ID 并返回档案目录，拒绝路径逃逸 |
| `strategy_trace.export_run(run_id, directory=None)` / `strategy_trace.import_run(data, directory=None)` | 打包导出/安全导入 `.xeltrace.zip`；导入不执行其中的 Python |
| `strategy_trace.RunRecorder` | 一次进程运行的记录器；`RunRecorder.pause()` 等用于明确保存边界，策略一般用上面的模块函数即可 |
| `strategy_trace.auto_start(config=None)` | 标准策略入口按配置/环境变量决定是否自动开启档案；库导入、测试、面板/视觉子进程默认不录 |

其中 `list_runs` / `read_run` / `run_path` 只做只读访问和路径边界校验，`export_run` / `import_run` 负责 `.xeltrace.zip` 转移；`auto_start` 只在合适入口自动开启，不影响库导入与测试。

## 不装 VizTracer 也能复盘导航

关闭 Native 时，仅凭 `metadata.json` + `events.jsonl` 也能解释一次 `Navigation.Pos2Pos`。`strategy_trace.navigation_calls(events, metadata)` 只按显式 `cause_id` 重建调用；找不到父事件的 result/constraint 放进 `unlinked_event_ids`，旧记录 `tick=0` 或缺失 tick 记为 `tick=None, tick_known=False`，不会按 20 ms 分桶猜周期或因果。

| 事件 | 含义 |
|---|---|
| `decision / Navigation.Pos2Pos` | 本拍调用与 `reason`/`phase`/`result`/`chassis_requested`；`result=True` 只表示到达 |
| `output / Navigation.Pos2Pos.result` | 底盘返回 `chassis_accepted`（可能为 null=未知），`cause_id` 指向请求事件 |
| `constraint / Navigation.velocity_guard` | 约束后的 `requested_body`/`applied_body`/`reason`；`applied_body=null` 表示拒绝，`cause_id` 指向同一请求 |

`src/tests/fixtures/issue96_navigation/` 提供只有 `metadata.json` + `events.jsonl` 的三份脱敏样例，可直接复盘：

| 样例 | 事件 ID 链 | 结论 |
|---|---|---|
| `moving` | `#1 tick` → `#2 Navigation.Pos2Pos` → `#3 Navigation.velocity_guard(cause_id=2, applied_body=[0.8,0,0], reason=clear)` → `#4 Navigation.Pos2Pos.result(cause_id=2, chassis_accepted=true)` | 底盘接受请求，但不同于已到达；物理反馈仍未知 |
| `invalid_pose` | `#2 Navigation.Pos2Pos(reason=invalid_pose, chassis_requested=false)` | 无有效位姿，未请求后端 |
| `constraint_rejected` | `#3 Navigation.velocity_guard(cause_id=2, applied_body=null, reason=restricted_path_blocked)` → `#4 Navigation.Pos2Pos.result(cause_id=2, chassis_accepted=false)` | 速度约束拒绝请求 |

```bash
# 在 Software 仓库根运行；CLI 示例（先 cd src）
python -m pytest src/tests/test_navigation_event_replay.py -q
cd src
python -c "import json,strategy_trace as t; ev=[json.loads(l) for l in open('tests/fixtures/issue96_navigation/moving/events.jsonl')]; m=json.load(open('tests/fixtures/issue96_navigation/moving/metadata.json')); print([c['outcome'] for c in t.navigation_calls(ev,m)['calls']])"
```

返回 `['moving']` 只表示底盘明确接受了请求，**不等于到达或真的移动**。单独的 `translating`/`turning` 也只说明请求阶段；实际位移还需要独立位置反馈。`outcome` 分类以本地 `STRATEGY_TRACE.md` 表格为准（`backend_unavailable`、`backend_error`、`constraint_rejected`、`backend_rejected`、`unknown`）。

## 托管运行时：命令为什么没有生效

启用 `xel-uart` 后，策略进程只把目标写进本地缓存，由后台线程发给服务端，服务端仍可能拒绝。因此 `SetMotor.sent` 和 `chassis_accepted=true` 只表示目标已交给后端，**不表示服务端已接受**。`run` / `backend` 事件的 `managed_uart` 标明本次是否为托管模式，再按下表查原因：

| 事件 | 含义 |
|---|---|
| `decision / MotionPermission.lost` | 从允许变为不允许运动，或启动后首次检查就不允许。`reason` 是原因 |
| `decision / MotionPermission.reason` | 仍不允许运动，但原因变了，例如先等裁判、后被新策略替换 |
| `decision / MotionPermission.granted` | 恢复允许运动 |
| `output / SetMotor.rejected` | 许可检查通过后授权才失效，这一拍目标没有进入后端 |
| `UartService.<op>` | `drive`、`kick`、`acquire` 等请求的结果。`ok=false` 时 `error` 是服务端或本地的拒绝原因 |
| `output / ShootBall.denied` | 航向恢复未决（`reason=heading_recovery_pending`）时弹射被拒；盘球与停车不受影响 |

`UartService.<op>` 只在结果变化时记一条：同一错误连续出现不重复，恢复时记 `ok=true`。没有对应的失败事件，表示该操作在记录期间没有被拒绝。后台线程发出的 `drive` 事件 `tick=0`，用 `ts_us` 对照，不要当成某一拍的结果。`Navigation.Pos2Pos` 遇到 `motion_denied` 时直接带 `permission_reason`，`navigation_calls` 会原样返回。若一次 `drive` 被拒后解释里没有显示撤权原因，先看服务端快照是否已经刷新：客户端会先等收到已撤权且已停车的服务快照再断言 `last_revoke_reason`（`c88c349`），不要拿拒绝瞬间的旧状态下结论。

`xel-run` 在 2026-12-26 之后会在 MLP 只读预检**之前**声明策略入口（`strategy_trace.declare_entry(path)`，`e0c2c0d`）：预检本身会首次导入 `ReasonData`，如果等到 import `LunaPre` 才声明，默认运行档案就漏建了。预检仍先于硬件初始化。

常见 `reason`（完整文字由 `LunaPre/runtime.py:_managed_permission_reason` 给出，日志里是同一句）：

| reason 开头 | 含义 |
|---|---|
| `xel-uart service is read-only` | 服务启动时没有允许运动（单元去掉 `--enable-motion`） |
| `referee gate is locked` / `motion gate is not GROUNDED` / `motion is inhibited` | 裁判未放行 / 机器人未落地或闸门状态过期 / 运动抑制 |
| `xel-uart communication health is not OK` | 串口通讯异常 |
| `UART control is held by ...` | 控制权在手控面板、另一个策略或其他客户端手里 |
| `no UART control authorization` | 一次性授权已用掉或被撤销。括号里的 `last_revoke_reason` 是服务端撤权原因，例如 `strategy_superseded`、`manual_takeover` |
| `serial link dropped; the strategy will re-register and resume automatically` | 串口掉线后同一策略会自动重新登记并申请 |
| `xel-uart client is not connected` / `xel-uart state is stale` | 与服务断开 / 还没有新鲜状态 |
| `strategy is not registered with xel-uart` | 没有用 `xel-run` 或托管目录的 Python 入口启动 |
| `simulator control is disabled` | 仅 SIM：模拟器没有打开控制 |
| 没有 `reason` | 后端没有给出原因（直连串口多为裁判未放行），按未知处理 |

## 记录范围、开销与限制

- 位姿/球/底盘等列表观测最多 50 Hz/线程；同线程同 kind 的相同状态 20 ms 内只记一条。
- 每拍决策事件按运行、线程、kind 和 tick 保留一次，不套用坐标限频；同一拍重复调用只留一条。手写循环 `tick=0` 没有周期号，也不做坐标限频。
- 关键业务事件和最终输出不按坐标频率节流；记录故障只写 `trace_mode`/日志，不改变物理输出或策略异常处理。
- 后台事件队列上限 8192；磁盘失败或队列丢失会在 metadata 与面板中明确显示。函数环形缓冲默认 500000 条，溢出会标记，**档案不是完整调用历史**。
- 页面最多加载前 200000 条事件，并会提示；完整文件仍可下载。JSONL 持续追加，异常留下的末尾半行可恢复读取。
- coredumpy 只读事后变量观察，不恢复设备连接、不重放物理输出、不支持继续运行。保存现场时对普通对象只读取已存实例字段（最多 64 项），不求值 property、`__getattr__`、`__dir__` 或 `repr`；slots/C 扩展对象只保留类型。
- **性能**：旧基准只跑拦截预测，没经过底盘，漏掉了两个每拍都带调用栈的事件（速度约束和轮速输出）。2026-12-25 补上真实底盘链路（`Navigation.Pos2Pos -> constrain_robot_velocity -> Car`），在 x86 容器（CPython 3.13）交替三轮、每轮 300 拍、周期 20 ms 取中位数：

| 版本 | 关闭 P95 (ms) | 仅事件 P95 (ms) | 增量 (ms) |
|---|---:|---:|---:|
| 逐帧解析路径 | 2.097 | 4.746 | 2.649 |
| 按文件名缓存 | 2.217 | 2.735 | 0.518 |

两版超期比例和队列丢弃均为 0。**目标机尚未按新负载复测**；下面的 Skemma 数据来自不含底盘的旧负载，不能证明新负载在 Jetson 上满足 1 ms 预算。

下表为 2026-12-17 在 Skemma（Jetson Orin Nano Super，CPython 3.10.12，VizTracer 1.1.1）用固定合成球轨迹、各预热 100 拍再计 1000 拍、20 ms 周期实测的旧负载。它只测拦截预测和记录调用，不是完整比赛策略，也不是实机验收。

| 模式 | 工作 P50 / P95 / P99 (ms) | 超期比例 | 队列丢弃 | 手动暂停 / 关闭 (ms) |
|---|---:|---:|---:|---:|
| 关闭 | 2.841 / 3.313 / 3.906 | 0% | 0 | — |
| 仅事件 | 3.268 / 3.737 / 4.189 | 0% | 0 | 110 / 56 |
| Native 无参数 | 5.977 / 6.726 / 7.685 | 0% | 0 | 6,143 / 9,312 |
| Native 含参数 | 26.080 / 27.785 / 29.772 | 100% | 0 | 12,335 / 18,824 |

仅事件模式的 P95 增量约 0.42 ms、超期增量 0，在该测试中落在 1 ms / 1 个百分点建议预算内。**Native 含参数明显超期，只能在暂停控制后做诊断**；Native 无参数也会增加单拍耗时和文件体积。默认不要把它开到比赛配置里。`dropped` 只统计结构化事件队列，不反映 VizTracer 环形缓冲覆盖。

复现工具在 `src/tools/trace_bench.py`：

```bash
cd Software/src
python -m tools.trace_bench --smoke     # 小参数快测
python -m tools.trace_bench             # 完整测试
```

相关单测：`src/tests/test_strategy_trace.py`、`test_strategy_trace_modes.py`、`test_strategy_trace_ticks.py`、`test_trace_panel.py`、`test_trace_bench.py`、`test_navigation_event_replay.py`（部分需要 VizTracer；缺包会跳过/失败）。

!!! note "验证边界"
    上述性能与界面结果属于源码/本机测试，不代表完整实机验收。本地 `docs/STRATEGY_TRACE.md` 还记录：调用链与实例来源的独立队员验证尚待完成；需要用一份事件-only 样例在未参与改动的环境下找到正确实例、写一段复用现有实例的单拍调用，并指出一例「未移动」的具体原因和事件编号。升级 VizTracer/Perfetto 时应重新验证 `/trace-viewer/` 适配器，因为双向定位绑定这两个版本。

## 延伸阅读

- [控制面板](modules/panels.md)：`#/trace` 页面与全部接口。
- [调试与排障](debugging.md)：从症状走到证据的排查树。
- [托管运行时](managed-runtime.md)：`xel-run` 常驻服务下的策略启动与接管。
- [MLP 连续策略](modules/mlp.md)：`trace.observe("mlp", ...)` 写了哪些输出字段。
- 原始文档：`Software/docs/STRATEGY_TRACE.md`、`Software/docs/reviews/issue96-call-chains.md`、`Software/docs/reviews/issue96-skemma-trace.json`；函数签名见站点 [API 参考](../api/generated/index.md) 中 `strategy_trace` 的条目。
