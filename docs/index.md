# Xelerators Software Wiki

RoboCup 加速器战队的软件文档站。主站围绕 **Software** 仓库：现场运行时、感知与定位、运动控制、技能层、策略与 MLP、上下位机通信、调试与运维；团队原有的机械、视觉、编程进阶和赛季日志作为「团队知识库」一并保留。

## 快速入口

| 想做什么 | 从这里开始 |
| --- | --- |
| 第一次配环境、把程序跑起来 | [快速开始](software/quickstart.md) |
| 理解 0.Base–5.Actuation 的分层与依赖规则 | [架构总览](software/architecture.md) |
| 找某个目录、入口文件或模块职责 | [目录地图](software/directory-map.md) |
| 按函数名、类名、常量或文件名查文档 | [函数索引](software/symbols.md) |
| 查看单个函数/类的签名与说明 | [API 参考](api/generated/) |
| 改策略、技能或 MLP 之前 | [策略与运行时](software/modules/strategy.md)、[技能层](software/modules/skills.md)、[MLP 高层策略](software/modules/mlp.md) |
| 现场排查丢球、方向反、机器人不动 | [调试与排障](software/debugging.md) |
| 提交前跑测试、模拟器验收 | [测试与验收](software/testing.md) |
| 部署、改配置、回滚版本 | [运维与发布](software/operations.md) |

## 文档分区

| 分区 | 内容 |
| --- | --- |
| [Software 总览](software/index.md) | 仓库职责边界、硬件与分支、当前分支的改动与实测数据 |
| Software 核心模块 | 视觉与定位、运动控制、技能、策略、MLP、通信、控制面板 |
| [团队知识库](team/index.md) | 机械/视觉/编程进阶、架构分析、赛季日志、规范与指南、AprilTag 工具、带注释源码 |
| [版本记录](software/changelog.md) | v1.0.0 到 v9.0.0-rc.1 的版本线，以及 2026 年 9–10 月的阶段更新 |

## 阅读路线

**新人**：先读[快速开始](software/quickstart.md)，再按[架构总览](software/architecture.md) → [目录地图](software/directory-map.md) 建立结构感，最后跑一遍 `examples/` 里的示例；坐标系和策略接口看[编程进阶](team/ProgramingAdvanced.md)。

**策略 / 技能开发**：从[架构总览](software/architecture.md)确认改动属于哪一层，再读[策略与运行时](software/modules/strategy.md)和[技能层](software/modules/skills.md)；涉及视觉或 MLP 时补[视觉与定位](software/modules/perception.md)、[MLP 高层策略](software/modules/mlp.md)；提交前按[测试与验收](software/testing.md)验证。

**比赛维护**：先看[调试与排障](software/debugging.md)的症状对照表，再看[运维与发布](software/operations.md)的现场清单和[版本记录](software/changelog.md)确认现场版本；近期改动可查[2026 年 9–10 月工作日志](team/log/2026-10-19_Software与模拟器工作日志.md)。

## 关于本站

本站源码在 [SoccerVisonWiki](https://github.com/RoboCupXelerators/SoccerVisonWiki) 仓库的 `docs/` 目录，使用 MkDocs Material 构建，由 GitHub Actions 发布到 GitHub Pages。内容以 `main` 分支为准；涉及具体参数、协议或行为时，以 Software 仓库当前代码和真机实测为准。
