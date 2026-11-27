"""exp2json writes a faithful, deterministic description of a schema."""

import json
import tempfile
import unittest
from pathlib import Path

import _support as S


class Description(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        out = S.generated()
        cls.d = json.loads((out / "slice_schema.json").read_text())
        cls.ccd = json.loads((out / "config_control_design.json").read_text())

    def test_format_and_name(self):
        self.assertEqual(self.d["format"], "stepcode-schema/1")
        self.assertEqual(self.d["schema"], "slice_schema")

    def test_enumeration_keeps_declared_order(self):
        self.assertEqual(self.d["types"]["colour"]["items"],
                         ["red", "green", "blue"])
        self.assertEqual(self.ccd["types"]["b_spline_surface_form"]["items"][:3],
                         ["plane_surf", "cylindrical_surf", "conical_surf"])

    def test_types(self):
        t = self.d["types"]
        self.assertEqual(t["distance"], {"kind": "defined", "of": "real",
                                       "where": []})
        self.assertEqual(t["positive_distance"]["of"], "distance")
        self.assertEqual(t["positive_distance"]["where"], ["wr1"])
        self.assertEqual(t["size_select"]["items"], ["distance", "label"])
        self.assertEqual(t["coordinates"]["of"],
                         {"aggregate": "list", "lo": 1, "hi": 3,
                          "of": "distance"})

    def test_entities(self):
        e = self.d["entities"]
        self.assertTrue(e["item"]["abstract"])
        self.assertEqual(e["point"]["supertypes"], ["item"])
        self.assertEqual(e["both"]["supertypes"], ["relation", "property"])
        self.assertEqual(e["tagged"]["attributes"][0],
                         {"name": "tag", "type": "label", "optional": True})
        self.assertEqual(e["point"]["inverse"][0]["for"], "part")
        self.assertEqual(e["line"]["derived"][0]["name"], "length_of")

    def test_redeclaration_names_the_original(self):
        (dims,) = self.d["entities"]["metre"]["derived"]
        self.assertEqual(dims["name"], "dims")
        self.assertEqual(dims["redeclares"], "unit")

    def test_output_is_deterministic(self):
        with tempfile.TemporaryDirectory() as a, \
                tempfile.TemporaryDirectory() as b:
            S.run(S.exp2json(), S.SCHEMAS["config_control_design"], a)
            S.run(S.exp2json(), S.SCHEMAS["config_control_design"], b)
            name = "config_control_design.json"
            self.assertEqual((Path(a) / name).read_bytes(),
                             (Path(b) / name).read_bytes())


class Interfaces(unittest.TestCase):
    """A file with several schemas gives one description each; USE and
    REFERENCE are recorded, and borrowed names are qualified."""

    SOURCE = """
    SCHEMA base_schema;
      TYPE label = STRING; END_TYPE;
      ENTITY named; name : label; END_ENTITY;
    END_SCHEMA;
    SCHEMA app_schema;
      USE FROM base_schema (named);
      REFERENCE FROM base_schema (label AS text);
      ENTITY widget SUBTYPE OF (named); note : text; END_ENTITY;
    END_SCHEMA;
    """

    def test_two_schemas(self):
        if S.exp2json() is None:
            self.skipTest("exp2json not found: set EXP2JSON")
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "two.exp"
            src.write_text(self.SOURCE)
            written = S.run(S.exp2json(), src, tmp)
            self.assertEqual(sorted(Path(w).name for w in written),
                             ["app_schema.json", "base_schema.json"])
            app = json.loads((Path(tmp) / "app_schema.json").read_text())
        self.assertEqual(app["interface"], [
            {"use": "base_schema", "items": [{"name": "named"}]},
            {"reference": "base_schema",
             "items": [{"name": "label", "as": "text"}]}])
        widget = app["entities"]["widget"]
        self.assertEqual(widget["supertypes"], ["base_schema.named"])
        self.assertEqual(widget["attributes"][0]["type"], "base_schema.label")


if __name__ == "__main__":
    unittest.main()
