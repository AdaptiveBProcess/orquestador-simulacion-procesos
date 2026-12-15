"""Tests del cargador de .env (orchestrator/agents/providers/env_loader.py).

Sin red, sin archivos reales del repositorio: usa archivos temporales.
"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from orchestrator.agents.providers import env_loader
from orchestrator.agents.providers.env_loader import (
    find_env_file, get_env, load_env, parse_env_file,
)


class ParseEnvFileTests(unittest.TestCase):
    def test_parsea_clave_valor_simple(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text("NVIDIA_API_KEY=nvapi-abc123\n", encoding="utf-8")
            self.assertEqual(parse_env_file(path), {"NVIDIA_API_KEY": "nvapi-abc123"})

    def test_ignora_comentarios_y_lineas_vacias(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text(
                "# comentario\n\n"
                "A=1\n"
                "   # comentario con espacios\n"
                "B=2\n",
                encoding="utf-8",
            )
            self.assertEqual(parse_env_file(path), {"A": "1", "B": "2"})

    def test_quita_comillas_simples_y_dobles(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text('A="con dobles"\nB=\'con simples\'\nC=sin\n', encoding="utf-8")
            data = parse_env_file(path)
            self.assertEqual(data["A"], "con dobles")
            self.assertEqual(data["B"], "con simples")
            self.assertEqual(data["C"], "sin")

    def test_linea_malformada_se_ignora_sin_fallar(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text("ESTA_NO_TIENE_IGUAL\nA=1\n", encoding="utf-8")
            self.assertEqual(parse_env_file(path), {"A": "1"})

    def test_archivo_inexistente_devuelve_vacio(self):
        self.assertEqual(parse_env_file(Path("no/existe/.env")), {})

    def test_valor_con_igual_intermedio_se_conserva(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text("URL=http://x?a=1&b=2\n", encoding="utf-8")
            self.assertEqual(parse_env_file(path)["URL"], "http://x?a=1&b=2")


class FindEnvFileTests(unittest.TestCase):
    def test_encuentra_el_del_repositorio(self):
        """El repositorio real tiene infra/local/.env; debe encontrarlo."""
        path = find_env_file()
        # En el repo de trabajo existe; si este test corre fuera del repo,
        # simplemente no exige nada.
        if path is not None:
            self.assertIn(".env", str(path))

    def test_start_dir_tiene_prioridad(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text("X=1\n", encoding="utf-8")
            encontrado = find_env_file(start_dir=tmp)
            self.assertEqual(Path(encontrado).resolve(), path.resolve())


class LoadEnvTests(unittest.TestCase):
    def test_carga_en_os_environ_sin_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text("ORQ_TEST_VAR=desde_archivo\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("ORQ_TEST_VAR", None)
                cargado = load_env(start_dir=tmp)
                self.assertEqual(Path(cargado).resolve(), path.resolve())
                self.assertEqual(os.environ["ORQ_TEST_VAR"], "desde_archivo")

    def test_entorno_gana_sobre_archivo(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text("ORQ_TEST_VAR=desde_archivo\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"ORQ_TEST_VAR": "desde_entorno"}):
                load_env(start_dir=tmp)
                self.assertEqual(os.environ["ORQ_TEST_VAR"], "desde_entorno")

    def test_override_true_sobrescribe(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text("ORQ_TEST_VAR=desde_archivo\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"ORQ_TEST_VAR": "desde_entorno"}):
                load_env(start_dir=tmp, override=True)
                self.assertEqual(os.environ["ORQ_TEST_VAR"], "desde_archivo")

    def test_sin_env_en_start_dir_cae_al_del_repositorio_o_none(self):
        """Si start_dir no tiene .env, se usa el del repositorio (o None si
        el código corre fuera del repo). Nunca lanza error."""
        with tempfile.TemporaryDirectory() as tmp:  # dir vacío, sin .env
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("ORQ_TEST_VAR", None)
                resultado = load_env(start_dir=tmp)
                # En el repo real encuentra infra/local/.env; fuera, None.
                self.assertTrue(resultado is None or Path(resultado).is_file())


class GetEnvTests(unittest.TestCase):
    def test_get_env_lee_desde_archivo(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text("ORQ_GETENV_TEST=valor_env\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("ORQ_GETENV_TEST", None)
                self.assertEqual(get_env("ORQ_GETENV_TEST", start_dir=tmp), "valor_env")

    def test_get_env_default_si_no_existe(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(
                get_env("ORQ_NO_EXISTE_NI_EN_NINGUN_LADO", default="fallback", start_dir=tmp),
                "fallback",
            )


class NvidiaProviderEnvIntegrationTests(unittest.TestCase):
    """La API key del NvidiaProvider se lee del .env cuando no se pasa directa."""

    def test_api_key_desde_env_file(self):
        from orchestrator.agents.providers.llm_provider import NvidiaProvider
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text("NVIDIA_API_KEY=nvapi-desde-env\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("NVIDIA_API_KEY", None)
                # get_env busca en la raíz del repo; simulamos parcheando find_env_file
                with mock.patch.object(env_loader, "find_env_file",
                                       return_value=path):
                    proveedor = NvidiaProvider()
                    self.assertEqual(proveedor.api_key, "nvapi-desde-env")

    def test_argumento_gana_sobre_env(self):
        from orchestrator.agents.providers.llm_provider import NvidiaProvider
        with mock.patch.dict(os.environ, {"NVIDIA_API_KEY": "nvapi-entorno"}):
            proveedor = NvidiaProvider(api_key="nvapi-directo")
            self.assertEqual(proveedor.api_key, "nvapi-directo")


if __name__ == "__main__":
    unittest.main()