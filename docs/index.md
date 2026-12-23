# Xelerators Software Wiki

RoboCup 加速器战队的软件文档站。主站围绕 **Software** 仓库：现场运行时、感知与定位、运动控制、技能层、策略与 MLP、上下位机通信、调试与运维；团队原有的机械、视觉、编程进阶和赛季日志作为「团队知识库」一并保留。

!!! tip "新：按函数走线，定位每一拍"
    控制面板「策略追踪」现在可以把**场地轨迹**和 **VizTracer / Perfetto 函数时间线**双向定位：点轨迹跳到对应函数区间，选函数区间回到对应走线时刻；同一 tick、同一微秒时钟。函数时间线默认关闭，显式设置 `Trace.Native=true` 才会录制，用 `metadata.json` 的 `trace_mode.effective` 确认。先读[策略追踪与函数时间线](software/strategy-trace.md)。

!!! note "philia 新分支：参数曲线路径点（FollowExpression）"
    philia 的 `feat/navigation-follow-expression` 工作树新增「曲线拟合路径点」功能：`FollowExpression` 把受限参数表达式 `x(t), y(t), yaw(t)` 采样成场地球路径点，规划安全折线后连续跟踪，途中不在每个采样点停车。它**尚未合入 `main`、尚未接入比赛策略**；语法、示例、禁区/无进展中止与验收边界见[参数曲线路径点](software/follow-expression.md)。

## 快速入口

| 想做什么 | 从这里开始 |
| --- | --- |
| 第一次配环境、把程序跑起来 | [快速开始](software/quickstart.md) |
| 用函数时间线查“这一拍为什么这样走” | [策略追踪与函数时间线](software/strategy-trace.md) |
| 写曲线路径点、沿弧线/椭圆连续走 | [参数曲线路径点 FollowExpression（philia 分支）](software/follow-expression.md) |
| 托管三服务、用 `xel-run` 切换策略 | [托管运行时](software/managed-runtime.md) |
| 看速度曲线、预览/应用速度参数 | [速度曲线与速度参数](software/speed-profile.md) |
| 理解 0.Base–5.Actuation 的分层与依赖规则 | [架构总览](software/architecture.md) |
| 找某个目录、入口文件或模块职责 | [目录地图](software/directory-map.md) |
| 按函数名、类名、常量或文件名查文档 | [函数索引](software/symbols.md) |
| 查看单个函数/类的签名与说明 | [API 参考](api/generated/) |
| 改策略、技能或 MLP 之前 | [策略与运行时](software/modules/strategy.md)、[技能层](software/modules/skills.md)、[MLP 连续策略 5.3](software/modules/mlp.md) |
| 现场排查丢球、方向反、机器人不动 | [调试与排障](software/debugging.md) |
| 提交前跑测试、模拟器验收 | [测试与验收](software/testing.md) |
| 部署、改配置、回滚版本 | [运维与发布](software/operations.md) |

## 文档分区

| 分区 | 内容 |
| --- | --- |
| [Software 总览](software/index.md) | 仓库职责、main 新能力、philia FollowExpression 分支说明、实测与验收边界、事实来源（main `2c50e45` + 分支快照 `1aaa8d9`） |
| Software 核心模块 | 视觉与定位、运动控制、技能、策略、MLP 连续策略、通信、控制面板 |
| 现场调试与运行 | 策略追踪与函数时间线、托管运行时、速度曲线与速度参数、调试与排障、运维与发布 |
| [团队知识库](team/index.md) | 机械/视觉/编程进阶、架构分析、赛季日志、规范与指南、AprilTag 工具、带注释源码 |
| [版本记录](software/changelog.md) | v1.0.0 到 v9.0.0-rc.1 的版本线，以及 2026 年 12 月 main 开发线摘要 |

## 阅读路线

**新人**：先读[快速开始](software/quickstart.md)，再按[架构总览](software/architecture.md) → [目录地图](software/directory-map.md) 建立结构感，最后跑一遍 `examples/` 里的示例；坐标系和策略接口看[编程进阶](team/ProgramingAdvanced.md)。

**策略 / 技能开发**：从[架构总览](software/architecture.md)确认改动属于哪一层，再读[策略与运行时](software/modules/strategy.md)和[技能层](software/modules/skills.md)；涉及视觉或 MLP 时补[视觉与定位](software/modules/perception.md)、[MLP 连续策略](software/modules/mlp.md)；提交前按[测试与验收](software/testing.md)验证。

**写路径跟踪**：直线/折线到点用 `navigation.Pos2Pos()` / `Move2Path()`；要沿参数曲线连续走，读[参数曲线路径点 FollowExpression](software/follow-expression.md)。该功能只存在于 philia 分支，使用前先确认目标机分支，勿在 `main` 上直接调用。

**比赛维护 / 排障**：先看[调试与排障](software/debugging.md)的症状对照表，要复盘“场上走线 + 函数调用”就直接读[策略追踪](software/strategy-trace.md)；部署看[托管运行时](software/managed-runtime.md)与[运维与发布](software/operations.md)；调速度看[速度曲线与速度参数](software/speed-profile.md)，确认现场版本看[版本记录](software/changelog.md)。

## 关于本站

本站源码在 [SoccerVisonWiki](https://github.com/RoboCupXelerators/SoccerVisonWiki) 仓库的 `docs/` 目录，使用 MkDocs Material 构建，由 GitHub Actions 发布到 GitHub Pages。内容以 `main` 分支为准；涉及具体参数、协议或行为时，以 Software 仓库当前代码和真机实测为准。**默认只读、函数采集需显式开启；本 Wiki 不把尚未验收的台架/实机项目写成已验收。**
