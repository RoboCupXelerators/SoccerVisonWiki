# 📝 Annotated Source

> This folder is a **per-file annotated copy** of the real-robot core path of `Software/src`. Read it together with the [Raspberry Pi 5 + IceLoong Architecture Overview](../software_rpi5_iceloong_architecture.md).
>
> **Guarantees**
> - **Comments and docstrings are in English**; annotations explain "why", not just "what".
> - Every file is **AST-identical to the source** (verified per file, docstrings excluded from the comparison) — **zero code changes**, safe to diff against the original.
> - Platform example: Raspberry Pi 5 + IceLoong motion controller. **Simulator (SIM/XV) and MLP branches are not covered**; no Wi-Fi passwords, internal addresses or other private values appear anywhere.

## 📂 Layout (mirrors `Software/src`)

```text
AnnotatedSource/src/
├── Strategy layer
│   ├── offence.py              # Attacker strategy (primary): 6-level priority chain + shot ladder
│   ├── defence.py              # Defender/goalkeeper strategy: 10-level priority chain + cover points
│   ├── Hyperion.py             # Single-robot shot-scoring entry (Uplane/Bow/Huck/Jump)
│   ├── atlas.py                # Continuous-scoring rewrite of Hyperion (hysteresis + phase machine)
│   ├── 20260831.py             # Beginner example strategy (teaching only, not primary)
│   └── BasicFuc.py             # Shared skills: LockBallSlip / ball-orbit turning / sideline shot
├── LunaPre/ (facade & assembly)
│   ├── __init__.py             # `import *` facade: lazy proxies, hardware init on first access
│   ├── runtime.py              # Assembly: SIM/IL backend select, fail-close permission gate, watchdog
│   ├── positions.py            # Semantic world: ball/goal/enemy/pose/Pos2Pos/prediction/restricted area
│   ├── referee.py              # Referee input: one-line PLAY/STOP protocol, fail-closed
│   ├── communication.py        # BLE 10-byte frame protocol (role + status + coordinates)
│   ├── strategy_tools.py       # Sentinel values / clamp / angle error / safe_stop
│   ├── position_recorder.py    # Positions recording wrapper (replay/debug)
│   └── motion/
│       ├── chassis.py          # Car/Peripherals/Key facade: omnidirectional mix + heading loop
│       ├── motion_backend.py   # Wheel clamp / slew / coupled saturation allocator (pure math)
│       ├── motion_recorder.py  # Motion recording (replay/debug)
│       └── recording_chassis.py# Recording wrapper (replay/debug)
├── vision_utils/
│   ├── __init__.py             # Backend registry: AI/HV/BB, auto-degrade without Hailo
│   ├── Vision.py               # Unified post-processing facade + UDP vision service entry
│   ├── PreProcess.py           # Camera management / exposure lock / calibration base class
│   ├── modern_calibration.py   # pixel2cm_v2 projection chain (pixel → cm)
│   ├── pose_calibration.py     # RANSAC projection correction (calibration, not localisation)
│   └── hybrid/                 # Hybrid vision toolkit (primary path on RPi5)
│       ├── profiles.py         # Perf profiles: rpi5 = Blob+Kalman only, YOLO off
│       ├── blob_tracker.py     # HSV blob ball tracking
│       ├── fusion.py           # YOLO + Blob + Kalman fusion core
│       ├── kalman.py           # Constant-velocity Kalman (R scaled by confidence)
│       ├── scheduler.py        # Adaptive frame distribution for low-compute boards
│       ├── yolo_detector.py    # Ultralytics/TensorRT wrapper
│       └── roi.py / types.py / perf.py  # ROI / data contracts / perf stats
└── utils/
    ├── IceLoongBits.py         # Serial protocol (commands 0x01-0x0C + 50Hz command thread + self-heal)
    └── ReasonBeacon.py         # Wi-Fi TCP team link (short connections)
```

## 🧭 Suggested reading order

1. `LunaPre/__init__.py` + `runtime.py` — where the objects used by strategies come from (lazy proxies + fail-close permission gate)
2. `vision_utils/Vision.py` — ball/goal/enemy from pixels to robot-frame cm
3. `LunaPre/positions.py` — vision data → strategy-usable semantics (Pos2Pos / ShootWindow / predictor)
4. `LunaPre/motion/chassis.py` + `motion_backend.py` — velocity commands → four wheel RPMs
5. `utils/IceLoongBits.py` — what the serial bytes actually look like, and the 50Hz decoupling
6. Strategy quartet: `offence` / `defence` / `BasicFuc` / `Hyperion` (or `atlas`)
7. Deep dives as needed: `hybrid/` (low-compute vision), `referee.py` / `communication.py` (comms)

## ⚠️ Remaining Chinese (intentional)

Six **runtime string literals** (error/log messages) are part of program behaviour and were left untouched:

| File:line | Content |
| --- | --- |
| `BasicFuc.py:60` | `ValueError("input_range 的两个端点不能相同")` |
| `utils/IceLoongBits.py:479,495,535,590` | pyserial-missing `RuntimeError` / serial-close log |
| `utils/ReasonBeacon.py:31` | IP log line |

Translating them would change code semantics; do it in the source repo first, then re-sync.

## 🚫 Not covered (and why)

| Excluded | Reason |
| `gameplan.py` | Unfinished draft (undefined names, not runnable) |
| `candidate_*.py` | Experimental candidate strategies |
| `control_panel.py` | 3000+ line debug tool, not on the match path |
| `LunaPre/sensor.py` | 102-line file; logic already explained in the architecture doc §3.2 |
| OTA (`ota_client.py` / `ota_updater.py`) | Maintenance tools, see `Software/docs/OTA_GUIDE.md` |
| `legacy` branch (ROS2, lidar drivers) | Not maintained on main |
