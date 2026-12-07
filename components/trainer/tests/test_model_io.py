import json
import tempfile
import unittest
from pathlib import Path

from components.trainer.tool import model_io


class NormalizeAsisLogNameTests(unittest.TestCase):
    def test_renames_legacy_training_filename_to_artifact_log_name(self):
        with tempfile.TemporaryDirectory() as temporary:
            package = Path(temporary)
            parameters = package / "parameters"
            parameters.mkdir()
            (package / "model.h5").write_bytes(b"model")
            (parameters / "model_parameters.json").write_text(json.dumps({
                "index_ac": {},
                "index_rl": {},
                "max_trace_size": 1,
                "scale_args": {},
                "model_type": "lstm",
            }), encoding="utf-8")
            (parameters / "test_log.csv").write_text("caseid,task\n", encoding="utf-8")
            legacy_name = parameters / "event_log_ASIS.csv"
            legacy_name.write_text("caseid,task\n", encoding="utf-8")

            info = model_io.normalize_asis_log_name(package, "PurchasingExample")

            expected_name = parameters / "PurchasingExample_ASIS.csv"
            self.assertTrue(expected_name.is_file())
            self.assertFalse(legacy_name.exists())
            self.assertEqual(expected_name, info["asis_log"])
            self.assertEqual([expected_name], list(parameters.glob("*_ASIS.csv")))


if __name__ == "__main__":
    unittest.main()
