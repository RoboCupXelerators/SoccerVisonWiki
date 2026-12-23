# 参数曲线路径点（FollowExpression）

> **分支功能，尚未合入 `main`。** 本页依据 philia 的 `Software-follow-expression` 工作树（分支 `feat/navigation-follow-expression`，提交 `c9f749a`，2026-12-22）和本地等价 cherry-pick `1aaa8d9`。截至本页更新，该提交只改 `src/skills/navigation.py`、`src/skills/__init__.py` 和新增测试，**尚未接入 `Lsh-Macau.py` 的比赛流程，也没有实机验收记录**。
>
> 这就是 philia 上的「曲线拟合路径点」功能，代码名 **`FollowExpression`**。需要说清的是：它由**参数方程直接生成**曲线路径点再连续跟踪，不是用最小二乘去拟合一组离散测量点。

## 一句话

在 `skills/navigation.py` 中新增 `compile_path_expression()` 和 `Navigation.FollowExpression()`：把 `x(t), y(t), yaw(t)` 形式的受限参数表达式采样成场地位姿点，按当前位姿先规划一条避开禁区的安全折线，再沿折线取前视点连续下发速度。**中间采样点不是停车点**；正常行进中不调用 `Pos2Pos` 的到点停车/重置，只有终点（或取消、安全中止）才停车。

```text
参数表达式 x(t), y(t), yaw(t)（场地位姿 cm/deg）
        │  compile_path_expression：受限 AST 求值 + 等间隔采样（含两端）
        ▼
场地位姿点列表  ── 首拍按当前位置与禁区规划 ──▶  安全折线路径
                                                    │ 每拍调用一次 FollowExpression
                                                    ▼
                                    投影当前进度 → 取前视点 → 平滑限速/制动
                                    → chassis.FieldMoveVector（仍走许可/护栏）
```

与 `Move2Path` 的区别：`Move2Path` 逐个最终安全目标调用 `Pos2Pos`，每个路径点到达后再走下一个；`FollowExpression` 连续跟踪同一条路径，不会在中间采样点停一次，更适合弧线、椭圆、回环等曲线路径。

## 快速使用

### 预览采样点

```python
import math
from skills.navigation import compile_path_expression

points = compile_path_expression(
    "[60*cos(t), 40*sin(t), 0]",
    (0.0, 2.0 * math.pi),
    samples=65,          # 默认也是 65；含两端，允许 2..1024
    variable="t",        # 默认 t
)
# 场地位姿：[x_cm, y_cm, yaw_deg]；yaw 归一化到 [0, 360)
```

- 坐标是**场地系**：`x_cm` 沿场地 `+x` 轴，`y_cm` 沿场地 `+y` 轴；`yaw_deg` 以场地 `+x` 为零（沿用 `FieldMoveVector` 的坐标约定）。
- `samples` 是**采样点数**，不是插值次数；定义域两端都采样，第 `i` 点对应 `low + (high-low)*i/(samples-1)`。
- 返回的第三项 yaw 在规划时只取**最后一个点**作为终点朝向，不会逐个中间点要求航向对齐。第三项可省略，写成 `[x, y]`。
- 采样点之间是折线近似；曲率大、速度高时应增加 `samples`。代码没有承诺这些离散点与实际解析曲线之间的误差上界，也没有做样条/多项式拟合。

### 在策略里沿曲线走

`FollowExpression()` 是非阻塞的**每拍入口**，必须像 `Pos2Pos()` 一样反复调用；不要用阻塞的 `while` 包住它，也不要同时让 `Pos2Pos()` 控制同一辆车：

```python
import math

# 建议把参数固定成常量；每个控制拍用相同参数调用，内部会续用同一条路线
arrived = navigation.FollowExpression(
    "[60*cos(t), 40*sin(t), 0]",
    (0.0, 2.0 * math.pi),
    samples=65,
    speed_mps=0.8,       # 默认 1.0；最终封顶 POS2POS_COMMAND_LIMIT_MPS=1.45
    final_yaw=0.0,       # 可省略；省略时用表达式最后一项，二维表达式则保持进入时航向
)
if arrived:
    # 最终位置和航向都进入窗口；后续可切到下一个动作
    ...
else:
    # 仍在沿路径行驶，或已被约束/安全中止。不要简单把 False 当成"还在走"。
    ...
```

调用约定：

- 第一次用某组参数调用时编译表达式、从**当前位姿**出发把起点接到第一个采样点，并逐段规划安全折线；不是把车瞬移到采样点 0。
- 同实例、同参数的后续调用会续用路线和进度并继续发速度；`arrived=True` 后同参数重复调用直接返回 `True`，不重发运动。
- 更改表达式、定义域、采样数、变量、速度或终点航向会丢弃旧路线并重新起算；重新起算前会先停车、清空路线/PID。主动取消用 `StopFollowExpression()`。
- 调用 `Pos2Pos()` 也会清除表达式状态（由 `Pos2Pos` 接管）；要取消且不接管，请用 `StopFollowExpression()`。
- 步行中的 `False` 可能表示行驶中，也可能是安全中止；原因见下表的 `reason`。当前实现写 `Navigation._last_navigation`，没有独立公开 getter；不要把它当稳定业务接口。

### 返回值与到达条件

`FollowExpression(...) -> bool` 仅在**剩余弧长进入近终区、终点位置与终点航向都进入到点窗口**时返回 `True`：

- 位置窗口半径 `arrival_cm = max(1.0, Motion.ErrorRange × 0.5)`；默认 `ErrorRange=10` 时为 **5 cm**。
- 航向误差不超过 `Motion.ErrorRange`（默认 **10°**）。
- 位置已经到窗口、但航向未对齐时，返回 `False`，先转入原地对准 `final_yaw`（与 `Pos2Pos` 到达后的转向一致）；对准后再返回 `True`。
- 正常沿路径时是“前视点 + 连续限速”的闭环，不是严格时间参数化：单拍速度受路径剩余长度制动曲线、接近终点降速、方向比例和底盘速度护栏共同限制。`speed_mps` 默认为 1.0，传给方法后还会钳到 `POS2POS_COMMAND_LIMIT_MPS=1.45`。

## 表达式语法与限制

`compile_path_expression()` 使用 `ast.parse(..., mode="eval")` 后的**受限递归求值器**，不调用 `eval`/`exec`，不执行表达式内的 Python 代码。

| 允许项 | 说明 |
|---|---|
| 数值常量 | 只接受有限实数；`bool` 不算坐标。不允许字符串、`None` 等 |
| 变量 | 默认 `t`，可改 `variable`；必须是普通标识符，非关键字、不以 `_` 开头，且不能与函数或常量重名 |
| 常量 | `pi`、`tau`、`e` |
| 容器 | 只用于返回 `[x, y]`、`[x, y, yaw]` 的列表/元组；每项维度必须一致 |
| 一元运算 | `+`、`-` |
| 二元运算 | `+`、`-`、`*`、`/`、`//`、`%`、`**`（指数绝对值最多 64） |
| 函数 | `abs`、`acos`、`asin`、`atan`、`atan2`、`ceil`、`cos`、`degrees`、`floor`、`hypot`、`max`、`min`、`radians`、`sin`、`sqrt`、`tan` |

**拒绝**：属性访问（如 `t.__class__`）、下标/切片、lambda、条件表达式、比较/布尔表达式、推导式、关键字参数、未在白名单里的名字/函数（如 `open`、`__import__`）。表达式 AST 总节点数最多 256。

其他校验：

- `domain=(low, high)` 必须都是有限实数且 `low < high`；`samples` 必须是真整数且 `2 ≤ samples ≤ 1024`。`bool` 当 `samples` 会被拒绝。
- 每一行必须返回 2 或 3 个有限实数，且所有行同维度；否则抛 `ValueError`。
- 所有采样点完全相同（无移动）会抛 `ValueError("path expression produces no movement")`；常数路径不能用来原地转向，转向是到点后的行为。
- 第三项 yaw 归一化到 `[0, 360)`。非法表达式在第一拍规划前抛 `ValueError`，不会发出这条新路线的运动指令；若此前已有表达式活动路线，换新参数时会先停车再编译。

### 示例

```python
# 直线：(0,0) → (60,0) cm
compile_path_expression("[t, 0]", (0, 60), samples=31)

# 椭圆：长轴/短轴 60/40 cm，t∈[0,2π] 回到起点
compile_path_expression("[60*cos(t), 40*sin(t)]", (0, 2 * math.pi))

# 抛物线；第三项只作终点朝向，可被 final_yaw 覆盖
compile_path_expression("[t, 0.01*t**2, 90]", (-30, 30))

# 自定义参数名
compile_path_expression("[u, 2*u]", (1, 2), samples=2, variable="u")
```

## 安全规划、前视与中止

### 首拍路线规划

第一次调用（或参数改变后）会：

1. 用 `FieldGeometry` 的受限区参数检查**每一个采样点**；任一点在禁区内即 `expression_target_restricted`，不生成路线。
2. 从当前位姿起，依次对每个采样点调用现有 `_plan_navigation_route()`（与 `Pos2Pos` 同一套可见图/圆角/走廊规划）寻找安全折线；某段没有安全路线则 `no_safe_route`。
3. 去重后少于两个顶点或总弧长 ≤ 1e-6 则 `invalid_target`。
4. 得到按累计弧长 `cumulative_cm` 索引的 `route`、终点 `final_yaw` 和本次参数 key，供同参数后续调用续用。

因此，**实际跟踪的是规划后的安全折线**：直线原始曲线穿过禁区时，规划器可能绕圆角/走廊；此时轨迹不等于原始表达式曲线。这是有意的安全取舍。

### 每拍前视与速度

- 把当前位姿投影到路径，只允许进度向前；每前进至少 **1 cm** 记一次“有进展”。
- 离终点还远时，从当前进度向前最多 **18 cm** 取前视点。若当前到前视点的直线会碰禁区，按 1 → 0.5 → 0.25 → 0.125 倍缩放重试；四次都不安全则 `no_safe_lookahead` 并停车，不输出未经验证的捷径。
- 平移速度先限制为 `min(speed_mps, sqrt(2 × POS2POS_BRAKE_ACCEL_MPS2 × max(0, brake_distance_cm − arrival_cm)/100))`；`POS2POS_BRAKE_ACCEL_MPS2=2.2`，未到窗口时最低保护速度 `POS2POS_APPROACH_MIN_MPS=0.10 m/s`（纯数学上，实际还受护栏/底盘限制）。
- 距终点弧长进入 `max(10 cm, 2×arrival_cm)` 后直接瞄准真实终点并按剩余直线距离制动；到达位置窗后再处理终点 yaw。
- 方向缩放、速度护栏、轮速分配、裁判许可等仍走原有执行链。`FollowExpression` 只下发 `FieldMoveVector` 请求，不绕过 `Car`、视觉/位姿检查或导航安全层。
- **无进展保护**：离终点还远且超过 **2.0 s** 进度没有增加 ≥1 cm，则报 `no_progress`，停车并丢弃路线。它不把“正在转向/底盘拒绝/速度为零”当成已到终点。

### 中止、停车与状态

`StopFollowExpression()` 会调用 `_abort_follow("stopped")`：停车、清空表达式路线和 PID/进度状态。异常的 `_abort_follow` 也都执行停车和清空。

| `reason`（最近导航状态） | 含义 / 发生点 |
|---|---|
| `following` | 正常跟踪；返回 `False`。`_last_navigation` 中有 `progress_cm`、`remaining_cm`、前视 `waypoint`、`target_arc_cm`、`speed_mps`、`chassis_accepted` 等 |
| `arrived` | 位置与 yaw 都到达；返回 `True` 并已停车 |
| `turning` | 位置到窗但 yaw 未对齐；返回 `False`，原地对准 `final_yaw` |
| `expression_target_restricted` | 至少一个采样点在禁区内；未发该路线运动 |
| `no_safe_route` / `invalid_target` | 采样点之间无安全路线 / 路线无有效长度 |
| `no_safe_lookahead` | 前视点多次缩短仍被禁区阻挡；已停车丢弃路线 |
| `motion_denied` / `invalid_pose` / `pose_reanchor_settle` / `pose_in_restricted_area` | 无运动许可、无有效位姿、重锚停稳期、当前位姿已在禁区；均中止 |
| `no_progress` | 2 s 内进度不足 1 cm；中止 |
| `stopped` | 显式调用 `StopFollowExpression` |

状态失效边界：无位姿、失去运动许可、重锚停稳或当前/采样点在禁区时，本功能会停车并丢弃路线；下一次同参数调用会从**当时的位姿**重新规划，而不是回到原来的进度。运行中若实际位姿明显偏离曲线，进度投影只向前看，可能影响剩余路径长度和到达判断；此时应先停车并重新起算或改用 `Pos2Pos`/`Move2Path`。

## 限制与验收状态

- 本页来自 philia 的 feature 分支；**没有在 `main` 中**，也没有在 `Lsh-Macau.py` 中接入调用。比赛策略若未见相关改动，不应假设它已经自动使用曲线路径。
- 该提交没有添加实机验收、性能预算或曲线跟踪误差记录。单测在无硬件的桩底盘上验证：
  - `src/tests/test_navigation_follow_expression.py` 共 **25 项**（2026-12-23 在本地 `test/navigation-follow-expression`/`1aaa8d9` 运行：`25 passed`；测试通过 `ROBOCUPX_BITS=SIM`、隔离数据目录与空闲示意端口运行）。
  - 覆盖端点/命名变量采样、拒绝不安全/非法表达式、直线与闭合椭圆途中不发送 stop、仅终点一次 stop、禁区内采样拒绝、采样点间绕行规划、终点 yaw/turn、2 s 无进展中止、参数错误无运动、显式停止。
- 不要把这些桩测试当作实车验收：真实 `navigation` 下速度/制动、定位延迟、轮速限制、裁判许可和底盘反馈比夹具复杂；场地坐标/初始位姿也必须先确认。
- 当前没有像 `Navigation.Pos2Pos` 那样写入 `Navigation.Pos2Pos`/`velocity_guard` 的显式 decision 事件；`FollowExpression` 主要写内部 `_last_navigation`。用[策略追踪](strategy-trace.md)能看到相关函数调用，但业务字段复盘需要后续补埋点或先在受控台架上验证。
- 函数签名与源码：`src/skills/navigation.py` 的 `compile_path_expression`、`Navigation.FollowExpression`、`Navigation.StopFollowExpression`；API 参考页由本地 `Software` 当前 `1aaa8d9` 源码重新生成。philia 的原始 feature 提交为 `c9f749a`，相关三个文件与本地 cherry-pick blob 完全一致。

## 延伸阅读

- [技能层](modules/skills.md)：导航技能的装配与边界。
- [调试与排障](debugging.md)：导航无路、丢位姿、禁区/许可问题的排查。
- [策略追踪与函数时间线](strategy-trace.md)：看调用区间和每拍事件。
- [策略与运行时](modules/strategy.md)：`navigation` 句柄来自 `build_skill_assembly()`。
- 原始来源：philia `/home/philia/Software-follow-expression` 的 `feat/navigation-follow-expression@c9f749a`；本地 `test/navigation-follow-expression@1aaa8d9`（cherry-pick）；测试 `src/tests/test_navigation_follow_expression.py`。
