"""Make image variants of the (masked) sample cards for the reading benchmark.

python preprocess_variants.py <in dir> <out dir>   ->  <out>/<variant>/cardNN.jpg
variants: gray, clahe, retinex (multi-scale, evens out lighting), binary (adaptive threshold), small1024 (long side
1024 px), body (below the printed card header, top 22% removed); added 2026-12-18: reinhard (tone mapping), shading
(background division), sauvola (local binarisation), sharpen (unsharp mask), deskew (projection profile), shading_deskew.
python preprocess_variants.py <in> <out> [variant,variant]   (default: all)
"""
import os
import sys

import cv2
import numpy as np


def retinex(g):
    f = g.astype(np.float32) + 1.0
    r = sum(np.log(f) - np.log(cv2.GaussianBlur(f, (0, 0), s) + 1.0) for s in (15, 80, 250)) / 3
    lo, hi = np.percentile(r, (1, 99))
    return np.clip((r - lo) / max(hi - lo, 1e-6) * 255, 0, 255).astype(np.uint8)


def reinhard(im, light_adapt=0.8):
    """Reinhard tone mapping (OpenCV): evens out bright and dark areas, keeps colour."""
    f = im.astype(np.float32) / 255.0
    t = cv2.createTonemapReinhard(gamma=1.0, intensity=0.0, light_adapt=light_adapt, color_adapt=0.0).process(f)
    return np.clip(np.nan_to_num(t) * 255, 0, 255).astype(np.uint8)


def shading(im):
    """Shading / shadow correction: divide each colour channel by its blurred background (paper turns even white)."""
    out = []
    for c in cv2.split(im):
        bg = cv2.medianBlur(cv2.dilate(c, np.ones((7, 7), np.uint8)), 31)
        out.append(cv2.divide(c, bg, scale=255))
    return cv2.merge(out)


def sauvola(im, w=31, k=0.2, r=128.0):
    """Sauvola binarisation (local mean and spread), the usual choice for handwriting."""
    g = cv2.cvtColor(im, cv2.COLOR_BGR2GRAY).astype(np.float32)
    m = cv2.boxFilter(g, -1, (w, w))
    s = np.sqrt(np.maximum(cv2.boxFilter(g * g, -1, (w, w)) - m * m, 0))
    return ((g > m * (1 + k * (s / r - 1))) * 255).astype(np.uint8)


def sharpen(im):
    """Unsharp mask."""
    return cv2.addWeighted(im, 1.6, cv2.GaussianBlur(im, (0, 0), 2.0), -0.6, 0)


def skew_angle(im):
    """Angle that makes text rows straightest (projection profile on a small dark-ink copy), -6..6 degrees."""
    g = cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)
    s = 800 / max(g.shape)
    g = cv2.resize(g, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    ink = (cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 25, 15) > 0).astype(np.float32)
    h, w = ink.shape
    best, best_a = -1.0, 0.0
    for a in np.arange(-6, 6.01, 0.5):
        rot = cv2.warpAffine(ink, cv2.getRotationMatrix2D((w / 2, h / 2), a, 1.0), (w, h))
        v = float(np.var(rot.sum(axis=1)))
        if v > best:
            best, best_a = v, float(a)
    return best_a


def deskew(im):
    a = skew_angle(im)
    if abs(a) < 0.5:
        return im
    h, w = im.shape[:2]
    return cv2.warpAffine(im, cv2.getRotationMatrix2D((w / 2, h / 2), a, 1.0), (w, h), flags=cv2.INTER_CUBIC,
                          borderMode=cv2.BORDER_REPLICATE)


def _order(pts):
    pts = pts.reshape(4, 2).astype(np.float32)
    s, d = pts.sum(1), np.diff(pts, axis=1).ravel()
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)], pts[np.argmax(s)], pts[np.argmax(d)]], np.float32)


def find_page(im):
    """Corners of the paper (like a scanner app), or None. Tries edge-based and brightness-based outlines on a small
    copy; accepts only a convex four-cornered shape covering 20-98% of the photo with sides of similar length."""
    H, W = im.shape[:2]
    sc = 1000 / max(H, W)
    small = cv2.resize(im, (int(W * sc), int(H * sc)), interpolation=cv2.INTER_AREA)
    g = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (5, 5), 0)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    v = np.median(g)
    masks = [cv2.dilate(cv2.Canny(g, int(max(0, 0.66 * v)), int(min(255, 1.33 * v))), np.ones((5, 5), np.uint8), iterations=2),
             cv2.morphologyEx(cv2.threshold(g, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1], cv2.MORPH_CLOSE,
                              np.ones((15, 15), np.uint8)),
             cv2.morphologyEx(((hsv[:, :, 1] < 60) & (hsv[:, :, 2] > 120)).astype(np.uint8) * 255, cv2.MORPH_CLOSE,
                              np.ones((15, 15), np.uint8))]   # paper: bright and nearly colourless
    area = small.shape[0] * small.shape[1]
    best = None
    for m in masks:
        cs, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in sorted(cs, key=cv2.contourArea, reverse=True)[:3]:
            hull = cv2.convexHull(c)
            a = cv2.contourArea(hull)
            if not 0.20 * area < a < 0.98 * area:
                continue
            for eps in (0.02, 0.03, 0.05):
                q = cv2.approxPolyDP(hull, eps * cv2.arcLength(hull, True), True)
                if len(q) == 4 and cv2.isContourConvex(q):
                    o = _order(q)
                    sides = [np.linalg.norm(o[i] - o[(i + 1) % 4]) for i in range(4)]
                    if min(sides[0], sides[2]) / max(sides[0], sides[2]) > 0.7 and \
                            min(sides[1], sides[3]) / max(sides[1], sides[3]) > 0.7:
                        if best is None or a > best[0]:
                            best = (a, o / sc)
                    break
    return None if best is None else best[1]


def text_inside(im, q, min_share=0.85):
    """Safeguard: the outline must hold most of the text OCR finds (a wrong outline would cut medicines away)."""
    sys.path.insert(0, "/app")
    from app.privacy import photo
    boxes = photo._ocr(im, "en")
    if not boxes:
        return False
    poly = q.reshape(-1, 1, 2).astype(np.float32)
    inside = sum(cv2.pointPolygonTest(poly, (float(b[:, 0].mean()), float(b[:, 1].mean())), False) >= 0 for b, _ in boxes)
    return inside / len(boxes) >= min_share


def flatten(im):
    """Scanner-style: cut the paper out and flatten it to a top-down rectangle. No page found, or the outline would
    leave text out: photo unchanged."""
    q = find_page(im)
    if q is None or not text_inside(im, q):
        return im
    w = int(max(np.linalg.norm(q[0] - q[1]), np.linalg.norm(q[3] - q[2])))
    h = int(max(np.linalg.norm(q[0] - q[3]), np.linalg.norm(q[1] - q[2])))
    dst = np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], np.float32)
    return cv2.warpPerspective(im, cv2.getPerspectiveTransform(q, dst), (w, h), flags=cv2.INTER_CUBIC)


_uvdoc = None


def uvdoc(im, max_side=2400):
    """Trained dewarping model UVDoc (PaddlePaddle, Apache-2.0, ONNX from huggingface.co/PaddlePaddle/UVDoc_onnx):
    flattens bent or angled paper and straightens it. Model file: env UVDOC_ONNX (default /uvdoc/inference.onnx)."""
    global _uvdoc
    if _uvdoc is None:
        import onnxruntime as ort
        _uvdoc = ort.InferenceSession(os.environ.get("UVDOC_ONNX", "/uvdoc/inference.onnx"), providers=["CPUExecutionProvider"])
    sc = min(1.0, max_side / max(im.shape[:2]))
    x = cv2.resize(im, None, fx=sc, fy=sc, interpolation=cv2.INTER_AREA) if sc < 1 else im
    y = _uvdoc.run(None, {"image": (x.astype(np.float32) / 255.0).transpose(2, 0, 1)[None]})[0][0]
    return np.clip(y.transpose(1, 2, 0) * 255, 0, 255).astype(np.uint8)


VARIANTS = {
    "uvdoc": uvdoc,
    "flatten": flatten,
    "reinhard": reinhard,
    "shading": shading,
    "sauvola": sauvola,
    "sharpen": sharpen,
    "deskew": deskew,
    "shading_deskew": lambda im: shading(deskew(im)),
    "gray": lambda im: cv2.cvtColor(im, cv2.COLOR_BGR2GRAY),
    "clahe": lambda im: cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)),
    "retinex": lambda im: retinex(cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)),
    "binary": lambda im: cv2.adaptiveThreshold(cv2.cvtColor(im, cv2.COLOR_BGR2GRAY), 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                               cv2.THRESH_BINARY, 31, 15),
    "small1024": lambda im: cv2.resize(im, None, fx=1024 / max(im.shape[:2]), fy=1024 / max(im.shape[:2]),
                                       interpolation=cv2.INTER_AREA),
    "body": lambda im: im[int(im.shape[0] * 0.22):, :],
}

if __name__ == "__main__":
    src, out = sys.argv[1], sys.argv[2]
    only = set(sys.argv[3].split(",")) if len(sys.argv) > 3 else None
    for name, fn in VARIANTS.items():
        if only and name not in only:
            continue
        os.makedirs(f"{out}/{name}", exist_ok=True)
        for f in sorted(os.listdir(src)):
            if f.endswith(".jpg"):
                cv2.imwrite(f"{out}/{name}/{f}", fn(cv2.imread(f"{src}/{f}")), [cv2.IMWRITE_JPEG_QUALITY, 92])
        print(name, "done")
