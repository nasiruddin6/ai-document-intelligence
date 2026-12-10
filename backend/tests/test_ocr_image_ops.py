"""Image quality checks and preprocessing (no Tesseract needed)."""

from __future__ import annotations

import numpy as np
import pytest
from PIL import Image

from app.processors.ocr import image_ops as ops
from tests import ocr_samples as samples


@pytest.fixture(scope="module")
def invoice() -> Image.Image:
    return samples.invoice_image()


# ------------------------------------------------------------------ grayscale
@pytest.mark.parametrize("mode", ["RGB", "RGBA", "P", "CMYK", "1", "I;16", "LA"])
def test_any_mode_becomes_8bit_grayscale(invoice: Image.Image, mode: str) -> None:
    source = invoice.convert(mode) if mode != "I;16" else invoice.convert("I").convert("I;16")
    gray = ops.to_grayscale(source)
    assert gray.mode == "L"
    assert gray.size == invoice.size


def test_transparent_background_becomes_white() -> None:
    rgba = Image.new("RGBA", (50, 50), (0, 0, 0, 0))  # fully transparent black
    assert ops.to_grayscale(rgba).getpixel((10, 10)) == 255


def test_exif_orientation_is_applied() -> None:
    image = Image.new("L", (200, 100), 255)
    exif = image.getexif()
    exif[0x0112] = 6  # "rotate 90 CW to display"
    image.info["exif"] = exif.tobytes()
    image = Image.open(__import__("io").BytesIO(samples.encode(image, "JPEG", exif=exif)))
    assert ops.to_grayscale(image).size == (100, 200)


def test_sixteen_bit_range_is_stretched() -> None:
    values = np.array([[1000, 2000], [3000, 4000]], dtype=np.uint16)
    gray = ops.to_grayscale(Image.fromarray(values))
    assert np.asarray(gray).min() == 0 and np.asarray(gray).max() == 255


# ------------------------------------------------------------------ threshold
def test_otsu_separates_ink_from_paper() -> None:
    values = np.concatenate([np.full(900, 230), np.full(100, 30)]).astype(np.uint8)
    assert 30 <= ops.otsu_threshold(values) < 230


def test_binarize_gives_pure_black_and_white(invoice: Image.Image) -> None:
    binary = ops.binarize(samples.low_contrast(invoice))
    assert set(np.unique(np.asarray(binary))) == {0, 255}


# -------------------------------------------------------------------- quality
def test_clean_invoice_has_no_issues(invoice: Image.Image) -> None:
    report = ops.assess_quality(invoice)
    assert report.issues == []
    assert report.contrast > 200
    assert report.text_height is not None and 25 < report.text_height < 60


def test_blank_page_is_detected() -> None:
    assert ops.assess_quality(samples.blank()).blank


def test_page_with_a_few_specks_is_still_blank() -> None:
    page = samples.blank()
    page.putpixel((100, 100), 0)
    page.putpixel((600, 900), 0)
    assert ops.assess_quality(page).blank


@pytest.mark.parametrize(
    ("degrade", "issue"),
    [
        (samples.low_contrast, ops.LOW_CONTRAST),
        (samples.dark, ops.TOO_DARK),
        (lambda im: samples.blurred(im, 3), ops.BLURRY),
        (samples.noisy, ops.NOISY),
    ],
    ids=["low-contrast", "dark", "blurry", "noisy"],
)
def test_quality_problems_are_reported(invoice: Image.Image, degrade, issue: str) -> None:
    report = ops.assess_quality(degrade(invoice))
    assert issue in report.issues
    assert not report.blank


def test_slight_blur_is_not_flagged(invoice: Image.Image) -> None:
    assert ops.BLURRY not in ops.assess_quality(samples.blurred(invoice, 1)).issues


def test_low_resolution_is_reported() -> None:
    assert ops.LOW_RESOLUTION in ops.assess_quality(samples.invoice_image(dpi=72)).issues


def test_quality_report_serialises(invoice: Image.Image) -> None:
    data = ops.assess_quality(invoice).as_dict()
    assert set(data) == {
        "width",
        "height",
        "mean",
        "contrast",
        "sharpness",
        "noise",
        "text_height",
        "issues",
    }


# --------------------------------------------------------------------- deskew
@pytest.mark.parametrize("angle", [-8.0, -3.0, 1.5, 4.0, 12.0])
def test_skew_is_measured(invoice: Image.Image, angle: float) -> None:
    # Rotating by +a needs a correction of -a.
    assert ops.estimate_skew(samples.skewed(invoice, angle)) == pytest.approx(-angle, abs=0.3)


def test_straight_page_has_no_skew(invoice: Image.Image) -> None:
    assert ops.estimate_skew(invoice) == 0.0


def test_no_text_lines_means_no_rotation() -> None:
    assert ops.estimate_skew(samples.random_noise()) == 0.0
    assert ops.estimate_skew(samples.blank()) == 0.0


def test_a_single_caption_is_not_rotated() -> None:
    # One short line has no inter-line gaps. The angle search used to
    # invent about 12 degrees of skew and then shrink the enlarged text.
    from PIL import Image, ImageDraw

    image = Image.new("L", (900, 200), 255)
    ImageDraw.Draw(image).text((20, 80), "INVOICE INV-IMG-1 Acme Supplies", fill=0)
    assert ops.estimate_skew(image) == 0.0
    result = ops.preprocess(image, ops.assess_quality(image))
    assert not any(step.startswith("deskew") for step in result.steps)
    assert result.scale >= 3


# --------------------------------------------------------------- preprocessing
def test_pipeline_steps_for_a_clean_page(invoice: Image.Image) -> None:
    result = ops.preprocess(invoice, ops.assess_quality(invoice))
    assert result.steps == ["grayscale", "denoise", "threshold"]
    assert result.image.mode == "L" and result.image.size == invoice.size
    assert set(np.unique(np.asarray(result.image))) <= {0, 255}


def test_skewed_page_is_straightened(invoice: Image.Image) -> None:
    page = samples.skewed(invoice, 5)
    quality = ops.assess_quality(page)
    result = ops.preprocess(page, quality)
    assert result.skew_angle == pytest.approx(-5, abs=0.3)
    assert any(step.startswith("deskew") for step in result.steps)
    assert ops.SKEWED in quality.issues
    assert abs(ops.estimate_skew(result.image)) <= 0.3  # level afterwards


def test_small_text_is_enlarged() -> None:
    page = samples.invoice_image(dpi=100)
    result = ops.preprocess(page, ops.assess_quality(page))
    assert result.scale > 2
    assert any(step.startswith("upscale") for step in result.steps)
    height = ops.estimate_text_height(result.image)
    assert height is not None and height >= ops.TARGET_TEXT_HEIGHT * 0.75


def test_noise_is_removed(invoice: Image.Image) -> None:
    page = samples.noisy(invoice)
    result = ops.preprocess(page, ops.assess_quality(page))
    assert ops.NOISY not in ops.assess_quality(result.image).issues


def test_low_contrast_is_stretched(invoice: Image.Image) -> None:
    page = samples.low_contrast(invoice)
    result = ops.preprocess(page, ops.assess_quality(page))
    assert "contrast" in result.steps
    ink = np.asarray(result.image) == 0
    assert 0.005 < ink.mean() < 0.2  # text survived thresholding


def test_huge_image_is_scaled_to_the_memory_budget(invoice: Image.Image) -> None:
    result = ops.preprocess(invoice, ops.assess_quality(invoice), max_working_pixels=1_000_000)
    assert result.image.width * result.image.height <= 1_100_000
    assert result.steps[1].startswith("downscale")
