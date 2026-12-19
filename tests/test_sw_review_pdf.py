"""Check the bounds of vector text exported from SOLIDWORKS to PDF."""
import sys
from pathlib import Path

import pytest

from scripts.sw_review import _PDF_DIMENSION_TEXT, inspect_pdf_text_layout
from scripts.sw_drawing_review import review_drawing_artifacts


def test_pdf_vector_text_boxes_are_extracted_without_claiming_com_native(tmp_path: Path) -> None:
    """Retain the source of each span and identify possible dimension text."""
    pymupdf = pytest.importorskip("pymupdf")
    target = tmp_path / "drawing.pdf"
    document = pymupdf.open()
    page = document.new_page(width=595, height=842)
    page.insert_text((72, 100), "DIM R10 mm", fontsize=12)
    document.save(target)
    document.close()

    report = inspect_pdf_text_layout(target)
    assert report["status"] == "review_required"
    assert report["source"] == "solidworks_pdf_vector_text"
    assert report["native_com_bounding_box_available"] is False
    assert report["text_span_count"] == 1
    assert report["numeric_text_span_count"] == 1
    assert report["pages"][0]["textSpans"][0]["bboxPt"][2] > report["pages"][0]["textSpans"][0]["bboxPt"][0]


def test_pdf_repeated_hole_dimension_is_recognised_when_diameter_is_vector(tmp_path: Path) -> None:
    """A vector diameter symbol may leave only 4X 10 in the text layer."""
    pymupdf = pytest.importorskip("pymupdf")
    target = tmp_path / "hole-dimension.pdf"
    document = pymupdf.open()
    page = document.new_page(width=300, height=200)
    page.insert_text((50, 80), "4X 10", fontsize=12)
    page.insert_text((50, 120), "4X bracket", fontsize=12)
    document.save(target)
    document.close()
    spans = inspect_pdf_text_layout(target)["pages"][0]["textSpans"]
    assert next(item for item in spans if item["text"] == "4X 10")["dimensionCandidate"] is True
    assert next(item for item in spans if item["text"] == "4X bracket")["dimensionCandidate"] is False


@pytest.mark.parametrize("text", ["4X 10", "4x10", "4×Ø10", " 4 X 10.5 "])
def test_repeated_hole_text_variants_are_dimension_candidates(text):
    assert _PDF_DIMENSION_TEXT.search(text)


@pytest.mark.parametrize("text", ["4X bracket", "PART 4X 10", "4X 10 PART"])
def test_repeated_hole_text_does_not_match_unrelated_text(text):
    assert not _PDF_DIMENSION_TEXT.search(text)


@pytest.mark.parametrize("text", ["90°", "45.5°", "30 deg"])
def test_angular_dimension_candidates_do_not_require_word_boundary_after_degree(text):
    assert _PDF_DIMENSION_TEXT.search(text)


@pytest.mark.parametrize("text", ["90°C", "90°angle"])
def test_degree_inside_unrelated_unit_or_word_is_not_angular_dimension(text):
    assert not _PDF_DIMENSION_TEXT.search(text)


def test_pdf_overlapping_vector_text_is_reported(tmp_path: Path) -> None:
    """Return a stable error code when two text boxes overlap on the same page."""
    pymupdf = pytest.importorskip("pymupdf")
    target = tmp_path / "overlap.pdf"
    document = pymupdf.open()
    page = document.new_page(width=300, height=200)
    page.insert_text((50, 80), "R10 mm", fontsize=20)
    page.insert_text((55, 80), "R12 mm", fontsize=20)
    document.save(target)
    document.close()

    report = inspect_pdf_text_layout(target)
    assert report["error_code"] == "DRAWING_PDF_TEXT_OVERLAP_RISK"
    assert report["overlaps"]
    assert report["overlaps"][0]["confirmedGeometryOverlap"] is True
    assert report["overlaps"][0]["confirmedVisualDefect"] is False


def test_pdf_frame_labels_and_single_character_markers_are_not_overlap_defects(tmp_path: Path) -> None:
    """Ignore overlaps of border zone letters and single-character page numbers."""
    pymupdf = pytest.importorskip("pymupdf")
    target = tmp_path / "frame-labels.pdf"
    document = pymupdf.open()
    page = document.new_page(width=300, height=200)
    page.insert_text((50, 80), "Signed", fontsize=12)
    page.insert_text((50, 80), "F", fontsize=15)
    page.insert_text((150, 120), "Total sheets", fontsize=12)
    page.insert_text((150, 120), "1", fontsize=15)
    document.save(target)
    document.close()

    report = inspect_pdf_text_layout(target)

    assert report["overlaps"] == []


def test_pdf_overlapping_vector_text_blocks_drawing_delivery(tmp_path: Path) -> None:
    """Block drawing delivery when overlapping PDF text is confirmed."""
    pymupdf = pytest.importorskip("pymupdf")
    target = tmp_path / "overlap-delivery.pdf"
    document = pymupdf.open()
    page = document.new_page(width=595, height=842)
    page.insert_text((72, 100), "R10 mm", fontsize=20)
    page.insert_text((77, 100), "R12 mm", fontsize=20)
    document.save(target)
    document.close()
    spec = {
        "schemaVersion": "1.0", "sourceModel": "C:/cad/part.sldprt", "documentType": "part",
        "standard": "ESKD", "projection": "first_angle", "paperSize": "A3",
        "modelSizeMm": [120, 80, 12],
        "views": {"front": {}, "top": {}, "right": {}},
        "outputs": {"slddrw": True, "pdf": True, "report": True},
    }
    structure = {
        "sheets": ["Sheet1"], "sheet_size": {"width_m": 0.42, "height_m": 0.297},
        "views": [
            {"name": "Front", "box": {"left": 0.20, "bottom": 0.10, "right": 0.32, "top": 0.18}},
            {"name": "Top", "box": {"left": 0.20, "bottom": 0.08, "right": 0.32, "top": 0.095}},
            {"name": "Right", "box": {"left": 0.08, "bottom": 0.10, "right": 0.18, "top": 0.18}},
        ], "dimensions": [],
        "title_block": {"box": {"left": 0.23, "bottom": 0.01, "right": 0.40, "top": 0.06}},
    }
    result = review_drawing_artifacts(spec, structure=structure, pdf_path=target)

    assert result["status"] == "blocked"
    assert result["manual_review_required"] is True
    assert any(item["code"] == "DRAWING_PDF_TEXT_OVERLAP_RISK" for item in result["findings"])


def test_missing_pdf_parser_does_not_change_import_paths(tmp_path, monkeypatch):
    """Report a missing optional parser without importing from a user-supplied directory."""
    target = tmp_path / "drawing.pdf"
    target.write_bytes(b"%PDF-1.7")
    monkeypatch.setitem(sys.modules, "pymupdf", None)
    monkeypatch.setenv("CADSTUDIO_PYMUPDF_PATH", str(tmp_path))
    initial_paths = list(sys.path)

    report = inspect_pdf_text_layout(target)

    assert report["error_code"] == "DRAWING_PDF_TEXT_PARSER_MISSING"
    assert report["status"] == "blocked"
    assert sys.path == initial_paths
