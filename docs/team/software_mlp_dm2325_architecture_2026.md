# Software MLP V2 与 DM2325 架构变更记录

更新时间：2026-07-22  
Software 分支：`feat/adaptive-vision-budget`  
Software commit：[`f5349a1`](https://github.com/RoboCupXelerators/Software/commit/f5349a1)

## 为什么需要这次重构

2026-07-20 的 `e359215` 一次提交混入了 C 型板硬件报告、DM2325 主机驱动、LunaPre 适配、遥操作、Control Panel、独立 `imu_web`、MLP 历史代码和测试。提交边界与模块边界完全不一致，后续维护者很难判断文件应该属于 Software、训练仓库还是固件仓库。

这次变更不重写 Git 历史，而是在当前代码中建立清楚的运行边界，并删除已经有替代路径的重复实现。

## 当前仓库职责

| 仓库 | 负责内容 |
| --- | --- |
| `Software` | MLP 推理、LunaPre facade、硬件主机驱动、策略入口、唯一 Control Panel |
| `TreeDiagramDataset` | PPO 训练、奖励、Unity 训练环境封装、模型导出、评估和 ELO |
| `SoccerSimulatorForXels` | Unity 比赛状态、裁判、处罚、重摆和训练通信 |
| `C-type-Firmware` | STM32 固件源码、固件侧协议/状态机、build/flash 和板级硬件证据 |

依赖方向必须保持：训练仓库可以依赖 Software 的轻量模型包；Software 不依赖训练仓库；C 固件仓库不得依赖 Software 的 Python 代码。

## MLP V2 推理结构

- 唯一输入契约为 49 维 `FeatureSpec`，不再保留 V1/legacy observation。
- 唯一动作契约为完整多头 `ActionSpec`。
- 网络为共享角色条件化 MLP，主干 `256 -> 256`，SiLU + LayerNorm，每个动作头使用 128 维分支。
- `src/MLPStrategy.py` 是正式策略入口，控制周期为 30ms。
- 推理 bundle 包含权重、特征/动作契约、归一化参数、版本和契约哈希。
- `control_enabled=false` 时裁判门控优先，所有策略和人工控制输出归零。
- 训练、旧 teacher、行为克隆、checkpoint 和历史训练日志已从 Software 移除。

## DM2325 与 IMU 决策

### 唯一运行路径

```text
策略 / Control Panel
        -> LunaPre runtime
        -> DM2325Bits 主机驱动
        -> USB CDC
        -> C 型板固件
```

`src/utils/DM2325Bits.py` 只负责主机协议、串口事务、类型化状态和安全生命周期。策略不得直接导入它，网页展示也不得把 HTTP/SSE/HTML 逻辑塞回驱动。

### 为什么删除 imu_web

独立 `tools/imu_web` 并不是单纯的 IMU viewer。它同时实现了串口独占、Arm、Move、Stop、Disable、浏览器 deadman 和四轮遥测，和现有 Control Panel 重复。把它原样搬进 `C-type-Firmware` 会形成错误依赖：固件仓库反过来依赖 Software 的 Python 驱动。

最终处理：

- 删除独立 `imu_web` 和网页专用 JSON stream；
- 保留 `DM2325Bits.GetIMUState()` 类型化接口；
- 在 `/api/control/telemetry` 中增加可选 `imu` 字段；
- 在现有 Control Panel 同时显示电机和 IMU；
- 电机启用时只读取 IMU 缓存，不增加 CDC 事务，避免挤占 C 板 100ms watchdog；
- `--no-runtime` 现在是真正的硬门控，不会被控制页轮询偷偷初始化 LunaPre；
- 移动端控制页由三列改为单列，八列表格在自身区域滚动，不再造成整页横向溢出。

## C-type-Firmware 状态

本次没有修改 `C-type-Firmware`。该仓库由另一个 agent 同时维护，因此跨仓库迁移暂停。

当前工作区没有找到报告中提到的 STM32 `.c`、`.h`、`.ioc` 或 CMake 工程。现有 `cboard_imu`、four-motor 等报告只能作为历史证据，不能被描述为“固件源码已迁移”或“仓库可构建”。

待协调后再迁移的资料包括 C 板协议/状态机/安全、IMU 阶段报告、四电机硬件验收记录和只读 USB 诊断脚本。Software 中的 DM2325 主机驱动、底盘几何和 LunaPre 适配不迁移。

## 验收结果

- Software 全量测试：`127 passed, 2 skipped`。
- 两个 skip 是可选 PyTorch 模型环境测试，不是失败。
- Python compileall 通过。
- `git diff --check` 通过。
- Control Panel 在 1280px 和 390px 视口下无横向溢出，IMU 字段可见，无浏览器 console error。
- `--no-runtime` 页面轮询不再触发 LunaPre/Unity/摄像头 runtime 初始化。

## 后续维护规则

1. 不再增加第二套 DM2325 网页、串口 owner 或电机 deadman。
2. 不在 Software 中放 PPO 训练实现和训练产物。
3. 不在仓库根目录恢复 `LunaPre` 包装；正常代码只在 `src/LunaPre`。
4. 固件报告迁移前必须先恢复并验证可构建的 C 固件源码。
5. 任何跨仓库协议修改都要同时记录生产者、消费者、版本和兼容测试。

Software 仓库内的详细文件级说明见：
[`docs/DM2325_ARCHITECTURE.md`](https://github.com/RoboCupXelerators/Software/blob/feat/adaptive-vision-budget/docs/DM2325_ARCHITECTURE.md)。
