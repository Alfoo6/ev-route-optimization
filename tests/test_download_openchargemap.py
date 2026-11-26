"""Proves de la descàrrega Open Charge Map sense accés a la xarxa."""

import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
spec = importlib.util.spec_from_file_location(
    "download_openchargemap", SCRIPTS / "04_download_openchargemap.py"
)
downloader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(downloader)


class DownloadOpenChargeMapTests(unittest.TestCase):
    def test_download_writes_the_json_response_and_uses_configured_api_url(self):
        payload = b'[{"ID": 1}, {"ID": 2}]'
        response = MagicMock()
        response.__enter__.return_value.read.return_value = payload

        with tempfile.TemporaryDirectory() as directory:
            output_path = Path(directory) / "raw/openchargemap_es.json"
            with patch.object(downloader, "urlopen", return_value=response) as request:
                count = downloader.download_pois(
                    output_path, api_key="test-key", timeout=10
                )

            request_object = request.call_args.args[0]
            self.assertEqual(request_object.full_url, downloader.API_URL)
            self.assertEqual(request_object.get_header("X-api-key"), "test-key")
            self.assertEqual(
                request_object.get_header("User-agent"), "ev-route-optimization/1.0"
            )
            self.assertEqual(request.call_args.kwargs, {"timeout": 10})
            self.assertIn("countrycode=ES", downloader.API_URL)
            self.assertIn("maxresults=5000", downloader.API_URL)
            self.assertEqual(count, 2)
            self.assertEqual(output_path.read_bytes(), payload)

    def test_missing_api_key_fails_before_making_a_request(self):
        with patch.dict(os.environ, {"OPENCHARGEMAP_API_KEY": ""}):
            with patch.object(downloader, "urlopen") as request:
                with self.assertRaisesRegex(RuntimeError, "Falta OPENCHARGEMAP_API_KEY"):
                    downloader.download_pois()
            request.assert_not_called()

    def test_api_key_is_read_from_dotenv_file(self):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b"[]"
        with tempfile.TemporaryDirectory() as directory:
            env_path = Path(directory) / ".env"
            env_path.write_text(
                '# local key\nOPENCHARGEMAP_API_KEY="dotenv-key"\n',
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"OPENCHARGEMAP_API_KEY": ""}):
                with patch.object(downloader, "ENV_PATH", env_path):
                    with patch.object(
                        downloader, "urlopen", return_value=response
                    ) as request:
                        self.assertEqual(downloader.download_pois(), 0)
            self.assertEqual(
                request.call_args.args[0].get_header("X-api-key"), "dotenv-key"
            )

    def test_invalid_json_shape_is_not_saved(self):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"ID": 1}'

        with tempfile.TemporaryDirectory() as directory:
            output_path = Path(directory) / "openchargemap_es.json"
            with patch.object(downloader, "urlopen", return_value=response):
                with self.assertRaisesRegex(ValueError, "no és una llista"):
                    downloader.download_pois(output_path, api_key="test-key")
            self.assertFalse(output_path.exists())


if __name__ == "__main__":
    unittest.main()
