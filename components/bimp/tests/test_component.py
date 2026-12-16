import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from components.bimp.adapter import component as bimp_component
from shared.runtime import TaskFailure


class _Context:
    def __init__(self, work_dir):
        self.work_dir = work_dir
        self.params = {
            "total_cases": 20,
            "exclusive": True,
            "normalizar_distribuciones": True,
            "timeout_segundos": 1800,
            "conservar_parcial": True,
        }
        self.inputs = {
            "modelo": {
                "path": work_dir,
                "metadata": {"scenario": "TO-BE", "log_name": "tobe.csv"},
            },
            "fusionado": {
                "path": work_dir,
                "metadata": {"rule": {}},
            },
        }

    def output_dir(self, name):
        path = Path(self.work_dir) / "out" / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def report(self, message):
        pass


class BimpComponentTests(unittest.TestCase):
    def _execute_without_csv(self, work_dir, engine_log):
        context = _Context(str(work_dir))

        def write_prepared_model(_bpmn, _merged, destination, **_kwargs):
            Path(destination).write_text("prepared", encoding="utf-8")
            return {"prosimos": "lognorm", "bimp": "LOGNORMAL"}

        def finish_without_csv(_argv, _cwd, log_path, _timeout, on_tick=None):
            Path(log_path).write_text(engine_log, encoding="utf-8")
            return SimpleNamespace(interrupted=False, timed_out=False, returncode=0)

        with patch.object(
            bimp_component,
            "_resolve",
            return_value=(Path("model.bpmn"), Path("merged.json"), []),
        ), patch.object(
            bimp_component.bimp_model,
            "embed_qbp_simulation",
            side_effect=write_prepared_model,
        ), patch.object(
            bimp_component,
            "run_process",
            side_effect=finish_without_csv,
        ), patch.object(
            bimp_component.bimp_runner,
            "inspect_csv",
            return_value=(False, 0, 0),
        ):
            bimp_component._simulate(context)

    def test_cycle_time_exceeded_is_classified_and_partial_outputs_are_kept(self):
        with tempfile.TemporaryDirectory() as temporary:
            log = (
                "Maximum allowed cycle time exceeded, maximum is 1095 days\n"
                "com.qbpsimulator.engine.exceptions.BPSimulatorException"
            )
            with self.assertRaises(TaskFailure) as caught:
                self._execute_without_csv(Path(temporary), log)

            self.assertEqual(caught.exception.code, "cycle_time_exceeded")
            self.assertIn("1095 días", caught.exception.message)
            self.assertIn("distribución y el calendario", caught.exception.message)
            self.assertIn("resultado", caught.exception.outputs)
            self.assertIn("modelo_bimp", caught.exception.outputs)
            partial_log = Path(temporary) / "out" / "resultado" / "bimp.log"
            self.assertIn("Maximum allowed cycle time exceeded", partial_log.read_text(encoding="utf-8"))

    def test_other_missing_csv_keeps_generic_failure_code(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaises(TaskFailure) as caught:
                self._execute_without_csv(Path(temporary), "NullPointerException")

            self.assertEqual(caught.exception.code, "missing_output")


if __name__ == "__main__":
    unittest.main()
