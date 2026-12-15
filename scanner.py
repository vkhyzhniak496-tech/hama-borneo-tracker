"""
Streamlined classic Computer Vision (OpenCV) reader for the Hama Borneo LCD.

Pipeline:
1. EXIF-aware load & resize.
2. LCD quadrilateral detection (Canny + Otsu) with perspective warp to 540x500,
   plus a trimmed/full-frame fallback for tightly cropped LCD images.
3. Illumination-invariant black-ink map `(local_bg - lum) / local_bg` with local
   upper-right Otsu thresholding (handles flash glare and shadows).
4. Hough divider-bar verification & fine rotation deskew.
5. Fixed-proportion ROIs, italic de-shear, vertical-projection digit segmentation,
   and soft-scoring 7-segment classification.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
import io
import math
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np
from PIL import Image, ImageOps

LCD_W = 540
LCD_H = 500

# Segment order: (a: top, b: top-right, c: bot-right, d: bot, e: bot-left, f: top-left, g: mid)
SEGMENT_TEMPLATES: List[Tuple[int, Tuple[int, int, int, int, int, int, int]]] = [
    (0, (1, 1, 1, 1, 1, 1, 0)),
    (1, (0, 1, 1, 0, 0, 0, 0)),
    (2, (1, 1, 0, 1, 1, 0, 1)),
    (3, (1, 1, 1, 1, 0, 0, 1)),
    (4, (0, 1, 1, 0, 0, 1, 1)),
    (5, (1, 0, 1, 1, 0, 1, 1)),
    (6, (1, 0, 1, 1, 1, 1, 1)),
    (6, (0, 0, 1, 1, 1, 1, 1)),
    (7, (1, 1, 1, 0, 0, 0, 0)),
    (7, (1, 1, 1, 0, 0, 1, 0)),  # hooked 7 (Hama Borneo)
    (8, (1, 1, 1, 1, 1, 1, 1)),
    (9, (1, 1, 1, 1, 0, 1, 1)),
    (9, (1, 1, 1, 0, 0, 1, 1)),
]

SEGMENT_ZONES = (
    (0.00, 0.18, 0.22, 0.78),  # a
    (0.14, 0.45, 0.72, 1.00),  # b
    (0.55, 0.86, 0.72, 1.00),  # c
    (0.82, 1.00, 0.22, 0.78),  # d
    (0.55, 0.86, 0.00, 0.28),  # e
    (0.14, 0.45, 0.00, 0.28),  # f
    (0.42, 0.58, 0.22, 0.78),  # g
)

TEMP_MIN_C, TEMP_MAX_C = -10.0, 60.0
HUM_MIN_PCT, HUM_MAX_PCT = 10, 99


@dataclass
class DigitPrediction:
    digit: Optional[int]
    confidence: float
    bbox: Tuple[int, int, int, int]
    segments: Tuple[float, ...] = field(default_factory=tuple)


@dataclass
class ScanResult:
    temperature: Optional[float]
    humidity: Optional[int]
    confidence: float
    warnings: List[str] = field(default_factory=list)
    details: Dict[str, object] = field(default_factory=dict)
    debug_image_b64: Optional[str] = None


def _load_bgr_image(image_bytes: bytes, max_dim: int = 1400) -> np.ndarray:
    with Image.open(io.BytesIO(image_bytes)) as pil_img:
        rgb = ImageOps.exif_transpose(pil_img).convert("RGB")
        bgr = cv2.cvtColor(np.array(rgb), cv2.COLOR_RGB2BGR)
    h, w = bgr.shape[:2]
    if max(h, w) > max_dim:
        scale = max_dim / float(max(h, w))
        bgr = cv2.resize(bgr, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    return bgr


def _extract_black_ink_map(bgr: np.ndarray, kernel_size: int = 33) -> np.ndarray:
    """Fractional local darkness `(bg - lum) / bg` in [0, 255] isolating black LCD strokes."""
    lab_l = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)[:, :, 0]
    lum = cv2.addWeighted(lab_l, 0.6, np.min(bgr, axis=2), 0.4, 0)
    lum = cv2.GaussianBlur(lum, (3, 3), 0)

    k = kernel_size | 1
    bg = cv2.morphologyEx(lum, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    bg = cv2.GaussianBlur(bg, (17, 17), 0).astype(np.float32)
    rel_dark = np.clip((bg - lum.astype(np.float32)) / np.maximum(bg, 20.0), 0.0, 1.0)
    return np.clip(rel_dark * 255.0, 0, 255).astype(np.uint8)


def _binarize_black_ink(
    ink_map: np.ndarray,
    otsu_scale: float = 1.0,
    upper_right_roi: Optional[Tuple[int, int, int, int]] = None,
) -> np.ndarray:
    """Otsu-threshold the black-ink map, with optional local Otsu inside the digit quadrant."""
    m = 8
    h, w = ink_map.shape
    otsu_val, _ = cv2.threshold(ink_map[m : h - m, m : w - m], 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    thr = int(max(22, min(220, otsu_val * otsu_scale)))
    _, mask = cv2.threshold(ink_map, thr, 255, cv2.THRESH_BINARY)

    if upper_right_roi is not None:
        x0, y0, x1, y1 = upper_right_roi
        if x1 - x0 >= 40 and y1 - y0 >= 40:
            patch = ink_map[y0:y1, x0:x1]
            l_otsu, _ = cv2.threshold(patch, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
            l_thr = int(max(20, min(220, l_otsu * otsu_scale)))
            _, mask[y0:y1, x0:x1] = cv2.threshold(patch, l_thr, 255, cv2.THRESH_BINARY)

    mask[:m, :] = mask[-m:, :] = mask[:, :m] = mask[:, -m:] = 0
    return mask


def _binarize_adaptive(gray: np.ndarray, c_val: int = 10) -> np.ndarray:
    proc = cv2.GaussianBlur(gray, (3, 3), 0)
    mask = cv2.adaptiveThreshold(proc, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 45, c_val)
    mask[:8, :] = mask[-8:, :] = mask[:, :8] = mask[:, -8:] = 0
    return mask


def _order_quad(pts: np.ndarray) -> np.ndarray:
    pts = pts.reshape(4, 2).astype(np.float32)
    s = pts.sum(axis=1)
    d = np.diff(pts, axis=1).reshape(-1)
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)], pts[np.argmax(s)], pts[np.argmax(d)]], dtype=np.float32)


def _warp_quad(bgr: np.ndarray, quad: np.ndarray) -> np.ndarray:
    dst = np.array([[0, 0], [LCD_W - 1, 0], [LCD_W - 1, LCD_H - 1], [0, LCD_H - 1]], dtype=np.float32)
    M = cv2.getPerspectiveTransform(_order_quad(quad), dst)
    return cv2.warpPerspective(bgr, M, (LCD_W, LCD_H), flags=cv2.INTER_CUBIC)


def _collect_lcd_candidates(bgr: np.ndarray) -> List[Tuple[str, np.ndarray]]:
    """Find the Hama Borneo LCD square via Canny/Otsu quads plus a cropped-frame fallback."""
    h, w = bgr.shape[:2]
    img_area = float(h * w)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    clahe = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(8, 8)).apply(gray)
    blurred = cv2.GaussianBlur(clahe, (5, 5), 0)

    med = float(np.median(blurred))
    canny = cv2.Canny(blurred, int(max(15, 0.55 * med)), int(min(240, 1.35 * med)))
    canny = cv2.morphologyEx(canny, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7)))
    canny_low = cv2.Canny(blurred, 25, 95)
    canny_low = cv2.morphologyEx(canny_low, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9)))
    _, otsu = cv2.threshold(blurred, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)

    found_quads: List[Tuple[str, np.ndarray, float]] = []
    for name, mask in (("quad_canny", canny), ("quad_canny_low", canny_low), ("quad_otsu", otsu)):
        contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        for cnt in sorted(contours, key=cv2.contourArea, reverse=True)[:14]:
            area = cv2.contourArea(cnt)
            # In a 9:16 photo framed in the middle third, the inner LCD is ~3.5-12% of image area
            if not (0.025 * img_area <= area <= 0.96 * img_area):
                continue
            peri = cv2.arcLength(cnt, True)
            quad = None
            for eps in (0.02, 0.035, 0.055):
                approx = cv2.approxPolyDP(cnt, eps * peri, True)
                if len(approx) == 4 and cv2.isContourConvex(approx):
                    quad = approx.reshape(4, 2).astype(np.float32)
                    break
            if quad is None:
                rect = cv2.minAreaRect(cnt)
                if area / max(rect[1][0] * rect[1][1], 1.0) >= 0.80:
                    quad = cv2.boxPoints(rect).astype(np.float32)
            if quad is None:
                continue

            ordered = _order_quad(quad)
            avg_w = 0.5 * (np.linalg.norm(ordered[1] - ordered[0]) + np.linalg.norm(ordered[2] - ordered[3]))
            avg_h = 0.5 * (np.linalg.norm(ordered[3] - ordered[0]) + np.linalg.norm(ordered[2] - ordered[1]))
            if avg_w < 50 or avg_h < 50 or not (0.62 <= avg_w / avg_h <= 1.75):
                continue
            if any(np.mean(np.linalg.norm(ordered - pq, axis=1)) < 0.03 * max(w, h) for _, pq, _ in found_quads):
                continue
            found_quads.append((name, ordered, area))

    candidates: List[Tuple[str, np.ndarray]] = []
    # Prioritize detected perspective quads (real phone photos); keep up to 5 so both outer bezel & inner LCD are tested
    for name, quad, area in sorted(found_quads, key=lambda t: t[2], reverse=True)[:5]:
        warped = _warp_quad(bgr, quad)
        candidates.append((name, warped))
        # Hama Borneo inner LCD sits at fixed [0.22..0.78] inside the square white bezel.
        # If this quad is large enough to be the outer bezel, also extract its inner LCD directly
        # (immune to flash glare blowing out the inner LCD's top-left border).
        if area >= 0.14 * img_area:
            ix0, ix1 = int(0.215 * LCD_W), int(0.785 * LCD_W)
            iy0, iy1 = int(0.215 * LCD_H), int(0.785 * LCD_H)
            inner = cv2.resize(warped[iy0:iy1, ix0:ix1], (LCD_W, LCD_H), interpolation=cv2.INTER_CUBIC)
            candidates.append((f"{name}_inner_lcd", inner))

    # Fallback for tightly cropped LCD images / screenshots
    cols = np.where(gray.mean(axis=0) < 205)[0]
    rows = np.where(gray.mean(axis=1) < 205)[0]
    if len(cols) >= int(0.45 * w) and len(rows) >= int(0.45 * h):
        cw, ch = int(cols[-1] - cols[0] + 1), int(rows[-1] - rows[0] + 1)
        if 0.70 <= cw / float(max(ch, 1)) <= 1.60 and (cw < w - 2 or ch < h - 2):
            crop = bgr[rows[0] : rows[-1] + 1, cols[0] : cols[-1] + 1]
            candidates.append(("trimmed_frame", cv2.resize(crop, (LCD_W, LCD_H), interpolation=cv2.INTER_CUBIC)))
    if 0.65 <= w / float(max(h, 1)) <= 1.65:
        candidates.append(("full_frame", cv2.resize(bgr, (LCD_W, LCD_H), interpolation=cv2.INTER_CUBIC)))

    return candidates or [("full_frame", cv2.resize(bgr, (LCD_W, LCD_H), interpolation=cv2.INTER_CUBIC))]


def _find_divider_line(mask: np.ndarray) -> Optional[Tuple[float, int, int, float, float]]:
    """Locate the mid-screen Hama Borneo divider bar -> (y_mid, x_left, x_right, angle_deg, span_ratio)."""
    h, w = mask.shape
    y0, y1 = int(0.34 * h), int(0.66 * h)
    band = mask[y0:y1, :]
    lines = cv2.HoughLinesP(band, 1, np.pi / 360.0, threshold=70, minLineLength=int(0.40 * w), maxLineGap=28)
    if lines is None:
        return None

    best = None
    best_len = 0.0
    for x1, ly1, x2, ly2 in lines.reshape(-1, 4):
        if x2 < x1:
            x1, ly1, x2, ly2 = x2, ly2, x1, ly1
        length = math.hypot(x2 - x1, ly2 - ly1)
        angle = math.degrees(math.atan2(ly2 - ly1, x2 - x1))
        if abs(angle) <= 16.0 and length > best_len:
            best_len = length
            best = (int(x1), int(ly1), int(x2), int(ly2), angle)

    if best is None or best_len < 0.42 * w:
        return None

    x1, ly1, x2, ly2, angle = best
    rad = math.radians(angle)
    ys, xs = np.where(band > 0)
    inliers = np.abs((xs - 0.5 * (x1 + x2)) * (-math.sin(rad)) + (ys - 0.5 * (ly1 + ly2)) * math.cos(rad)) <= 6.0
    ix, iy = xs[inliers], ys[inliers]
    if len(ix) >= int(0.40 * w):
        vx, vy, _, _ = cv2.fitLine(np.column_stack([ix, iy + y0]).astype(np.float32), cv2.DIST_L2, 0, 0.01, 0.01).reshape(-1)
        if vx < 0:
            vx, vy = -vx, -vy
        refined = math.degrees(math.atan2(float(vy), float(vx)))
        if abs(refined) <= 16.0:
            angle = refined
        xl, xr = int(np.percentile(ix, 1)), int(np.percentile(ix, 99))
        return (float(np.median(iy)) + y0, xl, xr, float(angle), float(xr - xl) / float(w))

    return (0.5 * (ly1 + ly2) + y0, x1, x2, float(angle), float(x2 - x1) / float(w))


def _deshear(mask: np.ndarray, shear: float = 0.12) -> np.ndarray:
    h, w = mask.shape
    M = np.array([[1.0, shear, -shear * h / 2.0], [0.0, 1.0, 0.0]], dtype=np.float32)
    return cv2.warpAffine(mask, M, (w, h), flags=cv2.INTER_LINEAR, borderValue=0)


def _segment_columns(
    band: np.ndarray, min_width: int, min_height: int
) -> List[Tuple[int, int, int, int]]:
    """Segment digits horizontally by column projection (keeps gapped 7-segment digits intact)."""
    binary = (band > 127).astype(np.uint8)
    active = binary.sum(axis=0) >= 2
    idx = np.where(active)[0]
    for a, b in zip(idx[:-1], idx[1:]):
        if b - a - 1 <= 2:
            active[a : b + 1] = True

    boxes: List[Tuple[int, int, int, int]] = []
    edges = np.diff(np.concatenate(([0], active.astype(np.int8), [0])))
    for start, end in zip(np.where(edges == 1)[0], np.where(edges == -1)[0]):
        bw = int(end - start)
        if bw < min_width:
            continue
        rows = np.where(binary[:, start:end].sum(axis=1) > 0)[0]
        if len(rows) == 0:
            continue
        y0, y1 = int(rows[0]), int(rows[-1])
        bh = y1 - y0 + 1
        if bh < min_height:
            continue

        # Split two touching digits at their central vertical-projection valley
        if bw > 0.92 * bh and bw >= 24:
            sub = binary[y0 : y1 + 1, start:end]
            split = int(0.32 * bw) + int(np.argmin(sub.sum(axis=0)[int(0.32 * bw) : int(0.68 * bw)]))
            for sx0, sx1 in ((0, split), (split + 1, bw)):
                part = sub[:, sx0:sx1]
                pr, pc = np.where(part.sum(axis=1) > 0)[0], np.where(part.sum(axis=0) > 0)[0]
                if len(pr) and len(pc) and (pr[-1] - pr[0] + 1) >= min_height and (pc[-1] - pc[0] + 1) >= min_width:
                    boxes.append((int(start + sx0 + pc[0]), int(y0 + pr[0]), int(pc[-1] - pc[0] + 1), int(pr[-1] - pr[0] + 1)))
        else:
            boxes.append((int(start), y0, bw, bh))
    return boxes


def _classify_7seg(digit_mask: np.ndarray) -> Tuple[Optional[int], float, Tuple[float, ...]]:
    """Soft-scoring 7-segment classifier returning (digit, confidence, segment_activations)."""
    binary = (digit_mask > 127).astype(np.uint8)
    ys, xs = np.where(binary > 0)
    if len(xs) < 12:
        return None, 0.0, ()

    crop = binary[int(ys.min()) : int(ys.max()) + 1, int(xs.min()) : int(xs.max()) + 1]
    h, w = crop.shape
    if h < 12 or w < 3:
        return None, 0.0, ()

    aspect = w / float(h)
    if aspect < 0.36:
        top_f, bot_f = float(crop[: h // 2, :].mean()), float(crop[h // 2 :, :].mean())
        if top_f > 0.25 and bot_f > 0.25:
            return 1, round(min(0.95, 0.65 + 0.3 * min(top_f, bot_f)), 3), (0.0, round(top_f, 2), round(bot_f, 2), 0.0, 0.0, 0.0, 0.0)
        return None, 0.0, ()
    if aspect > 0.98:
        return None, 0.0, ()

    std_w, std_h = 32, 56
    norm = (cv2.resize(crop * 255, (std_w, std_h), interpolation=cv2.INTER_AREA) > 95).astype(np.float32)
    raw = [
        float(norm[int(zy0 * std_h) : max(int(zy0 * std_h) + 1, int(zy1 * std_h)), int(zx0 * std_w) : max(int(zx0 * std_w) + 1, int(zx1 * std_w))].mean())
        for zy0, zy1, zx0, zx1 in SEGMENT_ZONES
    ]
    if max(raw) < 0.20:
        return None, 0.0, tuple(round(v, 2) for v in raw)

    vec = np.clip(np.array(raw, dtype=np.float32) / max(0.55, float(np.percentile(raw, 85))), 0.0, 1.0)
    best_per_digit: Dict[int, float] = {}
    for digit_val, tmpl in SEGMENT_TEMPLATES:
        dist = float(np.mean(np.abs(vec - np.array(tmpl, dtype=np.float32))))
        if digit_val not in best_per_digit or dist < best_per_digit[digit_val]:
            best_per_digit[digit_val] = dist

    ranked = sorted(best_per_digit.items(), key=lambda kv: kv[1])
    best_digit, best_dist = ranked[0]
    if best_dist > 0.34:
        return None, 0.0, tuple(round(float(v), 2) for v in vec)

    margin = max(0.0, ranked[1][1] - best_dist)
    conf = max(0.0, min(1.0, (1.0 - best_dist / 0.42) * 0.65 + min(margin / 0.16, 1.0) * 0.35))
    return best_digit, round(conf, 3), tuple(round(float(v), 2) for v in vec)


def _read_humidity(
    mask: np.ndarray, lcd_x0: float, lcd_w: float, y_top: float, h_scale: float
) -> Tuple[Optional[int], float, List[DigitPrediction], Tuple[int, int, int, int]]:
    h, w = mask.shape
    rx0, rx1 = max(0, int(lcd_x0 + 0.65 * lcd_w)), min(w, int(lcd_x0 + 0.905 * lcd_w))
    ry0, ry1 = max(0, int(y_top + 0.21 * h_scale)), min(h, int(y_top + 0.515 * h_scale))
    roi = (rx0, ry0, rx1 - rx0, ry1 - ry0)

    band = _deshear(mask[ry0:ry1, rx0:rx1], shear=0.12)
    exp_h = 0.22 * h_scale
    boxes = [
        b for b in _segment_columns(band, max(5, int(0.012 * lcd_w)), max(14, int(0.14 * h_scale)))
        if 0.55 * exp_h <= b[3] <= 1.50 * exp_h and not (b[0] + b[2] > (rx1 - rx0) - 2 and b[3] < 0.78 * exp_h)
    ][:2]

    preds = [
        DigitPrediction(d, c, (rx0 + bx, ry0 + by, bw, bh), segs)
        for bx, by, bw, bh in boxes
        for d, c, segs in [_classify_7seg(band[by : by + bh, bx : bx + bw])]
    ]
    valid = [p for p in preds if p.digit is not None]
    if len(valid) == 2:
        val = valid[0].digit * 10 + valid[1].digit
        if HUM_MIN_PCT <= val <= HUM_MAX_PCT:
            return val, round(min(valid[0].confidence, valid[1].confidence), 3), preds, roi
    return None, 0.0, preds, roi


def _read_temperature(
    mask: np.ndarray, lcd_x0: float, lcd_w: float, y_top: float, h_scale: float
) -> Tuple[Optional[float], float, List[DigitPrediction], Tuple[int, int, int, int]]:
    h, w = mask.shape
    rx0, rx1 = max(0, int(lcd_x0 + 0.56 * lcd_w)), min(w, int(lcd_x0 + 0.935 * lcd_w))
    ry0, ry1 = max(0, int(y_top + 0.66 * h_scale)), min(h, int(y_top + 0.975 * h_scale))
    roi = (rx0, ry0, rx1 - rx0, ry1 - ry0)

    int_x1 = min(w, int(lcd_x0 + 0.845 * lcd_w))
    int_band = _deshear(mask[ry0:ry1, rx0:int_x1], shear=0.12)
    exp_h = 0.22 * h_scale
    raw_boxes = _segment_columns(int_band, max(5, int(0.012 * lcd_w)), max(10, int(0.12 * h_scale)))

    is_negative = False
    cand_int: List[Tuple[int, int, int, int]] = []
    for bx, by, bw, bh in raw_boxes:
        if not cand_int and bh < 0.35 * exp_h and bw > 1.4 * bh and 0.25 * (ry1 - ry0) < by < 0.65 * (ry1 - ry0):
            is_negative = True
        elif 0.55 * exp_h <= bh <= 1.50 * exp_h:
            cand_int.append((bx, by, bw, bh))

    if len(cand_int) > 2:
        max_bh = max(b[3] for b in cand_int)
        cand_int = [b for b in cand_int if b[3] >= 0.78 * max_bh][:2]
    if not cand_int:
        return None, 0.0, [], roi

    preds = [
        DigitPrediction(d, c, (rx0 + bx, ry0 + by, bw, bh), segs)
        for bx, by, bw, bh in cand_int
        for d, c, segs in [_classify_7seg(int_band[by : by + bh, bx : bx + bw])]
    ]
    if any(p.digit is None for p in preds):
        return None, 0.0, preds, roi

    # Anchor smaller decimal digit to integer baseline & right edge (excludes '°C' above it)
    int_y_bot = max(by + bh for _, by, _, bh in cand_int)
    int_h_avg = float(np.mean([bh for _, _, _, bh in cand_int]))
    int_right = rx0 + max(bx + bw for bx, _, bw, _ in cand_int)

    dx0, dx1 = max(int_right + 4, int(lcd_x0 + 0.835 * lcd_w)), rx1
    dy0, dy1 = max(ry0, int(ry0 + int_y_bot - 0.72 * int_h_avg)), min(h, int(ry0 + int_y_bot + 0.08 * int_h_avg))
    dec_digit: Optional[int] = None
    if dx1 - dx0 >= 10 and dy1 - dy0 >= 14:
        dec_band = _deshear(mask[dy0:dy1, dx0:dx1], shear=0.08)
        dec_boxes = [
            b for b in _segment_columns(dec_band, max(4, int(0.010 * lcd_w)), max(12, int(0.42 * int_h_avg)))
            if 0.48 * int_h_avg <= b[3] <= 0.88 * int_h_avg
        ]
        if dec_boxes:
            bx, by, bw, bh = max(dec_boxes, key=lambda b: b[2] * b[3])
            d, c, segs = _classify_7seg(dec_band[by : by + bh, bx : bx + bw])
            preds.append(DigitPrediction(d, c, (dx0 + bx, dy0 + by, bw, bh), segs))
            dec_digit = d

    int_val = int("".join(str(p.digit) for p in preds[: len(cand_int)]))
    confs = [p.confidence for p in preds if p.digit is not None]
    temp_val = int_val + (dec_digit * 0.1 if dec_digit is not None else 0.0)
    conf = min(confs) * (1.0 if dec_digit is not None else 0.65)
    temp_val = round(-temp_val if is_negative else temp_val, 1)

    if TEMP_MIN_C <= temp_val <= TEMP_MAX_C:
        return temp_val, round(conf, 3), preds, roi
    return None, 0.0, preds, roi


def _render_debug_overlay(
    lcd_bgr: np.ndarray,
    divider: Optional[Tuple[float, int, int, float, float]],
    rois: List[Tuple[Tuple[int, int, int, int], Tuple[int, int, int]]],
    preds: List[DigitPrediction],
    temperature: Optional[float],
    humidity: Optional[int],
) -> str:
    vis = lcd_bgr.copy()
    if divider is not None:
        cv2.line(vis, (divider[1], int(divider[0])), (divider[2], int(divider[0])), (255, 160, 0), 2)
    for (rx, ry, rw, rh), color in rois:
        cv2.rectangle(vis, (rx, ry), (rx + rw, ry + rh), color, 1)
    for p in preds:
        bx, by, bw, bh = p.bbox
        color = (0, 200, 0) if p.digit is not None else (0, 0, 230)
        cv2.rectangle(vis, (bx, by), (bx + bw, by + bh), color, 2)
        cv2.putText(vis, "?" if p.digit is None else str(p.digit), (bx, max(14, by - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2, cv2.LINE_AA)

    banner = f"T={temperature if temperature is not None else '?'}C  RH={humidity if humidity is not None else '?'}%"
    cv2.rectangle(vis, (0, LCD_H - 26), (LCD_W, LCD_H), (25, 25, 25), -1)
    cv2.putText(vis, banner, (10, LCD_H - 7), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1, cv2.LINE_AA)
    ok, buf = cv2.imencode(".png", vis)
    return base64.b64encode(buf.tobytes()).decode("ascii") if ok else ""


def _evaluate_candidate(source_name: str, lcd_bgr: np.ndarray, debug: bool) -> Tuple[float, ScanResult]:
    ink_map = _extract_black_ink_map(lcd_bgr)
    divider = _find_divider_line(_binarize_black_ink(ink_map, otsu_scale=0.95))

    if divider is not None and abs(divider[3]) >= 0.4:
        M = cv2.getRotationMatrix2D((LCD_W / 2.0, LCD_H / 2.0), divider[3], 1.0)
        lcd_bgr = cv2.warpAffine(lcd_bgr, M, (LCD_W, LCD_H), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
        ink_map = _extract_black_ink_map(lcd_bgr)
        divider = _find_divider_line(_binarize_black_ink(ink_map, otsu_scale=0.95)) or divider

    if divider is not None:
        y_div, xl, xr, angle_deg, span_ratio = divider
        lcd_w = min(float(LCD_W), max(1.0, float(xr - xl)) / 0.92)
        lcd_x0 = max(0.0, min(float(LCD_W) - lcd_w, xl - 0.03 * lcd_w))
        h_scale = min(y_div, 0.463 * lcd_w)
        y_top = max(0.0, y_div - h_scale)
        # Favor full-resolution inner LCD crops (divider spans ~82-94% of width) over outer-bezel crops (~50%)
        div_bonus = 0.35 * min(1.0, span_ratio / 0.85)
    else:
        y_div, y_top, h_scale, lcd_x0, lcd_w, angle_deg, span_ratio, div_bonus = 0.50 * LCD_H, 0.0, 0.50 * LCD_H, 0.0, float(LCD_W), 0.0, 0.0, 0.0

    ur_roi = (max(8, int(lcd_x0 + 0.54 * lcd_w)), 8, min(LCD_W - 8, int(lcd_x0 + 0.96 * lcd_w)), max(28, int(y_div - 4)))
    gray = cv2.cvtColor(lcd_bgr, cv2.COLOR_BGR2GRAY)
    passes = (
        ("black_ink_local_1.0", _binarize_black_ink(ink_map, 1.0, ur_roi)),
        ("black_ink_local_0.8", _binarize_black_ink(ink_map, 0.8, ur_roi)),
        ("adaptive_c10", _binarize_adaptive(gray, 10)),
    )

    best_score = -1.0
    best_res: Optional[ScanResult] = None
    for mask_name, mask in passes:
        hum, hum_c, hum_p, hum_roi = _read_humidity(mask, lcd_x0, lcd_w, y_top, h_scale)
        tmp, tmp_c, tmp_p, tmp_roi = _read_temperature(mask, lcd_x0, lcd_w, y_top, h_scale)

        score = div_bonus + (1.0 + hum_c if hum is not None else 0.0) + (1.0 + tmp_c if tmp is not None else 0.0)
        if tmp is not None and len([p for p in tmp_p if p.digit is not None]) >= 3:
            score += 0.15

        if score > best_score:
            best_score = score
            conf = round(0.5 * ((hum_c if hum is not None else 0.0) + (tmp_c if tmp is not None else 0.0)), 3)
            warnings = [
                msg for cond, msg in (
                    (divider is None, "Nie wykryto wyraźnej linii podziału ekranu LCD."),
                    (tmp is None, "Nie udało się odczytać temperatury."),
                    (hum is None, "Nie udało się odczytać wilgotności."),
                ) if cond
            ]
            debug_b64 = (
                _render_debug_overlay(lcd_bgr, divider, [(hum_roi, (0, 180, 255)), (tmp_roi, (0, 220, 100))], hum_p + tmp_p, tmp, hum)
                if debug else None
            )
            best_res = ScanResult(
                temperature=tmp,
                humidity=hum,
                confidence=conf,
                warnings=warnings,
                details={
                    "lcd_source": source_name,
                    "binarization": mask_name,
                    "divider_y": round(y_div, 1),
                    "divider_span": round(span_ratio, 3),
                    "deskew_angle_deg": round(angle_deg, 2),
                    "humidity_confidence": hum_c,
                    "temperature_confidence": tmp_c,
                    "humidity_digits": [{"digit": p.digit, "conf": p.confidence, "segments": list(p.segments)} for p in hum_p],
                    "temperature_digits": [{"digit": p.digit, "conf": p.confidence, "segments": list(p.segments)} for p in tmp_p],
                },
                debug_image_b64=debug_b64,
            )

        if hum is not None and tmp is not None and hum_c >= 0.72 and tmp_c >= 0.72:
            break

    assert best_res is not None
    return best_score, best_res


def scan_station_image(image_bytes: bytes, debug: bool = False) -> ScanResult:
    """Detect the Hama Borneo LCD in `image_bytes` and extract temperature (°C) and humidity (%)."""
    bgr = _load_bgr_image(image_bytes)
    best_score = -1.0
    best_res: Optional[ScanResult] = None

    for source_name, cand_bgr in _collect_lcd_candidates(bgr):
        score, res = _evaluate_candidate(source_name, cand_bgr, debug=debug)
        if score > best_score:
            best_score, best_res = score, res
            if res.temperature is not None and res.humidity is not None and res.confidence >= 0.78:
                break

    return best_res or ScanResult(
        temperature=None, humidity=None, confidence=0.0, warnings=["Nie udało się przetworzyć obrazu stacji."]
    )
