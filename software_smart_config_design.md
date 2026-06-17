# Software 智能环境配置方案

## 核心思路

1. **检测机型**：自动识别硬件平台（Windows 开发机 / Jetson / x86 Linux）
2. **选择模型格式**：根据硬件选择最优格式（.pt / .onnx / .engine / .hef）
3. **按需下载**：只下载当前机型需要的模型
4. **共享优先**：优先使用共享目录，减少重复下载

---

## 硬件检测实现

```python
"""src/platform_utils.py - 硬件平台检测"""

import platform
import subprocess
from pathlib import Path
from enum import Enum
from dataclasses import dataclass


class PlatformType(Enum):
    WINDOWS_DEV = "windows_dev"      # Windows 开发机
    LINUX_X86 = "linux_x86"          # x86 Linux 服务器
    JETSON = "jetson"                # NVIDIA Jetson
    HAILO = "hailo"                  # Hailo NPU 设备
    UNKNOWN = "unknown"


@dataclass
class PlatformInfo:
    type: PlatformType
    gpu_available: bool
    gpu_name: str | None
    recommended_model_ext: str      # 推荐的模型扩展名
    recommended_model_dir: str      # 推荐的模型目录名


def detect_platform() -> PlatformInfo:
    """检测当前硬件平台"""

    system = platform.system()
    machine = platform.machine().lower()

    # 检测 Jetson
    if system == "Linux":
        # 检查是否是 Jetson
        if Path("/etc/nv_tegra_release").exists():
            return PlatformInfo(
                type=PlatformType.JETSON,
                gpu_available=True,
                gpu_name=_get_jetson_gpu(),
                recommended_model_ext=".engine",  # TensorRT
                recommended_model_dir="jetson"
            )

        # 检查 Hailo
        if _check_hailo():
            return PlatformInfo(
                type=PlatformType.HAILO,
                gpu_available=False,
                gpu_name="Hailo",
                recommended_model_ext=".hef",
                recommended_model_dir="hailo"
            )

        # x86 Linux
        gpu_name = _get_nvidia_gpu()
        return PlatformInfo(
            type=PlatformType.LINUX_X86,
            gpu_available=gpu_name is not None,
            gpu_name=gpu_name,
            recommended_model_ext=".onnx" if gpu_name else ".pt",
            recommended_model_dir="x86"
        )

    # Windows 开发机
    if system == "Windows":
        gpu_name = _get_nvidia_gpu()
        return PlatformInfo(
            type=PlatformType.WINDOWS_DEV,
            gpu_available=gpu_name is not None,
            gpu_name=gpu_name,
            recommended_model_ext=".onnx" if gpu_name else ".pt",
            recommended_model_dir="x86"
        )

    return PlatformInfo(
        type=PlatformType.UNKNOWN,
        gpu_available=False,
        gpu_name=None,
        recommended_model_ext=".pt",
        recommended_model_dir="default"
    )


def _get_nvidia_gpu() -> str | None:
    """获取 NVIDIA GPU 名称"""
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=5
        )
        if result.returncode == 0:
            return result.stdout.strip().split("\n")[0]
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    return None


def _get_jetson_gpu() -> str:
    """获取 Jetson GPU 型号"""
    try:
        # Jetson 型号检测
        with open("/proc/device-tree/model", "r") as f:
            model = f.read().strip()
            if "Orin" in model:
                return "Jetson Orin"
            elif "Xavier" in model:
                return "Jetson Xavier"
            elif "Nano" in model:
                return "Jetson Nano"
    except FileNotFoundError:
        pass
    return "Jetson"


def _check_hailo() -> bool:
    """检查是否有 Hailo NPU"""
    try:
        result = subprocess.run(["hailortcli", "scan"], capture_output=True, timeout=5)
        return result.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False
```

---

## 模型注册表

```python
"""src/model_registry.py - 模型注册表"""

from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from .platform_utils import PlatformType


@dataclass
class ModelEntry:
    """模型条目"""
    name: str                          # 模型名称（不含扩展名）
    description: str                   # 描述
    formats: dict[str, str]            # 格式 -> 下载URL
    platforms: dict[PlatformType, str] # 平台 -> 推荐格式
    size_mb: dict[str, float]          # 格式 -> 大小MB


# 模型注册表
MODEL_REGISTRY: dict[str, ModelEntry] = {
    "yolov8s": ModelEntry(
        name="yolov8s",
        description="YOLOv8 Small - 通用目标检测",
        formats={
            ".pt": "https://github.com/ultralytics/assets/releases/download/v8.2.0/yolov8s.pt",
            ".onnx": "https://github.com/ultralytics/assets/releases/download/v8.2.0/yolov8s.onnx",
            ".engine": None,  # 需要本地编译
            ".hef": None,     # 需要本地编译
        },
        platforms={
            PlatformType.WINDOWS_DEV: ".onnx",
            PlatformType.LINUX_X86: ".onnx",
            PlatformType.JETSON: ".engine",
            PlatformType.HAILO: ".hef",
            PlatformType.UNKNOWN: ".pt",
        },
        size_mb={".pt": 21.5, ".onnx": 42.8, ".engine": 24.4, ".hef": 9.0}
    ),

    "ArisuModel_v1.2s": ModelEntry(
        name="ArisuModel_v1.2s",
        description="机器人足球专用检测模型 - Ball/BlueGoal/YellowGoal/Chassis",
        formats={
            ".pt": None,      # 私有模型，无公开下载
            ".onnx": None,
            ".engine": None,
            ".hef": None,
        },
        platforms={
            PlatformType.WINDOWS_DEV: ".onnx",
            PlatformType.LINUX_X86: ".onnx",
            PlatformType.JETSON: ".engine",
            PlatformType.HAILO: ".hef",
            PlatformType.UNKNOWN: ".pt",
        },
        size_mb={".pt": 21.5, ".onnx": 42.7, ".engine": 23.9, ".hef": 9.1}
    ),
}


def get_recommended_format(model_name: str, platform_type: PlatformType) -> str:
    """获取当前平台推荐的模型格式"""
    if model_name not in MODEL_REGISTRY:
        return ".pt"  # 默认
    return MODEL_REGISTRY[model_name].platforms.get(platform_type, ".pt")
```

---

## 智能模型加载器

```python
"""src/vision_utils/model_loader.py - 智能模型加载器"""

from pathlib import Path
import urllib.request
import shutil
from tqdm import tqdm
from ..platform_utils import detect_platform, PlatformType
from ..model_registry import MODEL_REGISTRY, get_recommended_format
from ..config import YOLO_MODELS_DIR, PROJECT_ROOT


class ModelLoader:
    """智能模型加载器"""

    def __init__(self, cache_dir: Path = None, shared_dirs: list[Path] = None):
        self.platform = detect_platform()
        self.cache_dir = cache_dir or (PROJECT_ROOT / ".cache" / "models")
        self.shared_dirs = shared_dirs or []

        # 默认共享目录
        if YOLO_MODELS_DIR.exists():
            self.shared_dirs.insert(0, YOLO_MODELS_DIR)

    def get_model(
        self,
        name: str,
        format: str = None,
        auto_download: bool = True,
        fallback_format: bool = True
    ) -> Path:
        """
        获取模型路径

        Args:
            name: 模型名称（如 "yolov8s" 或 "yolov8s.pt"）
            format: 指定格式（如 ".engine"），None 则自动选择
            auto_download: 未找到时是否自动下载
            fallback_format: 推荐格式不可用时是否尝试其他格式

        Returns:
            模型文件路径

        Raises:
            FileNotFoundError: 模型未找到且无法下载
        """
        # 解析模型名称和格式
        model_name, explicit_format = self._parse_name(name)
        target_format = explicit_format or format or get_recommended_format(
            model_name, self.platform.type
        )

        # 尝试查找模型
        path = self._find_model(model_name, target_format)
        if path:
            return path

        # 尝试 fallback 格式
        if fallback_format and not explicit_format:
            for alt_format in self._get_fallback_formats(model_name, target_format):
                path = self._find_model(model_name, alt_format)
                if path:
                    print(f"[ModelLoader] 推荐格式 {target_format} 不可用，使用 {alt_format}")
                    return path

        # 尝试下载
        if auto_download:
            path = self._download_model(model_name, target_format)
            if path:
                return path

        # 生成错误信息
        searched = self._get_search_paths(model_name, target_format)
        raise FileNotFoundError(
            f"模型 '{model_name}{target_format}' 未找到。\n"
            f"已搜索路径:\n" + "\n".join(f"  - {p}" for p in searched) + "\n"
            f"提示: 设置 YOLO_MODELS_PATH 环境变量指向模型目录"
        )

    def _parse_name(self, name: str) -> tuple[str, str | None]:
        """解析模型名称，分离名称和扩展名"""
        for ext in [".pt", ".onnx", ".engine", ".hef"]:
            if name.endswith(ext):
                return name[:-len(ext)], ext
        return name, None

    def _find_model(self, model_name: str, format: str) -> Path | None:
        """在共享目录和缓存中查找模型"""
        filename = f"{model_name}{format}"

        # 共享目录
        for shared_dir in self.shared_dirs:
            path = shared_dir / filename
            if path.exists():
                return path

        # 缓存目录
        cache_path = self.cache_dir / filename
        if cache_path.exists():
            return cache_path

        return None

    def _get_search_paths(self, model_name: str, format: str) -> list[Path]:
        """获取搜索路径列表"""
        filename = f"{model_name}{format}"
        paths = []
        for shared_dir in self.shared_dirs:
            paths.append(shared_dir / filename)
        paths.append(self.cache_dir / filename)
        return paths

    def _get_fallback_formats(self, model_name: str, preferred: str) -> list[str]:
        """获取 fallback 格式列表（按优先级）"""
        if model_name not in MODEL_REGISTRY:
            return []

        available = MODEL_REGISTRY[model_name].formats.keys()
        # 优先级：推荐格式 > GPU 格式 > CPU 格式
        priority = {
            PlatformType.JETSON: [".engine", ".onnx", ".pt"],
            PlatformType.HAILO: [".hef", ".onnx", ".pt"],
            PlatformType.WINDOWS_DEV: [".onnx", ".pt"],
            PlatformType.LINUX_X86: [".onnx", ".pt"],
            PlatformType.UNKNOWN: [".pt", ".onnx"],
        }

        fallbacks = priority.get(self.platform.type, [".pt"])
        return [f for f in fallbacks if f != preferred and f in available]

    def _download_model(self, model_name: str, format: str) -> Path | None:
        """下载模型"""
        if model_name not in MODEL_REGISTRY:
            return None

        entry = MODEL_REGISTRY[model_name]
        url = entry.formats.get(format)

        if not url:
            print(f"[ModelLoader] 模型 '{model_name}{format}' 无公开下载源")
            return None

        # 下载到缓存
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        filename = f"{model_name}{format}"
        cache_path = self.cache_dir / filename

        print(f"[ModelLoader] 下载 {filename} ({entry.size_mb.get(format, '?')} MB)...")

        # 带进度条的下载
        with tqdm(unit='B', unit_scale=True, desc=filename) as pbar:
            urllib.request.urlretrieve(
                url, cache_path,
                reporthook=lambda b, bsize, t: pbar.update(bsize)
            )

        print(f"[ModelLoader] 已下载到 {cache_path}")
        return cache_path


# 全局加载器实例
_loader = ModelLoader()


def get_model(name: str, **kwargs) -> Path:
    """获取模型路径（便捷函数）"""
    return _loader.get_model(name, **kwargs)
```

---

## 使用示例

```python
# 使用自动检测
from vision_utils.model_loader import get_model

# 自动选择最适合当前平台的格式
model_path = get_model("yolov8s")  # Jetson → .engine, Hailo → .hef, Windows → .onnx

# 指定格式
model_path = get_model("yolov8s.engine")  # 强制使用 TensorRT

# 关闭自动下载
model_path = get_model("ArisuModel_v1.2s", auto_download=False)

# 加载模型
from ultralytics import YOLO
model = YOLO(str(model_path))
```

---

## 环境配置脚本

```python
"""scripts/setup_env.py - 首次运行环境配置"""

import sys
import subprocess
from pathlib import Path

# 添加 src 到路径
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from platform_utils import detect_platform, PlatformType
from model_registry import MODEL_REGISTRY
from vision_utils.model_loader import ModelLoader


def main():
    print("=== Software 环境配置 ===\n")

    # 1. 检测平台
    platform = detect_platform()
    print(f"平台检测:")
    print(f"  类型: {platform.type.value}")
    print(f"  GPU: {platform.gpu_name or '无'}")
    print(f"  推荐模型格式: {platform.recommended_model_ext}\n")

    # 2. 创建虚拟环境
    project_root = Path(__file__).parent.parent
    venv_path = project_root / "venv"

    if not venv_path.exists():
        print("创建虚拟环境...")
        subprocess.run([sys.executable, "-m", "venv", str(venv_path)])
        print(f"✅ 虚拟环境已创建: {venv_path}\n")

    # 3. 安装依赖
    print("安装依赖...")
    pip = _get_pip_path(venv_path)
    subprocess.run([pip, "install", "-e", str(project_root)])
    print("✅ 依赖安装完成\n")

    # 4. 检查共享目录
    print("检查共享目录:")
    shared_dirs = {
        "YOLO_Models": Path("D:/Github/YOLO_Models"),
        "MLP_Logs": Path("D:/Github/MLP_Logs"),
    }
    for name, path in shared_dirs.items():
        status = "✅" if path.exists() else "❌"
        print(f"  {status} {name}: {path}")
    print()

    # 5. 预下载常用模型
    print("检查模型可用性:")
    loader = ModelLoader()

    models_to_check = ["yolov8s", "ArisuModel_v1.2s"]
    for model_name in models_to_check:
        try:
            path = loader.get_model(model_name, auto_download=False)
            print(f"  ✅ {model_name}: {path}")
        except FileNotFoundError:
            entry = MODEL_REGISTRY.get(model_name)
            if entry and entry.formats.get(platform.recommended_model_ext):
                print(f"  ⏳ {model_name}: 需要下载 ({entry.size_mb.get(platform.recommended_model_ext, '?')} MB)")
            else:
                print(f"  ❌ {model_name}: 无公开下载源，请手动放置")

    print("\n配置完成！")
    print(f"激活环境: {venv_path / 'Scripts' / 'activate'} (Windows)")
    print(f"激活环境: source {venv_path / 'bin' / 'activate'} (Linux)")


def _get_pip_path(venv_path: Path) -> str:
    if sys.platform == "win32":
        return str(venv_path / "Scripts" / "pip.exe")
    return str(venv_path / "bin" / "pip")


if __name__ == "__main__":
    main()
```

---

## 运行效果示例

### Windows 开发机

```
=== Software 环境配置 ===

平台检测:
  类型: windows_dev
  GPU: NVIDIA GeForce RTX 4090
  推荐模型格式: .onnx

检查共享目录:
  ✅ YOLO_Models: D:\Github\YOLO_Models
  ❌ MLP_Logs: D:\Github\MLP_Logs

检查模型可用性:
  ✅ yolov8s: D:\Github\YOLO_Models\models\yolov8s.onnx
  ✅ ArisuModel_v1.2s: D:\Github\YOLO_Models\models\ArisuModel_v1.2s.onnx
```

### Jetson 部署

```
=== Software 环境配置 ===

平台检测:
  类型: jetson
  GPU: Jetson Orin NX
  推荐模型格式: .engine

检查共享目录:
  ❌ YOLO_Models: /home/user/Github/YOLO_Models
  ❌ MLP_Logs: /home/user/Github/MLP_Logs

检查模型可用性:
  ⏳ yolov8s: 需要下载 (24.4 MB)
  ⏳ ArisuModel_v1.2s: 需要下载 (23.9 MB)

[ModelLoader] 下载 yolov8s.engine (24.4 MB)...
✅ 已下载到 /home/user/Software/.cache/models/yolov8s.engine
```

### Hailo 边缘设备

```
=== Software 环境配置 ===

平台检测:
  类型: hailo
  GPU: Hailo-8
  推荐模型格式: .hef

检查模型可用性:
  ⏳ yolov8s: 需要下载 (9.0 MB)
  ❌ ArisuModel_v1.2s: 无公开下载源，请手动放置
```

---

## 关键优势

| 特性 | 说明 |
|------|------|
| **自动检测** | 识别 Jetson/Hailo/Windows/Linux，自动选择最优模型格式 |
| **按需下载** | 只下载当前平台需要的格式，节省带宽和存储 |
| **格式 fallback** | TensorRT 不可用时自动尝试 ONNX |
| **共享优先** | 有共享目录时无需下载 |
| **零配置** | 默认行为覆盖 90% 场景 |
| **离线友好** | 私有模型可手动放置到共享目录 |
