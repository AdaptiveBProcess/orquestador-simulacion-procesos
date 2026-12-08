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


class TrainerModelIoTests(unittest.TestCase):
    def test_find_embeddings_valid_and_invalid_suffixes(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            (folder / "ac_log.emb").write_bytes(b"x")
            (folder / "rl_log.emb").write_bytes(b"y")
            self.assertEqual(
                model_io.find_embeddings(folder),
                (folder / "ac_log.emb", folder / "rl_log.emb"),
            )

            (folder / "rl_other.emb").write_bytes(b"z")
            with self.assertRaises(model_io.TrainerOutputError):
                model_io.find_embeddings(folder)

    def test_find_embeddings_empty_and_missing_role(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            (folder / "ac_log.emb").write_bytes(b"")
            (folder / "rl_log.emb").write_bytes(b"x")
            with self.assertRaises(model_io.TrainerOutputError):
                model_io.find_embeddings(folder)

            (folder / "ac_log.emb").write_bytes(b"x")
            (folder / "rl_log.emb").unlink()
            with self.assertRaises(model_io.TrainerOutputError):
                model_io.find_embeddings(folder)

    def test_find_embeddings_different_suffixes(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            (folder / "ac_a.emb").write_bytes(b"x")
            (folder / "rl_b.emb").write_bytes(b"y")
            with self.assertRaises(model_io.TrainerOutputError):
                model_io.find_embeddings(folder)

    def create_package(self, folder, include_h5=True, duplicate_h5=False, include_scale=True):
        if include_h5:
            (folder / "model.h5").write_bytes(b"x")
        if duplicate_h5:
            (folder / "other.h5").write_bytes(b"y")
        parameters = folder / "parameters"
        parameters.mkdir()
        values = {
            "index_ac": {},
            "index_rl": {},
            "max_trace_size": 1,
            "model_type": "lstm",
        }
        if include_scale:
            values["scale_args"] = {}
        (parameters / "model_parameters.json").write_text(json.dumps(values), encoding="utf-8")
        (parameters / "test_log.csv").write_text("caseid\n1\n", encoding="utf-8")
        (parameters / "log_ASIS.csv").write_text("test\n", encoding="utf-8")

    def test_inspect_model_package_missing_scale_args(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            self.create_package(folder, include_scale=False)
            with self.assertRaises(model_io.TrainerOutputError) as caught:
                model_io.inspect_model_package(folder)
            self.assertIn("scale_args", str(caught.exception))

    def test_inspect_model_package_rejects_two_h5(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            self.create_package(folder, duplicate_h5=True)
            with self.assertRaises(model_io.TrainerOutputError):
                model_io.inspect_model_package(folder)

    def test_inspect_model_package_valid(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            self.create_package(folder)
            info = model_io.inspect_model_package(folder)
            self.assertEqual(info["model_file"], folder / "model.h5")
            self.assertIn("parameters", info)
            self.assertEqual(info["test_log"], folder / "parameters" / "test_log.csv")
            self.assertEqual(info["asis_log"], folder / "parameters" / "log_ASIS.csv")


if __name__ == "__main__":
    unittest.main()
