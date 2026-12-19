"""Check Sw weldment regression."""
from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from scripts.sw_weldment import (
    SW_END_CONDITION_MITER,
    _body_cut_list_key,
    _body_length_key,
    export_cut_list_csv,
    read_property_manager,
)


class FakePropertyManager:
    """Fake Property Manager."""

    values = {
        "Length": "205.4",
        "QUANTITY": "2",
        "PROFILE_DESIGNATION": "HSS1x1x16ga",
        "Design": "Alex",
    }

    def GetNames(self):
        return tuple(self.values)

    def Get6(self, name, _cached, raw, resolved, was_resolved, linked):
        raw.value = self.values[name]
        resolved.value = self.values[name]
        was_resolved.value = True
        linked.value = name in {"Length", "QUANTITY"}
        return 2


class FakeBody:
    def GetBodyBox(self):
        return (0.0, 0.0, 0.0, 0.0254, 0.2054, 0.0254)


def test_property_reader_keeps_cut_list_fields_and_filters_title_block_noise():
    properties = read_property_manager(FakePropertyManager())
    assert set(properties) == {"Length", "QUANTITY", "PROFILE_DESIGNATION"}
    assert properties["QUANTITY"]["resolved"] == "2"
    assert properties["Length"]["linked"] is True


def test_body_length_group_key_is_micrometre_stable():
    assert _body_length_key(FakeBody()) == 205400
    assert _body_cut_list_key(FakeBody()) == (25400, 25400, 205400)
    assert SW_END_CONDITION_MITER == 1


def test_cut_list_csv_contains_manufacturing_and_traceability_fields(tmp_path):
    evidence = {
        "cut_list_folders": [
            {
                "name": "Cut-List-Item1",
                "body_count": 2,
                "properties": {
                    "Length": {"resolved": "205.4", "raw": ""},
                    "QUANTITY": {"resolved": "2", "raw": ""},
                    "SOURCE_SKU": {"resolved": "01760", "raw": ""},
                },
            }
        ]
    }
    path = export_cut_list_csv(evidence, tmp_path / "cut-list.csv")
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert rows == [{
        "index": "1",
        "name": "Cut-List-Item1",
        "body_count": "2",
        "QUANTITY": "2",
        "SOURCE_SKU": "01760",
        "Length": "205.4",
    }]


def test_cut_list_escapes_custom_headers_and_values_and_keeps_numeric_zero(tmp_path):
    header = ' \u200b=length,"inch"'
    original = 'profile;=2+2,"steel"\r\nnext line'
    evidence = {"cut_list_folders": [{
        "name": "\r@item", "body_count": 0,
        "properties": {
            header: {"resolved": "", "raw": "-1+2"},
            "Offset": {"resolved": -0.75},
            "Angle": {"resolved": 0, "raw": "=raw"},
            "Description": {"resolved": original},
        },
    }]}
    path = export_cut_list_csv(evidence, tmp_path / "cut-list.csv")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        assert list(csv.DictReader(stream)) == [{
            "index": "1", "name": "'\r@item", "body_count": "0",
            "'" + header: "'-1+2", "Offset": "-0.75", "Angle": "0",
            "Description": original,
        }]
    assert evidence["cut_list_folders"][0]["properties"][header]["raw"] == "-1+2"


@pytest.mark.parametrize("keys", [("name",), ("=qty", "'=qty")])
def test_cut_list_rejects_ambiguous_headers_before_creating_a_file(tmp_path, keys):
    path = tmp_path / "cut-list.csv"
    evidence = {"cut_list_items": [{"properties": {key: {"raw": "1"} for key in keys}}]}
    with pytest.raises(ValueError, match="unique"):
        export_cut_list_csv(evidence, path)
    assert not path.exists()


def test_cut_list_csv_never_replaces_existing_content(tmp_path):
    path = tmp_path / "existing.csv"
    path.write_bytes(b"preserve")
    with pytest.raises(FileExistsError):
        export_cut_list_csv({}, path)
    assert path.read_bytes() == b"preserve"


def test_open_source_case_is_pinned_with_license_and_profile_dimensions():
    payload = json.loads(
        (Path(__file__).parents[1] / "examples" / "weldment" / "coremark_hss1x1x16ga.json").read_text(encoding="utf-8")
    )
    assert payload["source"]["license"] == "MIT"
    assert payload["profile"]["designation"] == "HSS1x1x16ga"
    assert payload["regressionGeometry"]["outer_mm"] == 25.4
