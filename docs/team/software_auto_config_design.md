# Software 项目自动环境配置方案

## 设计目标

1. **仓库轻量**：大文件不入库，clone 快
2. **零配置**：首次运行自动检测和配置
3. **离线友好**：已下载的资源可离线使用
4. **多机器适配**：不同机器自动适配路径

---

## 目录结构设计

```
Software/
├── .gitignore                    # 忽略大文件和 venv
├── pyproject.toml                # 依赖声明
├── scripts/
│   └── setup_env.py              # 首次运行脚本（可选）
├── src/
│   ├── config.py                 # 路径配置（自动检测）
│   └── vision_utils/
│       └── model_loader.py       # 模型加载器（自动 fallback）
└── .env.example                  # 环境变量模板（可选）
```

---

## 核心实现

### 1. config.py - 自动路径检测

```python
"""路径配置 - 自动检测共享目录"""

from pathlib import Path
import os

# 项目根目录
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# 共享目录候选路径（按优先级）
SHARED_ROOTS = [
    Path("D:/Github"),           # Windows 开发机
    Path("/home/user/Github"),   # Linux 开发机
    Path("/root/Github"),        # Linux 服务器
    PROJECT_ROOT.parent,         # 项目的父目录
]

def find_shared_dir(name: str) -> Path | None:
    """查找共享目录"""
    for root in SHARED_ROOTS:
        path = root / name
        if path.exists():
            return path
    return None

# YOLO 模型目录
YOLO_MODELS_DIR = (
    Path(os.environ.get("YOLO_MODELS_PATH", "")) or
    find_shared_dir("YOLO_Models/models") or
    PROJECT_ROOT / "models"  # fallback: 内嵌目录
)

# MLP 日志目录
MLP_LOGS_DIR = (
    Path(os.environ.get("MLP_LOGS_PATH", "")) or
    find_shared_dir("MLP_Logs") or
    PROJECT_ROOT / "logs"  # fallback: 项目内
)

# 数据集目录
DATASET_DIR = (
    Path(os.environ.get("DATASET_PATH", "")) or
    find_shared_dir("Dataset") or
    PROJECT_ROOT / "data"
)
```

### 2. model_loader.py - 自动下载 fallback

```python
"""模型加载器 - 自动检测、下载、缓存"""

from pathlib import Path
import urllib.request
from .config import YOLO_MODELS_DIR, PROJECT_ROOT

# 模型下载源
MODEL_SOURCES = {
    "yolov8s.pt": "https://github.com/ultralytics/assets/releases/download/v0.0.0/yolov8s.pt",
    "ArisuModel_v1.2s.pt": None,  # 私有模型，无公开下载源
}

def get_model_path(name: str, auto_download: bool = True) -> Path:
    """
    获取模型路径，按优先级查找：
    1. 环境变量指定路径
    2. 共享目录 (YOLO_Models)
    3. 项目内嵌目录 (models/)
    4. 自动下载到缓存目录
    """
    # 候选路径
    candidates = [
        YOLO_MODELS_DIR / name,           # 共享目录
        PROJECT_ROOT / "models" / name,   # 内嵌目录
        PROJECT_ROOT / ".cache" / name,   # 下载缓存
    ]

    for path in candidates:
        if path.exists():
            return path

    # 未找到，尝试下载
    if auto_download and name in MODEL_SOURCES and MODEL_SOURCES[name]:
        cache_path = PROJECT_ROOT / ".cache" / name
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        print(f"Downloading {name}...")
        urllib.request.urlretrieve(MODEL_SOURCES[name], cache_path)
        return cache_path

    raise FileNotFoundError(
        f"Model '{name}' not found.\n"
        f"Searched: {[str(p) for p in candidates]}\n"
        f"Set YOLO_MODELS_PATH env var or run: python scripts/setup_env.py"
    )
```

### 3. .gitignore - 忽略大文件

```gitignore
# 虚拟环境
venv/
venv*/
.venv/

# 模型文件（使用共享目录或下载）
models/*.pt
models/*.onnx
models/*.engine
models/*.hef
.cache/

# 日志和数据
logs/
Records/
*.log

# IDE
.idea/
.vscode/
__pycache__/
```

### 4. scripts/setup_env.py - 首次运行脚本（可选）

```python
"""首次运行环境配置脚本"""

import subprocess
import sys
from pathlib import Path

def main():
    project_root = Path(__file__).parent.parent

    print("=== Software 环境配置 ===")

    # 1. 创建虚拟环境
    venv_path = project_root / "venv"
    if not venv_path.exists():
        print("创建虚拟环境...")
        subprocess.run([sys.executable, "-m", "venv", str(venv_path)])

    # 2. 安装依赖
    print("安装依赖...")
    pip = str(venv_path / "Scripts" / "pip.exe") if sys.platform == "win32" else str(venv_path / "bin" / "pip")
    subprocess.run([pip, "install", "-e", str(project_root)])

    # 3. 检查共享目录
    print("\n检查共享目录...")
    shared_dirs = {
        "YOLO_Models": Path("D:/Github/YOLO_Models"),
        "MLP_Logs": Path("D:/Github/MLP_Logs"),
    }
    for name, path in shared_dirs.items():
        status = "✅" if path.exists() else "❌"
        print(f"  {status} {name}: {path}")

    # 4. 下载必要模型（可选）
    # ...

    print("\n配置完成！")
    print(f"激活环境: {venv_path / 'Scripts' / 'activate'}")

if __name__ == "__main__":
    main()
```

---

## 使用流程

### 开发机（有共享目录）

```bash
git clone https://github.com/xxx/Software.git
cd Software
python scripts/setup_env.py   # 可选，自动检测共享目录
python src/main.py            # 直接运行，自动找到模型
```

### 部署机器（无共享目录）

```bash
git clone https://github.com/xxx/Software.git
cd Software
python scripts/setup_env.py   # 自动创建 venv，下载模型
# 或设置环境变量
export YOLO_MODELS_PATH=/path/to/models
python src/main.py
```

### Jetson / 边缘设备

```bash
git clone --depth 1 https://github.com/xxx/Software.git
export YOLO_MODELS_PATH=/home/nvidia/models  # 预先放好模型
python src/main.py
```

---

## 关键设计点

1. **路径优先级**：环境变量 > 共享目录 > 内嵌目录 > 下载缓存
2. **零配置**：默认配置覆盖 90% 场景
3. **离线友好**：共享目录存在时无需网络
4. **仓库轻量**：大文件不入库，`.gitignore` 忽略
5. **多机器适配**：自动检测不同平台的路径

---

## 迁移步骤

1. 创建 `src/config.py` 路径配置
2. 创建 `src/vision_utils/model_loader.py` 模型加载器
3. 更新 `.gitignore` 忽略大文件
4. 删除 `Software/src/vision_utils/models/` 内嵌模型
5. 更新代码使用 `model_loader.get_model_path()` 替代硬编码路径
6. 创建 `scripts/setup_env.py` 首次运行脚本（可选）
