"""Load the dimensioned SOLIDWORKS regression fixtures."""

import json
from pathlib import Path


def load_golden_workflows() -> dict:
    return json.loads(Path(__file__).with_name("solidworks_cases.json").read_text("utf-8"))
