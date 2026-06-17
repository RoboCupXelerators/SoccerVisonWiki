# Software 架构健康分析

## 总体评估

| 维度 | 评分 | 说明 |
|------|------|------|
| **模块化** | 🟡 中等 | 核心模块清晰，但部分文件职责边界模糊 |
| **测试覆盖** | 🟢 良好 | 46 个测试文件，覆盖仿真/真实/策略/视觉 |
| **代码规范** | 🟡 中等 | 有规范文档，但历史代码风格不一致 |
| **依赖管理** | 🟡 中等 | 无 pyproject.toml，多平台依赖文件分散 |
| **文档** | 🟢 良好 | STRUCTURE.md + Wiki 文档完善 |

---

## 发现的问题

### 1. 顶层文件过多 ⚠️

**现状：** `src/` 下有 23 个 Python 文件，包括：
- 核心模块：`LunaPre.py`, `chassis.py`, `Vision.py`, `Sensor.py`
- 策略模块：`offence.py`, `defence.py`, `alpha.py`, `lambda_strategy.py`
- 测试脚本：`test.py`, `test2.py`, `test3.py`, `test_*.py`（应该在 tests/）
- 调试脚本：`debug_*.py`, `run_*.py`
- 临时脚本：`exec.py`

**问题：**
- 核心代码和测试/调试脚本混在一起
- `test.py`, `test2.py`, `test3.py` 命名不规范
- `exec.py` 注释说是"临时执行脚本"，不应该在 src/ 根目录

**建议：**
```
src/
├── core/              # 核心模块
│   ├── luna_pre.py    # (改名 LunaPre.py)
│   ├── chassis.py
│   ├── vision.py
│   └── sensor.py
├── strategy/          # 策略模块
│   ├── offence.py
│   ├── defence.py
│   ├── alpha.py
│   └── lambda.py
├── utils/             # 工具函数
│   └── basic_func.py  # (改名 BasicFuc.py)
└── tests/             # 测试（移到外层 tests/ 或保留）
```

---

### 2. 命名不一致 ⚠️

**现状：**
- `BasicFuc.py` → 应为 `basic_func.py` 或 `basic_functions.py`
- `LunaPre.py` → 大驼峰文件名（Python 推荐 snake_case）
- `Vision.py` → 大驼峰
- `Sensor.py` → 大驼峰
- `offence.py`, `defence.py` → snake_case（正确）

**问题：** 文件命名风格不一致，大驼峰不符合 Python PEP8

**建议：** 统一改为 snake_case（或保持现状但明确规范）

---

### 3. 多策略文件关系不清 ⚠️

**现状：**
- `offence.py` - 规则进攻策略
- `defence.py` - 防守策略
- `alpha.py` - 几何特征驱动策略（v5.1）
- `lambda_strategy.py` - Lambda 策略
- `teacher/` - Teacher 策略（独立目录）

**问题：**
- 不清楚哪个是主策略
- `alpha.py` 有 979 行，注释说是"实验沙盒"
- 策略之间的切换机制不明确

**建议：**
```
strategy/
├── base.py            # 策略基类
├── offence.py         # 进攻策略（规则基线）
├── defence.py         # 防守策略
├── alpha.py           # Alpha 策略（几何特征）
├── lambda.py          # Lambda 策略
└── selector.py        # 策略选择器（根据场景切换）
```

---

### 4. 依赖管理缺失 pyproject.toml ⚠️

**现状：**
- `requirements.txt` - 通用依赖
- `requirements_hailo.txt` - Hailo 专用
- `requirements_jetson.txt` - Jetson 专用
- 无 `pyproject.toml` 或 `setup.py`

**问题：**
- 无法 `pip install -e .` 安装项目本身
- 无法声明项目元数据（版本、作者等）
- 多平台依赖管理不清晰

**建议：** 创建 `pyproject.toml`
```toml
[project]
name = "xelerator-soccer"
version = "1.0.0"

[project.dependencies]
loguru = "*"
opencv-python = "*"
pyserial = "*"
# ...

[project.optional-dependencies]
hailo = ["hailo-sdk", "..."]
jetson = ["jetson-utils", "..."]

# 或使用环境标记
[project.dependencies]
opencv-python = [
  {version = "*", markers = "platform_machine != 'aarch64'"},
  {version = "4.8.0", markers = "platform_machine == 'aarch64'"},
]
```

---

### 5. LunaPre.py 体积过大 ⚠️

**现状：** `LunaPre.py` 有 1500+ 行，包含：
- 坐标计算（Positions）
- 通信（Communication）
- 初始化（runtime init）
- 运动控制封装
- 大量全局变量

**问题：**
- 单文件职责过多
- 难以维护和测试
- 全局状态管理不清晰

**建议拆分：**
```
src/core/
├── positions.py       # 坐标计算
├── communication.py   # 通信
├── runtime.py         # 运行时初始化
├── motion.py          # 运动控制封装
└── luna_pre.py        # 门面模块，聚合导入
```

---

### 6. debug/test 脚本散落 ⚠️

**现状：**
- `src/debug_ball_distance.py`
- `src/debug_teacher.py`
- `src/run_alpha_vs_lambda.py`
- `src/test.py`, `test2.py`, `test3.py`
- `src/tests/` 下有 46 个测试文件

**问题：** debug/test 脚本应该在 scripts/ 或 tests/，不应在 src/

**建议：**
```
Software/
├── src/               # 纯源代码（无 test/debug）
├── tests/             # 所有测试
│   ├── unit/
│   ├── integration/
│   └── smoke/
├── scripts/           # 工具脚本
│   ├── debug/
│   └── run/
```

---

## 优先级建议

### P0 - 立即处理

| 问题 | 操作 |
|------|------|
| debug/test 脚本散落 | 移动到 scripts/ 或 tests/ |
| test.py/test2.py/test3.py | 删除或重命名 |

### P1 - 短期处理

| 问题 | 操作 |
|------|------|
| 无 pyproject.toml | 创建，声明项目元数据 |
| LunaPre.py 过大 | 拆分为多个模块 |
| 命名不一致 | 制定规范，逐步统一 |

### P2 - 长期优化

| 问题 | 操作 |
|------|------|
| 顶层文件过多 | 按模块分类（core/strategy/utils） |
| 多策略关系不清 | 设计策略基类 + 选择器 |
| 依赖多平台管理 | 用 pyproject.toml optional-deps |

---

## 建议的目标结构

```
Software/
├── pyproject.toml           # 项目配置
├── pytest.ini               # 测试配置
├── .gitignore
│
├── src/
│   ├── core/                # 核心模块
│   │   ├── positions.py     # 坐标计算
│   │   ├── motion.py        # 运动控制
│   │   ├── vision.py        # 视觉处理
│   │   ├── sensor.py        # 传感器
│   │   └── communication.py # 通信
│   │   └── runtime.py       # 运行时初始化
│   │   └── luna_pre.py      # 门面模块
│   │
│   ├── strategy/            # 策略模块
│   │   ├── base.py          # 策略基类
│   │   ├── offence.py       # 进攻
│   │   ├── defence.py       # 防守
│   │   ├── alpha.py         # Alpha
│   │   └── lambda.py        # Lambda
│   │
│   ├── utils/               # 工具函数
│   │   ├── basic_func.py
│   │   └── helpers.py
│   │
│   ├── mlp/                 # MLP 推理（已存在）
│   ├── vision_utils/        # 视觉工具（已存在）
│   └── teacher/             # Teacher（已存在）
│   │
│   └── dashboard.py         # 控制面板
│   └── control_panel.py
│
├── tests/                   # 所有测试
│   ├── unit/
│   ├── integration/
│   ├── smoke/
│   └── sim/
│
├── scripts/                 # 工具脚本
│   ├── debug/
│   ├── setup/
│   └── run/
│
├── docs/
├── web/
└── packages/
```

---

## 总结

**主要问题：**
1. src/ 根目录文件过多、职责不清
2. LunaPre.py 单文件过大（1500+ 行）
3. 缺少 pyproject.toml 项目配置
4. 策略模块关系不清晰

**建议优先处理：**
1. 移动 debug/test 脚本到正确位置
2. 创建 pyproject.toml
3. 拆分 LunaPre.py

这样可以让项目更清晰，便于新人理解和维护。