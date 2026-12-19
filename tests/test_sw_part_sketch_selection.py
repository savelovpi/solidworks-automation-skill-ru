"""Check Sw part sketch selection regression."""
from pathlib import Path
import sys
import types
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


def fake_get_com_member(obj, attr_name, *args):
    """Fake get com member."""
    member = getattr(obj, attr_name)
    return member(*args) if args or callable(member) else member


class FakeVariant:
    """Fake Variant."""

    def __init__(self, *_args):
        pass


from unittest.mock import patch

with patch.dict(sys.modules):
    sys.modules["sw_connect"] = types.SimpleNamespace(get_com_member=fake_get_com_member)
    sys.modules["sw_preflight"] = types.SimpleNamespace(
        import_com_dependencies=lambda: (
            types.SimpleNamespace(VT_DISPATCH=9),
            types.SimpleNamespace(),
            FakeVariant,
        )
    )

    import sw_part  # noqa: E402


class FakeFeature:
    """Fake Feature."""

    def __init__(self, name):
        self.Name = name
        self.selected = False

    def Select2(self, append, mark):
        """Select2."""
        self.selected = True
        return True


class FakeSketch:
    """Fake Sketch."""

    def __init__(self, name):
        self.Name = name
        self.feature = FakeFeature(name)

    def GetFeature(self):
        """Get Feature."""
        return self.feature


class FakeSketchManager:
    """Fake Sketch Manager."""

    def __init__(self, sketch):
        self.ActiveSketch = None
        self.sketch = sketch

    def InsertSketch(self, _update_edit_rebuild):
        """Insert Sketch."""
        self.ActiveSketch = self.sketch if self.ActiveSketch is None else None


class FakeSelectionManager:
    """Fake Selection Manager."""

    def GetSelectedObjectCount2(self, _mark):
        """Get Selected Object Count2."""
        return 0


class FakeExtension:
    """Fake Extension."""

    def __init__(self):
        self.calls = []

    def SelectByID2(self, name, entity_type, *_args):
        """Select By ID2."""
        self.calls.append((name, entity_type))
        return entity_type == "PLANE"


class FakeFeatureManager:
    """Fake Feature Manager."""

    def __init__(self, model):
        self.model = model

    def FeatureExtrusion3(self, *_args):
        """Feature Extrusion3."""
        if self.model.sketch.feature.selected:
            return FakeFeature("Boss-Extrude1")
        return None


class FakeModel:
    """Fake Model."""

    def __init__(self):
        self.sketch = FakeSketch('\u8349\u56fe1')
        self.Extension = FakeExtension()
        self.SketchManager = FakeSketchManager(self.sketch)
        self.SelectionManager = FakeSelectionManager()
        self.FeatureManager = FakeFeatureManager(self)
        self.clear_calls = 0

    def ClearSelection2(self, _clear_all):
        """Clear Selection2."""
        self.clear_calls += 1

    def FeatureByName(self, _name):
        """Feature By Name."""
        return None


class SketchSelectionTests(unittest.TestCase):
    """Sketch Selection Tests."""

    def test_extrude_uses_cached_sketch_object_when_select_by_id_fails(self):
        """Check Extrude uses cached sketch object when select by id fails."""
        model = FakeModel()

        with sw_part.sketch(model, "Front Plane") as sketch_name:
            self.assertEqual(sketch_name, '\u8349\u56fe1')

        feature = sw_part.extrude_boss(model, sketch_name, 0.01)

        self.assertIsNotNone(feature)
        self.assertTrue(model.sketch.feature.selected)
        self.assertNotIn(('\u8349\u56fe1', "SKETCH"), model.Extension.calls)


if __name__ == "__main__":
    unittest.main()
