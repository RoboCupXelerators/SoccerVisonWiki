# Navigate2 连续绕行修复与验证（2026-11-19）

本次修复针对机器人接近禁区时，路径规划继续请求同一方向、底盘保护却把
平移速度压为零，导致导航不再推进的问题。保持同步单周期接口，不添加后台
导航线程；策略仍需重复调用 `UPS.Navigate2(target, speed_gain)`。

## 已复现的原因

1. 原路径检查把整条连线固定分成 32 段，会漏掉擦过圆角的短距离穿越。
   当前本地配置下，从 `[77.3913858635595, 39.844288675372454, 0]` 到
   `[27.30332770056937, -34.028401194467534, 0]`，两个端点都安全，旧规划
   判断可走，但底盘前视会限速到零。定位不变后，下一周期重复同一决定。
2. 原底盘保护按一个比例缩小整个平移向量。位姿 `[0,65.9,0]`、请求场地
   速度 `(0.3,0.2,0)` 时，沿边界的 x 速度也从 0.3m/s 降到约 0.0022m/s；
   位姿 `[0,66,0]` 时完全归零。
3. 二级保护的恢复投影可能恰好在线上。原保护把恢复速度限制为“到投影点的
   距离 / 前视时间”，会在真正退出禁区前降入电机死区；即使解除该限速，
   普通到点控制的极小位移阈值也可能把线外浮点残差当成零位移。

## 当前行为

- `FieldGeometry.restricted_segment_intervals` 按直边、圆角交点分段，检查每段
  内部是否非法。规划、捷径选择、底盘前视共用此精确检查，不再依赖采样数。
- 对固定球门区使用通道节点、圆角外偏点和起终点切点构建可见图，计算完整
  绕行路线。同一目标保留剩余路线，以连续前视点跟随，不在每个绕行点停车。
- 目标、几何改变或当前路线不可达时重规划；1.5 秒内移动不足 1cm 也会触发
  重规划并记录实际进度、时间和阈值。
- 底盘只收紧朝禁区深入的速度分量，保留安全的切向速度。投影后的整段运动
  必须再次检查；交汇处无法得到安全滑动方向时，保守截短原指令。
- 导航净空限速按朝最近禁区靠近的方向分量加权，沿边及远离禁区不整体降速；
  最终目标误差控制速度幅值，前视点控制方向，避免在短圆弧节点反复减速。
- 已在禁区时，恢复投影定义退出方向，不再把速度渐近压到零。恢复平移下限
  同样适用于极小位置误差；整段运动不得加深违规超过 0.1cm 容差，也不得在
  已经脱困后重新进入禁区。
- `Navigate2` 直接复用 `Pos2Pos`，避免重复规划和丢失最终目标。仅最终安全
  目标的位置、朝向均到达才返回 `True`；非法请求目标仍按原语义投影到安全位置。
- 没有可行路线时停车、返回 `False`，原因是 `no_safe_route`，不会重新发送
  那条已知穿禁区的直线。`Pos2PosStop()` 同时清空路线缓存。

IDLE 中可以直接查看 `UPS.navigation._last_navigation`：包括请求目标、最终
安全目标、当前位姿、当前路径点、剩余路线和重规划原因；重规划也写入现有
运行档案的 `Navigation.route` 记录。

## 验证结果

最终相关范围 **155 passed**：导航路径、速度保护、禁区几何、底盘速度命令、
运动抑制、轮速限制旁路、PR31 历史回归及 Hyperion 策略。

新增连续验证使用真实 `Navigation`、PID、`Car` 和速度保护，将最终输出送入
内存运动模型；每周期 20ms，平移小于 0.01m/s 时按死区处理。

- 6 类起终点 × 两级保护 × 有/无定位扰动，共 **24 组连续控制案例**全部到达。
  包括原圆角卡点、两侧球门绕行、对角跨场、贴边及越界后恢复。
- 无扰动时对实际移动段做独立密集几何检查；扰动为每轴 ±0.05cm，相关断言
  允许最多 0.1cm 的保护带定位/数值误差，不把它等同于精确真实定位。
- 两级保护、直角/圆角几何分别用随机线段做密集对照，并检查线段反向一致性。
- 随机机体系速度经保护后的整条前视路径做密集检查，包含随机朝向；另验证
  0°、90°、180°、270° 朝向下切向速度与转向输出一致。

以上是源码回归和内存运动模型中的闭环行为；其后补做了下述 Unity 无头验收。
真实机器人尚未验收，实际制动、定位延迟、轮胎打滑和电机死区仍需现场验证。

## Unity 无头补充验收

2026-11-19，使用当前修复的 Software、真实 SIM UDP 接口和已有 Unity
df.0.1a 播放器构建运行 **8 组场景，8/8 通过**。共记录 966 个 Unity 原生
反馈包，最大最终误差 4.87cm，小于当前 5cm 到达容差。包含原圆角卡点、明确
仍在安全侧的圆角起点、两侧球门绕行、90°/180° 朝向、贴边和二级保护脱困。

Unity Editor 因本机缺少有效许可证不能启动，实际运行的是 2026-10-04 的
已有播放器构建，**不能视为当前 Unity 源码重新编译后的验收**。使用独立实例、
端口及数据目录，调试模式关闭自动裁判干预；未启用视觉定位，也未改动包内
机器人性能参数。结束后已经确认该验收实例退出。

结果、原始轨迹、校验值与版本限制见
[Unity 验收记录](../../../reports/navigation-unity-20261119/README.md)，
[JPEG 实际轨迹](../../../reports/navigation-unity-20261119/navigate2-unity-trajectories.jpeg)。

## 路径、平顺性与速度补充优化

随后以同一播放器构建、配置、起终点和机器人参数再次对比，最终仍为
**8/8通过**。两侧球门绕行路径约139cm缩短到126cm，用时约6.85s缩短到
5.71–5.73s，最大单周期平移指令转角约86°降到2.24°以内；二级保护绕行
用时5.98s降到4.40s，沿边前进3.70s降到2.77s。以上是本次实跑测量值。

极近圆角起步先横移建立0.5cm净空，以覆盖实际两轴响应不同步；这两组
路径增加约0.7–0.8cm，方向切换仍约56°，没有宣称所有起步都同样平顺。

最终792个实际Unity反馈包和7840个弦采样复核点未发现新增入侵；全部
最终速度归零，专用实例已退出。回归新增短路径/平顺性和按方向限速检查，
共155项通过。详见
[最终优化对比记录](../../../reports/navigation-unity-opt-20261119/README.md)及
[JPEG前后对比](../../../reports/navigation-unity-opt-20261119/navigate2-unity-comparison.jpeg)。

## 复现测试

在已安装项目依赖和 pytest 的 Python 环境中，从 Software 根目录运行。
LunaPre 导入会创建 SIM 运行时，以下使用临时配置、随机接收端口及独立发送
端口，不复用已有模拟器的控制端口。

```sh
mkdir -p /tmp/xel-navigation-verify/data
cp src/ReasonData/data/config.json /tmp/xel-navigation-verify/data/config.json
ROBOCUPX_BITS=SIM XEL_AUTO_TEAM_LINK=0 XEL_AUTO_VISION=0 ROBOCUPX_ENABLE_VISION=0 \
XEL_TRACE=0 XEL_UNITY_IP=127.0.0.1 XEL_CMD_PORT=59171 XEL_STATUS_PORT=0 \
XEL_RUNTIME_DATA_DIR=/tmp/xel-navigation-verify/data \
XEL_RUNTIME_LOG_DIR=/tmp/xel-navigation-verify/log \
python -m pytest -q \
  src/tests/test_navigation_continuous.py \
  src/tests/test_navigation_path.py \
  src/tests/test_navigation_velocity_guard.py \
  src/tests/test_restricted_area_geometry.py \
  src/tests/test_chassis_velocity_commands.py \
  src/tests/test_motion_inhibit.py \
  src/tests/test_motion_backend_wheel_bypass.py \
  src/tests/test_pr31_regressions.py \
  src/tests/test_hyperion_strategy.py
```
