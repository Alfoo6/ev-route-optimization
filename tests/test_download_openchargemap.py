"""Proves hermètiques: xarxa simulada, .env i totes les sortides temporals."""

from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import hashlib
from http.client import IncompleteRead
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, call, patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
spec = importlib.util.spec_from_file_location(
    "download_openchargemap", SCRIPTS / "04_download_openchargemap.py"
)
downloader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(downloader)


def payload(*ids):
    return json.dumps([{"ID": identifier} for identifier in ids]).encode()


def response(body):
    result = MagicMock()
    result.__enter__.return_value.read.return_value = body
    return result


class DownloadOpenChargeMapTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="ev-ocm-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.output = self.root / "raw/run"
        self.env = self.root / ".env"
        for patcher in (
            patch.object(downloader, "OUTPUT_PATH", self.output),
            patch.object(downloader, "ENV_PATH", self.env),
            patch.dict(os.environ, {}, clear=True),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        # Una crida no preparada falla localment; mai no arriba a la xarxa.
        network = patch.object(downloader, "urlopen", side_effect=AssertionError("Xarxa no preparada"))
        self.network = network.start()
        self.addCleanup(network.stop)
        sleeping = patch.object(downloader.time, "sleep")
        self.sleep = sleeping.start()
        self.addCleanup(sleeping.stop)

    def pages(self, *bodies):
        self.network.side_effect = [response(body) for body in bodies]

    def download(self, **kwargs):
        return downloader.download_pois(api_key="test-key", **kwargs)

    def manifest(self):
        return json.loads((self.output / "manifest.json").read_text(encoding="utf-8"))

    def assert_unpublished(self):
        self.assertFalse(self.output.exists())
        if self.output.parent.exists():
            self.assertEqual(list(self.output.parent.iterdir()), [])

    def test_download_preserves_original_bytes_and_records_provenance(self):
        body = b'[\n {"ID": 1, "UsageCost": null, "Connections": [{"PowerKW": 22.00}]}\n]\n'
        terminal = b"[ ]\n"
        self.pages(body, terminal)
        self.assertEqual(self.download(timeout=10), 1)
        self.assertEqual((self.output / "page_0001.json").read_bytes(), body)
        self.assertEqual((self.output / "page_0002.json").read_bytes(), terminal)
        manifest = self.manifest()
        self.assertEqual(manifest["total_unique_pois"], 1)
        self.assertEqual(manifest["http_requests"], 2)
        self.assertTrue(manifest["terminal_empty_page"])
        self.assertEqual(manifest["pages"][0]["sha256"], hashlib.sha256(body).hexdigest())
        self.assertEqual(manifest["pages"][-1]["records"], 0)
        self.assertNotIn("test-key", json.dumps(manifest))
        request = self.network.call_args_list[0].args[0]
        query = parse_qs(urlsplit(request.full_url).query)
        self.assertEqual(query, {
            "output": ["json"], "countrycode": ["ES"], "maxresults": ["1000"],
            "sortby": ["id_asc"], "greaterthanid": ["0"],
            "compact": ["false"], "verbose": ["true"],
        })
        self.assertNotIn("test-key", request.full_url)
        self.assertEqual(request.get_header("X-api-key"), "test-key")
        self.assertEqual(request.get_header("User-agent"), "ev-route-optimization/1.0")
        self.assertEqual(self.network.call_args.kwargs, {"timeout": 10})

    def test_pagination_continues_after_short_pages_and_stops_only_on_empty(self):
        self.pages(payload(2, 5), payload(9), payload(11), b"[]")
        self.assertEqual(self.download(page_size=2), 4)
        cursors = [parse_qs(urlsplit(c.args[0].full_url).query)["greaterthanid"][0]
                   for c in self.network.call_args_list]
        self.assertEqual(cursors, ["0", "5", "9", "11"])
        self.assertEqual(self.sleep.call_args_list, [call(1.0)] * 3)

    def test_can_download_more_than_5000_pois(self):
        batches = [payload(*range(start, start + 1000)) for start in range(1, 6001, 1000)]
        self.pages(*batches, b"[]")
        self.assertEqual(self.download(), 6000)
        self.assertEqual(self.network.call_count, 7)
        self.assertEqual(self.manifest()["total_unique_pois"], 6000)

    def test_duplicate_within_a_page_is_rejected_without_deduplication(self):
        self.pages(payload(1, 1))
        with self.assertRaisesRegex(downloader.DownloadError, "duplicat"):
            self.download()
        self.assert_unpublished()

    def test_duplicate_between_pages_is_rejected(self):
        self.pages(payload(1, 2), payload(2, 3))
        with self.assertRaisesRegex(downloader.DownloadError, "duplicat"):
            self.download(page_size=2)
        self.assert_unpublished()

    def test_unsorted_ids_and_cursor_not_advancing_are_rejected(self):
        for batches in [(payload(2, 1),), (payload(2, 3), payload(1))]:
            with self.subTest(batches=batches):
                self.pages(*batches)
                with self.assertRaisesRegex(downloader.DownloadError, "cursor"):
                    self.download(page_size=2)
                self.assert_unpublished()

    def test_invalid_json_and_shape_are_rejected_without_echoing_the_body(self):
        for body in [b"secret-response-not-json", b'{"ID": 1}', b"\xff"]:
            with self.subTest(body=body):
                self.pages(body)
                with self.assertRaises(downloader.DownloadError) as error:
                    self.download()
                self.assertNotIn("secret-response", str(error.exception))
                self.assert_unpublished()

    def test_missing_or_invalid_poi_ids_are_rejected(self):
        for row in [{}, {"ID": None}, {"ID": "1"}, {"ID": True}, {"ID": 0}, {"ID": -1}, 1]:
            with self.subTest(row=row):
                self.pages(json.dumps([row]).encode())
                with self.assertRaisesRegex(downloader.DownloadError, "ID enter"):
                    self.download()
                self.assert_unpublished()

    def test_initial_empty_response_is_not_accepted_as_spanish_coverage(self):
        self.pages(b"[]")
        with self.assertRaisesRegex(downloader.DownloadError, "zero POI"):
            self.download()
        self.assert_unpublished()

    def test_api_exceeding_page_size_is_rejected(self):
        self.pages(payload(1, 2, 3))
        with self.assertRaisesRegex(downloader.DownloadError, "maxresults"):
            self.download(page_size=2)
        self.assert_unpublished()

    def test_explicit_non_spanish_country_is_rejected(self):
        self.pages(b'[{"ID": 1, "AddressInfo": {"Country": {"ISOCode": "FR"}}}]')
        with self.assertRaisesRegex(downloader.DownloadError, "ES"):
            self.download()
        self.assert_unpublished()

    def test_missing_country_metadata_is_preserved(self):
        self.pages(b'[{"ID": 1, "AddressInfo": null}]', b"[]")
        self.assertEqual(self.download(), 1)

    def test_request_budget_prevents_publishing_partial_coverage(self):
        self.pages(payload(1))
        with self.assertRaisesRegex(downloader.DownloadError, "cobertura"):
            self.download(max_requests=1)
        self.assertEqual(self.network.call_count, 1)
        self.assert_unpublished()

    def test_existing_directory_or_file_is_never_overwritten_or_queried(self):
        for directory in [False, True]:
            with self.subTest(directory=directory):
                destination = self.root / ("existing-dir" if directory else "existing-file")
                if directory:
                    destination.mkdir()
                    protected = destination / "original.json"
                else:
                    protected = destination
                protected.write_bytes(b"original")
                with self.assertRaises(FileExistsError):
                    downloader.download_pois(destination, api_key="test-key")
                self.assertEqual(protected.read_bytes(), b"original")
        self.network.assert_not_called()

    def test_destination_created_during_download_is_preserved(self):
        def concurrent_writer(*args, **kwargs):
            self.output.mkdir()
            (self.output / "existing.json").write_bytes(b"original")
            return response(b"[]")
        self.network.side_effect = lambda *a, **kw: (
            response(payload(1)) if self.network.call_count == 1 else concurrent_writer()
        )
        with self.assertRaises(FileExistsError):
            self.download()
        self.assertEqual((self.output / "existing.json").read_bytes(), b"original")
        self.assertEqual(list(self.output.parent.iterdir()), [self.output])

    def test_missing_api_key_uses_only_temporary_env_and_no_network(self):
        with self.assertRaisesRegex(downloader.DownloadError, "Falta OPENCHARGEMAP_API_KEY"):
            downloader.download_pois()
        self.network.assert_not_called()
        self.assert_unpublished()

    def test_api_key_is_read_from_temporary_dotenv(self):
        self.env.write_text('# local\nOTHER=x\nOPENCHARGEMAP_API_KEY="dotenv-key"\n', encoding="utf-8")
        self.pages(payload(1), b"[]")
        self.assertEqual(downloader.download_pois(), 1)
        self.assertEqual(self.network.call_args.args[0].get_header("X-api-key"), "dotenv-key")
        self.assertNotIn("dotenv-key", json.dumps(self.manifest()))

    def test_environment_key_has_priority_and_empty_key_fails(self):
        self.env.write_text("OPENCHARGEMAP_API_KEY=dotenv-key\n", encoding="utf-8")
        with patch.dict(os.environ, {"OPENCHARGEMAP_API_KEY": "environment-key"}):
            self.assertEqual(downloader._read_api_key(), "environment-key")
        self.env.write_text("OPENCHARGEMAP_API_KEY='  '\n", encoding="utf-8")
        self.assertIsNone(downloader._read_api_key())

    def test_invalid_dotenv_encoding_fails_without_network_or_secret_output(self):
        self.env.write_bytes(b"\xffsecret-key")
        with self.assertRaisesRegex(downloader.DownloadError, "UTF-8") as error:
            downloader.download_pois()
        self.assertNotIn("secret-key", str(error.exception))
        self.network.assert_not_called()
        self.assert_unpublished()

    def test_invalid_key_header_is_rejected_without_echoing_it(self):
        with self.assertRaisesRegex(downloader.DownloadError, "Format de clau"):
            downloader.download_pois(api_key="secret\ninvalid")
        self.network.assert_not_called()

    def test_http_authentication_and_client_errors_are_not_retried(self):
        for status in [400, 401, 403, 404]:
            with self.subTest(status=status):
                self.network.reset_mock()
                self.network.side_effect = HTTPError("unused", status, "secret-key", {}, None)
                with self.assertRaisesRegex(downloader.DownloadError, str(status)) as error:
                    self.download()
                self.assertNotIn("secret-key", str(error.exception))
                self.assertEqual(self.network.call_count, 1)
                self.assert_unpublished()

    def test_rate_limit_honours_retry_after_and_retry_uses_same_cursor(self):
        self.network.side_effect = [
            HTTPError("unused", 429, "limited", {"Retry-After": "5"}, None),
            response(payload(1)), response(b"[]"),
        ]
        self.assertEqual(self.download(), 1)
        self.assertEqual(self.sleep.call_args_list, [call(5.0), call(1.0)])
        self.assertEqual(self.network.call_args_list[0].args[0].full_url,
                         self.network.call_args_list[1].args[0].full_url)
        self.assertEqual(self.manifest()["http_requests"], 3)

    def test_retry_after_http_date_is_supported_and_long_delays_abort(self):
        now = datetime(2026, 11, 30, tzinfo=timezone.utc)
        date = format_datetime(now + timedelta(seconds=30), usegmt=True)
        with patch.object(downloader, "datetime") as clock:
            clock.now.return_value = now
            self.assertEqual(downloader._retry_delay(date, 0), 30)
        self.network.side_effect = HTTPError("unused", 429, "limited", {"Retry-After": "120"}, None)
        with self.assertRaisesRegex(downloader.DownloadError, "Retry-After"):
            self.download()
        self.assertEqual(self.network.call_count, 1)
        self.assert_unpublished()

    def test_transient_server_and_network_errors_can_recover(self):
        for error in [HTTPError("unused", 503, "unavailable", {}, None), URLError("secret"), TimeoutError()]:
            with self.subTest(error=type(error).__name__):
                self.network.side_effect = [error, response(payload(1)), response(b"[]")]
                destination = self.root / f"recovery-{type(error).__name__}"
                self.assertEqual(self.download(output_path=destination), 1)

    def test_incomplete_response_body_is_retried_without_saving_partial_bytes(self):
        broken = response(b"")
        broken.__enter__.return_value.read.side_effect = IncompleteRead(b"partial", 10)
        self.network.side_effect = [broken, response(payload(1)), response(b"[]")]
        self.assertEqual(self.download(), 1)
        self.assertEqual((self.output / "page_0001.json").read_bytes(), payload(1))
        self.assertEqual(self.manifest()["http_requests"], 3)

    def test_disk_write_failure_never_publishes_a_dataset(self):
        self.pages(payload(1))
        with patch.object(Path, "write_bytes", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.download()
        self.assert_unpublished()

    def test_retry_exhaustion_cleans_staging(self):
        self.network.side_effect = URLError("do-not-echo")
        with self.assertRaisesRegex(downloader.DownloadError, "intents esgotats") as error:
            self.download()
        self.assertNotIn("do-not-echo", str(error.exception))
        self.assertEqual(self.network.call_count, 3)
        self.assertEqual(self.sleep.call_args_list, [call(1.0), call(2.0)])
        self.assert_unpublished()

    def test_retry_attempts_count_towards_global_request_budget(self):
        self.network.side_effect = URLError("unavailable")
        with self.assertRaisesRegex(downloader.DownloadError, "Límit de peticions"):
            self.download(max_requests=2)
        self.assertEqual(self.network.call_count, 2)
        self.assert_unpublished()

    def test_failure_on_later_page_never_publishes_partial_dataset(self):
        self.network.side_effect = [response(payload(1)), HTTPError("unused", 403, "denied", {}, None)]
        with self.assertRaises(downloader.DownloadError):
            self.download()
        self.assert_unpublished()

    def test_invalid_options_fail_before_any_request(self):
        for options in [
            {"page_size": 0}, {"page_size": True}, {"max_requests": -1},
            {"max_attempts": 0}, {"max_attempts": 6}, {"timeout": 0},
            {"timeout": float("nan")}, {"request_interval": 0},
            {"request_interval": float("inf")},
        ]:
            with self.subTest(options=options):
                with self.assertRaises(downloader.DownloadError):
                    self.download(**options)
                self.assert_unpublished()
        self.network.assert_not_called()

    def test_cli_success_and_failure_exit_codes_without_secret_output(self):
        self.env.write_text("OPENCHARGEMAP_API_KEY=dotenv-key\n", encoding="utf-8")
        self.pages(payload(1), b"[]")
        with patch("sys.stdout", new_callable=io.StringIO) as stdout:
            self.assertEqual(downloader.main([]), 0)
        self.assertIn("1 POI", stdout.getvalue())
        with patch("sys.stderr", new_callable=io.StringIO) as stderr:
            self.assertEqual(downloader.main([]), 1)
        self.assertNotIn("dotenv-key", stdout.getvalue() + stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
