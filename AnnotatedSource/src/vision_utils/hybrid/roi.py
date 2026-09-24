# =====================================================================================
# === FILE ROLE ===
#   ROI (region of interest) utilities: crop a small square around the ball's
#   approximate position so Blob tracking only runs HSV search on the small
#   patch, saving the compute of a full-frame scan - on a Raspberry Pi 5 this is
#   the make-or-break factor for keeping up.
# === POSITION IN SYSTEM ===
#   BlobTracker._rois holds a RoiState per camera; after YOLO detects a ball,
#   HybridVision.py calls BlobTracker.reset_roi() which uses grow_around_bbox to
#   generate a new ROI; when Blob loses the ball repeatedly, BlobTracker clears
#   the ROI itself and falls back to full-frame search.
# === KEY LOGIC ===
#   clamp_rect clamps any rectangle back inside the image bounds;
#   grow_around_bbox builds a square window scaled by roi_scale around the box
#   center (with an optional extra_px margin).
# =====================================================================================
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple


# Rectangle in (x, y, w, h) form.
Rect = Tuple[int, int, int, int]


# Clamp the rectangle inside [0,width]x[0,height] bounds; return None if the
# clipped result is empty (out of bounds).
def clamp_rect(rect: Rect, width: int, height: int) -> Optional[Rect]:
    x, y, w, h = rect
    x1 = max(0, min(width - 1, int(round(x))))
    y1 = max(0, min(height - 1, int(round(y))))
    x2 = max(0, min(width, int(round(x + w))))
    y2 = max(0, min(height, int(round(y + h))))
    if x2 <= x1 or y2 <= y1:
        return None
    return x1, y1, x2 - x1, y2 - y1


# Square ROI centered on the bbox center with side = max(w,h)*scale + 2*extra_px;
# a square is used because the ball can roll in any direction, so the window
# must not be directionally biased.
def grow_around_bbox(
    bbox_xyxy: tuple[int, int, int, int],
    frame_width: int,
    frame_height: int,
    scale: float,
    extra_px: float = 0.0,
) -> Rect:
    x1, y1, x2, y2 = bbox_xyxy
    cx = (float(x1) + float(x2)) * 0.5
    cy = (float(y1) + float(y2)) * 0.5
    bw = max(4.0, float(x2 - x1))
    bh = max(4.0, float(y2 - y1))
    size = max(bw, bh) * float(scale) + float(extra_px) * 2.0
    rect = (int(round(cx - size * 0.5)), int(round(cy - size * 0.5)), int(round(size)), int(round(size)))
    return clamp_rect(rect, frame_width, frame_height) or (0, 0, frame_width, frame_height)


# ROI state: current crop window + last hit time + consecutive lost frames
# (BlobTracker clears the ROI based on this).
@dataclass(slots=True)
class RoiState:
    rect: Optional[Rect] = None
    last_ts: float = 0.0
    lost_count: int = 0

    # Clear the ROI: the next track_frame falls back to full-frame search.
    def clear(self) -> None:
        self.rect = None
        self.last_ts = 0.0
        self.lost_count = 0
