# ============================================================
# === FILE ROLE ===
# vision_utils package entry + detection backend registry: decides which
# detection backend this machine loads based on Settings.RoboInfo.Rec, and
# exposes the selected backend class as Detect_Method.
# === POSITION IN SYSTEM ===
# Imported jointly by Vision.py / PreProcess / the backend modules; it is the
# single entry point for "choosing the backend". Real-machine config is
# Bit="IL" + Rec="AI" (Hailo NPU) or "HV" (hybrid; the rpi5 tier is pure
# Blob); "XV/SY" are simulator-only.
# === BACKEND OVERVIEW ===
# AI=ArisuIntelligence (Hailo YOLO) / TI=TunaIntelligence /
# HV(=HYBRID)=HybridVision fusion / XV=XeleratorVision (simulator) /
# SY(=SIMYOLO)=LunaIntelligence (simulated YOLO) / BB(=BLOB)=BlobBased blob fallback.
# ============================================================
"""vision_utils package entry and explicit backend registry."""

from .merged_settings import Settings

# Logger ownership remains in ReasonData; legacy VisionDatas is intentionally
# not imported here because loading it must not change configuration state.
# On import failure (running standalone outside the main project), degrade to a
# standalone logger with NullHandler, staying silent only.
try:
    from ReasonData import logger as logger  # type: ignore
except Exception:  # pragma: no cover
    import logging

    logger = logging.getLogger(__name__)
    if not logger.handlers:
        logger.addHandler(logging.NullHandler())


class VisionBackendImportError(RuntimeError):
    """The configured vision backend could not be imported safely."""


class _OptionalBackendDependencyMissing(VisionBackendImportError):
    """A configured accelerator is absent and may use the Blob fallback."""


# Backend registry: Rec config string → (module name, class name). One physical
# backend can carry multiple aliases (e.g. HV/HYBRID) so strategy-side config
# can use short names.
_BACKENDS = {
    "AI": ("ArisuIntelligence", "ArisuIntelligence"),
    "TI": ("TunaIntelligence", "TunaIntelligence"),
    "HV": ("HybridVision", "HybridVision"),
    "HYBRID": ("HybridVision", "HybridVision"),
    "XV": ("XeleratorVision", "XeleratorVision"),
    "SY": ("LunaIntelligence", "SimYoloVision"),
    "SIMYOLO": ("LunaIntelligence", "SimYoloVision"),
}
# "Optional dependency" table: the AI backend depends on hailo_platform (usually
# absent on dev machines without a Hailo); missing that module is not fatal and
# degrades to BlobBased automatically; other import failures count as config errors.
_OPTIONAL_ACCELERATOR_MODULES = {"AI": frozenset({"hailo_platform"})}
# These config values always use the blob fallback backend (an empty string also counts as BB).
_BLOB_REQUESTS = {"", "BB", "BLOB", "BLOBBASED"}


# Safe import: distinguishes two failure classes — (1) missing optional accelerator
# module (raises _OptionalBackendDependencyMissing, allowing later degradation);
# (2) genuine source or config errors such as a missing module/class (wrapped as
# VisionBackendImportError with the original exception chain preserved). Goal:
# never let a backend load failure silently degrade into a hard-to-debug AttributeError.
def _safe_import(path: str, name: str, *, backend: str):
    """Load a backend without hiding source or configuration errors."""
    try:
        mod = __import__(path, fromlist=[name])
        return getattr(mod, name)
    except ModuleNotFoundError as exc:
        optional_modules = _OPTIONAL_ACCELERATOR_MODULES.get(backend, frozenset())
        if exc.name in optional_modules:
            raise _OptionalBackendDependencyMissing(
                f"{backend} requires optional module {exc.name!r}"
            ) from exc
        raise VisionBackendImportError(
            f"configured backend {backend} could not import {path}.{name}: {exc}"
        ) from exc
    except Exception as exc:
        raise VisionBackendImportError(
            f"configured backend {backend} could not import {path}.{name}: {exc}"
        ) from exc


# Blob fallback backend loading: BlobBased depends on no accelerator hardware, so it
# should always load in theory; if even it fails, raise (vision is completely unusable).
def _load_blob_backend():
    try:
        from .Blob import BlobBased
    except Exception as exc:
        raise VisionBackendImportError(f"Blob fallback is unavailable: {exc}") from exc
    return BlobBased


# ==========================================================
# _select_backend: the backend selection core.
# Order: BB-like request → direct blob; registry hit → try import; if it fails
# due to a missing optional accelerator module → log a warning and degrade to
# BlobBased (status.degraded=True, reason keeps the original error for
# diagnostics). The loader/blob_loader parameters exist only for test injection.
# ==========================================================
def _select_backend(requested: str, *, loader=None, blob_loader=None):
    """Return the selected backend and a status object suitable for diagnostics."""

    requested = str(requested or "").upper()
    loader = loader or _safe_import
    blob_loader = blob_loader or _load_blob_backend

    if requested in _BLOB_REQUESTS:
        backend = blob_loader()
        return backend, {
            "requested": requested or "BB",
            "active": backend.__name__,
            "degraded": False,
            "reason": None,
        }

    # Unknown Rec values raise instead of silently degrading: config mistakes must surface as early as possible.
    spec = _BACKENDS.get(requested)
    if spec is None:
        raise ValueError(
            f"Unsupported RoboInfo.Rec={requested!r}; use AI, TI, HV, XV, SY, or BB."
        )

    module_name, class_name = spec
    try:
        backend = loader(f"{_PKG}.{module_name}", class_name, backend=requested)
    # Missing optional accelerator hardware (e.g. no hailo_platform): degrade to BlobBased so
    # the robot "still moves", but degraded=True + reason surface it so the dashboard/logs
    # show why the degradation happened.
    except _OptionalBackendDependencyMissing as exc:
        backend = blob_loader()
        reason = str(exc)
        logger.warning(f"vision_utils: {reason}; using BlobBased fallback")
        return backend, {
            "requested": requested,
            "active": backend.__name__,
            "degraded": True,
            "reason": reason,
        }

    return backend, {
        "requested": requested,
        "active": backend.__name__,
        "degraded": False,
        "reason": None,
    }


# Prefer package name over module name so direct imports like
# `import src.vision_utils.__init__` still resolve sibling modules correctly.
# Rec is read from Settings.RoboInfo (real machine Bit="IL" + Rec="AI" or "HV";
# "XV/SY" are simulator-only). Importing this module performs one backend selection —
# after that, Detect_Method is the selected backend class and Vision.py inherits it directly.
_PKG = __package__ or __name__.rpartition('.')[0] or __name__
_REC = str(getattr(Settings.RoboInfo, "Rec", "")).upper()
Detect_Method, BACKEND_STATUS = _select_backend(_REC)


# Return a copy of the status: prevents callers from tampering with the global BACKEND_STATUS (e.g. erasing the degraded flag).
def get_backend_status() -> dict:
    """Return a copy so callers can expose backend degradation safely."""

    return dict(BACKEND_STATUS)

# PreProcess depends on cv2; make it optional so SIM/dev machines can import vision_utils.
# DATA_DIR (runtime data directory) comes from PreProcess; None on dev machines without cv2.
try:
    from .PreProcess import DATA_DIR
except Exception as e:  # pragma: no cover
    logger.warning(f"vision_utils: PreProcess unavailable (likely missing cv2): {e}")
    DATA_DIR = None

__version__ = '0.2.0'
# ReasonData 0.2.0(20250722A) Updated Preference instead QKjson


# Public export surface: backend class (Detect_Method), selection status, calibration data directory, and exception types.
__all__ = [
    'Settings', 'Detect_Method', 'BACKEND_STATUS', 'get_backend_status', 'DATA_DIR',
    'VisionBackendImportError',
]
