import json
import tempfile
import unittest
from pathlib import Path

from components.predictor.tool import model_io


class PredictorModelIoTests(unittest.TestCase):
    def create_package(self, folder, include_h5=True, include_scale=True, duplicate_asis=False):
        if include_h5:
            (folder / "model.h5").write_bytes(b"x")
        parameters = folder / "parameters"
        parameters.mkdir()
        values = {
            "index_ac": {"start": "start", "end": "end", "A": "A", "B": "B"},
            "index_rl": {"start": "start", "R": "R"},
            "max_trace_size": 10,
            "model_type": "lstm",
        }
        if include_scale:
            values["scale_args"] = {}
        (parameters / "model_parameters.json").write_text(json.dumps(values), encoding="utf-8")
        (parameters / "test_log.csv").write_text("caseid\n1\n1\n2\n", encoding="utf-8")
        (parameters / "log_ASIS.csv").write_text("test\n", encoding="utf-8")
        if duplicate_asis:
            (parameters / "other_ASIS.csv").write_text("test\n", encoding="utf-8")

    def test_inspect_model_valid(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            self.create_package(folder)
            info = model_io.inspect_model(folder)
            self.assertEqual(info["model_file"], "model.h5")
            self.assertEqual(info["activities"], ["A", "B"])
            self.assertEqual(info["test_cases"], 2)

    def test_inspect_model_missing_scale_args(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            self.create_package(folder, include_scale=False)
            with self.assertRaises(model_io.ModelPackageError) as caught:
                model_io.inspect_model(folder)
            self.assertIn("scale_args", str(caught.exception))

    def test_inspect_model_without_h5(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            self.create_package(folder, include_h5=False)
            with self.assertRaises(model_io.ModelPackageError):
                model_io.inspect_model(folder)

    def test_inspect_model_rejects_two_asis_csv(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            self.create_package(folder, duplicate_asis=True)
            with self.assertRaises(model_io.ModelPackageError):
                model_io.inspect_model(folder)


if __name__ == "__main__":
    unittest.main()
