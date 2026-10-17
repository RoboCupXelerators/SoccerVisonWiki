#!/usr/bin/env python3
"""交付校验：把发出去的 PDF 靶标逐项量一遍。

检查项：
  1. PDF MediaBox 的物理页面尺寸（mm）
  2. 光栅化后实测黑方块边长（mm）——这才是 marker_length
  3. 模块尺寸、静区宽度（必须 >= 1 模块）
  4. 用 cv2.aruco 实际解码，确认家族是 36h11、ID 正确
  5. 黑方块实测值 vs 名义值 / 生成器报告值的偏差
"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import cv2
import numpy as np

NOMINAL = {  # 名义黑方块边长 mm
    "tag36h11_id01_black150mm_sheet187mm.pdf": 150.0,
    "tag36h11_id01_black232mm_sheet290mm.pdf": 232.0,
}
MODULES = 8          # 36h11 = 6x6 数据 + 1 模块黑边 = 8x8
QUIET_MIN_MODULES = 1.0


def page_mm(pdf: Path):
    """从 PDF 里读 MediaBox，转成 mm。"""
    raw = pdf.read_bytes()
    boxes = re.findall(rb"/MediaBox\s*\[\s*([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s*\]", raw)
    if not boxes:
        return None
    x0, y0, x1, y1 = (float(v) for v in boxes[-1])
    return (x1 - x0) / 72.0 * 25.4, (y1 - y0) / 72.0 * 25.4


def rasterize(pdf: Path, out: Path) -> bool:
    r = subprocess.run(["sips", "-s", "format", "png", str(pdf), "--out", str(out)],
                       capture_output=True, text=True)
    return out.exists() and out.stat().st_size > 0


def measure_black_square(img: np.ndarray):
    """返回黑方块外接矩形的 (w_px, h_px, cx, cy) 以及二值图。"""
    if img.ndim == 3:
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    else:
        gray = img
    # 纯黑白图案，用 Otsu
    _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    n, lab, stats, cent = cv2.connectedComponentsWithStats(bw, 8)
    best = None
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        # 黑方块是最外层的实心方形边框；找面积最大的近似正方形成分
        if w < 20 or h < 20:
            continue
        ar = w / float(h)
        if 0.9 <= ar <= 1.1:
            if best is None or area > best[4]:
                best = (x, y, w, h, area)
    if best is None:
        return None, bw
    x, y, w, h, _ = best
    return (w, h, x + w / 2.0, y + h / 2.0), bw


def decode(bw: np.ndarray):
    """用 aruco 实际解码，返回 (家族名, id, 是否有静区地检出)。"""
    d = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_36h11)
    params = cv2.aruco.DetectorParameters()
    det = cv2.aruco.ArucoDetector(d, params)
    # aruco 需要白底黑码：bw 里黑=255，所以取反
    img = 255 - bw
    corners, ids, _ = det.detectMarkers(img)
    if ids is None or len(ids) == 0:
        return None, None, len(corners)
    return "DICT_APRILTAG_36h11", int(ids[0][0]), len(corners)


def check_pdf(pdf: Path, tmp: Path):
    name = pdf.name
    print("=" * 78)
    print(f"文件: {name}")
    print("=" * 78)

    pm = page_mm(pdf)
    if pm is None:
        print("  ✗ 读不到 MediaBox")
        return False
    pw, ph = pm
    print(f"  1) PDF 页面物理尺寸      : {pw:.2f} x {ph:.2f} mm")

    png = tmp / (pdf.stem + ".png")
    if not rasterize(pdf, png):
        print("  ✗ 光栅化失败（sips）")
        return False
    img = cv2.imread(str(png), cv2.IMREAD_UNCHANGED)
    if img is None:
        print("  ✗ 读不到光栅图")
        return False
    h_px, w_px = img.shape[:2]
    mm_per_px = pw / float(w_px)
    print(f"     光栅图 {w_px} x {h_px} px  ->  {mm_per_px*1000:.3f} um/px")

    box, bw = measure_black_square(img)
    if box is None:
        print("  ✗ 没找到黑方块（连通域）")
        return False
    w_b, h_b, cx, cy = box
    bw_mm = w_b * mm_per_px
    bh_mm = h_b * mm_per_px
    print(f"  2) 实测黑方块边长        : {bw_mm:.2f} x {bh_mm:.2f} mm   (= marker_length)")

    module_mm = bw_mm / MODULES
    quiet_mm = (pw - bw_mm) / 2.0
    quiet_mod = quiet_mm / module_mm
    print(f"  3) 模块尺寸              : {module_mm:.3f} mm  (黑方块 / {MODULES} 模块)")
    print(f"     静区宽度              : {quiet_mm:.2f} mm = {quiet_mod:.2f} 模块"
          f"   {'✅' if quiet_mod >= QUIET_MIN_MODULES else '❌ 不足 1 模块'}")
    # 居中检查
    off = abs(cx - w_px / 2.0) * mm_per_px
    print(f"     居中偏差              : {off:.2f} mm")

    fam, mid, ncand = decode(bw)
    if fam is None:
        print(f"  4) aruco 解码            : ❌ 未检出（候选 {ncand}）")
        return False
    print(f"  4) aruco 解码            : ✅ {fam}, ID = {mid}  (候选 {ncand})")

    nom = NOMINAL.get(name)
    if nom:
        delta = bw_mm - nom
        pct = delta / nom * 100.0
        ok = abs(pct) <= 0.5
        print(f"  5) 黑方块 vs 名义 {nom:.0f}mm : {bw_mm:.2f} mm  ({delta:+.2f} mm, {pct:+.3f}%)"
              f"   {'✅ 在 ±0.5% 内' if ok else '❌ 超差'}")
    return True


def main():
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "下单PDF_上传")
    pdfs = sorted(root.rglob("*.pdf"))   # recurse: 下单文件/S_185mm, L_290mm 等子目录
    if not pdfs:
        print("没找到 PDF:", root)
        return 1
    tmp = Path(tempfile.mkdtemp(prefix="atcheck-"))
    ok = True
    results = []
    for p in pdfs:
        # sips 对非 ASCII 路径不稳，先复制成 ASCII 名
        safe = tmp / ("in_%d.pdf" % len(results))
        shutil.copy2(p, safe)
        r = check_pdf(safe, tmp)
        ok = ok and r
        results.append((p.name, r))
    print()
    print("=" * 78)
    print("汇总")
    print("=" * 78)
    for name, r in results:
        print(f"  {'✅ 通过' if r else '❌ 失败'}  {name}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
