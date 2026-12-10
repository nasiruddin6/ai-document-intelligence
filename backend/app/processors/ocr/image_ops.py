"""Image quality checks and OCR preprocessing (Pillow + numpy only).

Pipeline (``preprocess``)::

    grayscale -> (scale down if huge) -> noise reduction -> contrast stretch
    -> deskew -> resize so text is a good height for Tesseract -> threshold

Quality checks (``assess_quality``) look at a reduced copy of the image and
report problems that commonly ruin OCR: blank, low resolution, low contrast,
too dark, blurry, noisy. They never reject an image on their own. The issues
are recorded with the OCR result so a reviewer knows why confidence is low.

Memory: every step works on one 8-bit grayscale image. Heavy statistics use
small copies or crops, and thresholding uses a lookup table instead of numpy
copies of the full page.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageFilter, ImageOps

# --- Quality issue codes ---------------------------------------------------------------
BLANK = "blank"
LOW_RESOLUTION = "low_resolution"
LOW_CONTRAST = "low_contrast"
TOO_DARK = "too_dark"
BLURRY = "blurry"
NOISY = "noisy"
SKEWED = "skewed"
LOW_CONFIDENCE = "low_confidence"  # added after recognition

# --- Thresholds (calibrated on 300 dpi synthetic invoices; see tests) --------------------
ANALYSIS_MAX_SIDE = 1200  # quality statistics on a reduced copy
BLANK_STD = 4.0
BLANK_CONTRAST = 20
LOW_CONTRAST_RANGE = 100  # paper (median) - ink (darkest 0.5 %) grey levels
TOO_DARK_MEAN = 90
BLURRY_SHARPNESS = 0.30  # steepest edge gradients / contrast (sharp text ~0.9)
NOISY_SCORE = 0.035  # share of isolated speckle pixels
MIN_SHORT_SIDE = 600  # pixels
TINY_TEXT_HEIGHT = 10  # pixels, measured on the original image

# Tesseract works best when capital letters are about 20-40 px tall.
TARGET_TEXT_HEIGHT = 32  # line height (ascender..descender) in px
MAX_UPSCALE = 4.0
MAX_DESKEW_DEGREES = 15.0
MIN_DESKEW_DEGREES = 0.3  # below this, rotating does more harm than good
SKEW_ISSUE_DEGREES = 1.0
SKEW_MIN_GAIN = 1.15  # profile score must beat "no rotation" by 15 %


@dataclass
class QualityReport:
    width: int
    height: int
    mean: float
    contrast: float
    sharpness: float | None
    noise: float | None
    text_height: float | None
    issues: list[str] = field(default_factory=list)

    @property
    def blank(self) -> bool:
        return BLANK in self.issues

    def as_dict(self) -> dict[str, object]:
        return {
            "width": self.width,
            "height": self.height,
            "mean": round(self.mean, 1),
            "contrast": round(self.contrast, 1),
            "sharpness": None if self.sharpness is None else round(self.sharpness, 3),
            "noise": None if self.noise is None else round(self.noise, 4),
            "text_height": None if self.text_height is None else round(self.text_height, 1),
            "issues": list(self.issues),
        }


@dataclass
class Preprocessed:
    image: Image.Image  # binary (0/255) mode "L", ready for Tesseract
    steps: list[str]
    skew_angle: float  # degrees the image was rotated (counter-clockwise)
    scale: float  # overall resize factor applied


# ---------------------------------------------------------------------------- basics
def to_grayscale(image: Image.Image) -> Image.Image:
    """Return an 8-bit grayscale ("L") copy, honouring EXIF orientation and alpha."""
    image = ImageOps.exif_transpose(image) or image
    mode = image.mode
    if mode == "L":
        return image.copy()
    if mode in ("RGBA", "LA", "PA") or (mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        return Image.alpha_composite(background, rgba).convert("L")
    if mode.startswith("I") or mode == "F":
        # 16/32-bit scans: stretch the used range to 0..255.
        values = np.asarray(image, dtype=np.float32)
        low, high = float(values.min()), float(values.max())
        scaled = (values - low) * (255.0 / (high - low)) if high > low else values * 0
        return Image.fromarray(scaled.astype(np.uint8), mode="L")
    return image.convert("L")


def otsu_threshold(values: np.ndarray) -> int:
    """Grey level that best separates ink from paper (Otsu's method)."""
    hist = np.bincount(values.ravel(), minlength=256).astype(np.float64)
    levels = np.arange(256, dtype=np.float64)
    weight_dark = np.cumsum(hist)
    weight_light = hist.sum() - weight_dark
    sum_dark = np.cumsum(levels * hist)
    mean_dark = sum_dark / np.maximum(weight_dark, 1)
    mean_light = (sum_dark[-1] - sum_dark) / np.maximum(weight_light, 1)
    between = weight_dark * weight_light * (mean_dark - mean_light) ** 2
    return int(np.argmax(between))


def binarize(gray: Image.Image, threshold: int | None = None) -> Image.Image:
    """Black text on white: pixels <= threshold become 0, others 255."""
    if threshold is None:
        threshold = otsu_threshold(np.asarray(_reduced(gray)))
    lut = [0] * (threshold + 1) + [255] * (255 - threshold)
    return gray.point(lut)


def _reduced(gray: Image.Image, max_side: int = ANALYSIS_MAX_SIDE) -> Image.Image:
    if max(gray.size) <= max_side:
        return gray
    small = gray.copy()
    small.thumbnail((max_side, max_side), Image.Resampling.BOX)
    return small


# ----------------------------------------------------------------------- measurements
def _sharpness(values: np.ndarray, contrast: float) -> float | None:
    """Mean gradient strength on edge pixels, relative to contrast.

    Sharp text has steep edges (large neighbouring differences); blur
    spreads each edge over several pixels and the ratio drops.
    """
    if contrast <= 0:
        return None
    v = values.astype(np.int16)
    grad = np.maximum(np.abs(np.diff(v, axis=1))[:-1, :], np.abs(np.diff(v, axis=0))[:, :-1])
    edges = grad[grad > contrast * 0.08]
    if edges.size < 200:
        return None
    # Top 10 % of edge gradients: the steepest edges show the true focus.
    top = np.sort(edges)[-max(edges.size // 10, 1) :]
    return float(top.mean() / contrast)


def _noise(binary: np.ndarray) -> float | None:
    """Share of ink pixels that are isolated specks (no ink neighbour)."""
    ink = binary
    count = int(ink.sum())
    if count < 200:
        return None
    padded = np.pad(ink, 1)
    neighbours = sum(
        padded[1 + dy : padded.shape[0] - 1 + dy, 1 + dx : padded.shape[1] - 1 + dx].astype(
            np.uint8
        )
        for dy in (-1, 0, 1)
        for dx in (-1, 0, 1)
        if dy or dx
    )
    isolated = ink & (neighbours == 0)
    return float(isolated.sum() / count)


def _text_band_count(ink: np.ndarray) -> int:
    """How many separated horizontal text bands the ink mask contains."""
    if ink.ndim != 2 or ink.size == 0:
        return 0
    rows = ink.sum(axis=1) > max(2, int(ink.shape[1] * 0.002))
    padded = np.concatenate(([False], rows, [False]))
    changes = np.flatnonzero(padded[1:] != padded[:-1])
    heights = changes[1::2] - changes[::2]
    return int((heights >= 3).sum())


def estimate_text_height(gray: Image.Image) -> float | None:
    """Median height (px) of text lines, from the horizontal ink profile.

    Returns None when no clear line structure is found (photos, noise).
    """
    values = np.asarray(gray)
    ink = values <= otsu_threshold(values)
    ink_ratio = float(ink.mean())
    # 0.001 ignored a single caption on a full page (about 0.02% ink).
    if ink_ratio < 0.00005 or ink_ratio > 0.5:
        return None
    rows = ink.sum(axis=1) > max(2, int(gray.width * 0.002))
    # Run lengths of consecutive "ink" rows = line heights.
    padded = np.concatenate(([False], rows, [False]))
    changes = np.flatnonzero(padded[1:] != padded[:-1])
    heights = changes[1::2] - changes[::2]
    heights = heights[heights >= 3]  # ignore rules and specks
    # One text line is enough. Requiring two lines left a single caption
    # unmeasured, so tiny type was never enlarged.
    if heights.size < 1:
        return None
    return float(np.median(heights))


def assess_quality(gray: Image.Image) -> QualityReport:
    """Measure problems that hurt OCR. ``gray`` must be mode "L"."""
    small = np.asarray(_reduced(gray))
    mean = float(small.mean())
    paper_level = float(np.median(small))
    # Darkest 0.5% misses a short caption: those pixels are fewer than 0.5%.
    # Measure ink that is actually darker than the paper instead.
    ink = small[small < paper_level - BLANK_CONTRAST]
    if ink.size >= 25:
        ink_level = float(np.percentile(ink, 20))
    else:
        ink_level = float(np.percentile(small, 0.5))
    contrast = abs(paper_level - ink_level)
    report = QualityReport(
        width=gray.width,
        height=gray.height,
        mean=mean,
        contrast=contrast,
        sharpness=None,
        noise=None,
        text_height=None,
    )
    # A short caption on a large page moves neither the standard deviation
    # nor the 0.5% percentile, so those checks alone call it blank.
    # Count dark pixels instead. A few specks stay below this; a word does not.
    if int((small < paper_level - BLANK_CONTRAST).sum()) < 25:
        report.issues.append(BLANK)
        return report

    # Sharpness is resolution-dependent, so measure it on a full-resolution
    # crop from the middle of the page instead of the reduced copy.
    report.sharpness = _sharpness(np.asarray(_centre_crop(gray, 1024)), contrast)
    threshold = otsu_threshold(small)
    report.noise = _noise(np.asarray(_centre_crop(gray, 1024)) <= threshold)
    report.text_height = estimate_text_height(gray)

    if min(gray.size) < MIN_SHORT_SIDE or (
        report.text_height is not None and report.text_height < TINY_TEXT_HEIGHT
    ):
        report.issues.append(LOW_RESOLUTION)
    if contrast < LOW_CONTRAST_RANGE:
        report.issues.append(LOW_CONTRAST)
    if mean < TOO_DARK_MEAN:
        report.issues.append(TOO_DARK)
    if report.sharpness is not None and report.sharpness < BLURRY_SHARPNESS:
        report.issues.append(BLURRY)
    if report.noise is not None and report.noise > NOISY_SCORE:
        report.issues.append(NOISY)
    return report


def _centre_crop(image: Image.Image, size: int) -> Image.Image:
    w, h = image.size
    if w <= size and h <= size:
        return image
    left, top = max((w - size) // 2, 0), max((h - size) // 2, 0)
    return image.crop((left, top, min(left + size, w), min(top + size, h)))


# --------------------------------------------------------------------------- deskew
def _profile_score(ink: Image.Image, angle: float) -> float:
    rotated = np.asarray(ink.rotate(angle, resample=Image.Resampling.NEAREST, fillcolor=0))
    # Score only the centre: the empty corners a rotation creates would
    # otherwise shape the profile themselves.
    h, w = rotated.shape
    centre = rotated[h // 8 : h - h // 8, w // 5 : w - w // 5]
    profile = centre.sum(axis=1, dtype=np.float32)
    return float(np.square(np.diff(profile)).sum())


def estimate_skew(gray: Image.Image, max_angle: float = MAX_DESKEW_DEGREES) -> float:
    """Rotation (degrees, counter-clockwise) that makes text lines horizontal.

    Projection-profile method: when lines are level, the row sums of ink
    alternate sharply between text and gaps. Coarse 1 degree search, then
    0.1 degree refinement, on a reduced copy.
    """
    small = np.asarray(_reduced(gray, 1000))
    ink_mask = small <= otsu_threshold(small)
    ratio = float(ink_mask.mean())
    if ratio < 0.002 or ratio > 0.35:  # documents are mostly paper
        return 0.0
    # One text band has no gap pattern, so the angle search invents a tilt
    # (a short caption was rotated about 12 degrees and then shrunk).
    if _text_band_count(ink_mask) < 2:
        return 0.0
    ink = Image.fromarray(ink_mask.astype(np.uint8) * 255, mode="L")
    coarse = max(np.arange(-max_angle, max_angle + 0.5, 1.0), key=lambda a: _profile_score(ink, a))
    fine = max(np.arange(coarse - 1.0, coarse + 1.05, 0.1), key=lambda a: _profile_score(ink, a))
    # Without real text lines (photos, static) every angle scores about the
    # same: only trust a clear improvement over leaving the image as it is.
    if _profile_score(ink, float(fine)) < _profile_score(ink, 0.0) * SKEW_MIN_GAIN:
        return 0.0
    return round(float(fine), 1)


# ----------------------------------------------------------------------- pipeline
def preprocess(
    gray: Image.Image,
    quality: QualityReport,
    *,
    max_working_pixels: int = 40_000_000,
) -> Preprocessed:
    """Grayscale -> denoise -> contrast -> deskew -> resize -> threshold."""
    steps: list[str] = ["grayscale"]
    scale = 1.0
    image = gray

    pixels = image.width * image.height
    if pixels > max_working_pixels:
        factor = math.sqrt(max_working_pixels / pixels)
        image = _resize(image, factor)
        scale *= factor
        steps.append(f"downscale x{factor:.2f}")

    # Enlarge small type before the median filter. A 3x3 filter removes
    # strokes that are only a few pixels tall, which is common on bitmap
    # fonts and low-resolution invoice photos.
    grow = _text_resize_factor(image, max_working_pixels)
    if grow > 1:
        image = _resize(image, grow)
        scale *= grow
        steps.append(f"upscale x{grow:.2f}")

    # Noise reduction: a median filter removes salt-and-pepper specks while
    # keeping stroke edges; noisy scans get a second pass.
    image = image.filter(ImageFilter.MedianFilter(3))
    if NOISY in quality.issues:
        image = image.filter(ImageFilter.MedianFilter(3))
    steps.append("denoise")

    if LOW_CONTRAST in quality.issues or TOO_DARK in quality.issues:
        image = ImageOps.autocontrast(image, cutoff=1)
        steps.append("contrast")

    angle = estimate_skew(image)
    if abs(angle) >= MIN_DESKEW_DEGREES:
        background = int(np.percentile(np.asarray(_reduced(image)), 90))
        image = image.rotate(
            angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=background
        )
        steps.append(f"deskew {angle:+.1f}deg")
        if abs(angle) >= SKEW_ISSUE_DEGREES and SKEWED not in quality.issues:
            quality.issues.append(SKEWED)
    else:
        angle = 0.0

    factor = _text_resize_factor(image, max_working_pixels)
    if factor != 1.0:
        image = _resize(image, factor)
        scale *= factor
        steps.append(f"{'upscale' if factor > 1 else 'downscale'} x{factor:.2f}")

    image = binarize(image)
    steps.append("threshold")
    return Preprocessed(image=image, steps=steps, skew_angle=angle, scale=round(scale, 3))


def _text_resize_factor(image: Image.Image, max_working_pixels: int) -> float:
    """Scale so text lines are about TARGET_TEXT_HEIGHT px tall."""
    height = estimate_text_height(image)
    if height is None:
        # No line structure found: only enlarge clearly small images.
        short = min(image.size)
        factor = min(1500 / short, MAX_UPSCALE) if short < 1000 else 1.0
    elif height < TARGET_TEXT_HEIGHT * 0.75:
        factor = min(TARGET_TEXT_HEIGHT / height, MAX_UPSCALE)
    elif height > TARGET_TEXT_HEIGHT * 4:
        factor = (TARGET_TEXT_HEIGHT * 2) / height  # huge text: shrink, faster OCR
    else:
        return 1.0
    # Never grow beyond the memory budget.
    limit = math.sqrt(max_working_pixels / (image.width * image.height))
    factor = min(factor, limit) if factor > 1 else factor
    return 1.0 if abs(factor - 1.0) < 0.1 else round(factor, 2)


def _resize(image: Image.Image, factor: float) -> Image.Image:
    size = (max(1, round(image.width * factor)), max(1, round(image.height * factor)))
    resample = Image.Resampling.LANCZOS if factor > 1 else Image.Resampling.BOX
    return image.resize(size, resample)
