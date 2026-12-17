import importlib
import io
import os
import shlex
import stat
import subprocess
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

import requests

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def _ensure_optional_stub(module_name: str, attrs: dict | None = None) -> None:
    try:
        importlib.import_module(module_name)
    except ModuleNotFoundError:
        stub = types.ModuleType(module_name)
        for key, value in (attrs or {}).items():
            setattr(stub, key, value)
        sys.modules.setdefault(module_name, stub)


_ensure_optional_stub("srt_equalizer", {"equalize_srt_file": lambda *a, **kw: None})
_ensure_optional_stub("termcolor", {"colored": lambda text, *a, **kw: text})
_ensure_optional_stub("ollama", {"Client": object})
_ensure_optional_stub("yagmail", {"SMTP": object})

import news_pipeline
import utils
from classes.Outreach import Outreach
from news.fetcher import fetch_rss
from news_pipeline import NewsPipeline


def _build_zip_bytes(entries: list[tuple[str, bytes, int | None]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data, external_attr in entries:
            info = zipfile.ZipInfo(name)
            if external_attr is not None:
                info.external_attr = external_attr
            zf.writestr(info, data)
    return buf.getvalue()


class NewsPipelineSecurityTests(unittest.TestCase):
    def _build_pipeline(self, sources: list[str] | None = None) -> NewsPipeline:
        config = {
            "enabled": True,
            "max_article_age_hours": 9999,
            "max_candidates_per_source": 3,
            "max_selected_articles": 3,
            "use_llm_scoring": False,
            "sources": sources or ["theverge"],
            "priority_keywords": ["ai"],
            "scoring_weights": {
                "public_interest": 0.35,
                "realism": 0.30,
                "llm": 0.25,
                "keyword": 0.10,
            },
        }
        pipeline = NewsPipeline(session=Mock(), config=config)
        pipeline.processed_urls = set()
        return pipeline

    def test_get_propagates_ssl_error_without_disabling_verification(self) -> None:
        pipeline = self._build_pipeline()
        pipeline.session.get.side_effect = requests.exceptions.SSLError("bad cert")

        with patch.object(
            requests.packages.urllib3, "disable_warnings"
        ) as mock_disable_warnings:
            with self.assertRaises(requests.exceptions.SSLError):
                pipeline._get("https://example.com/feed.xml")

        pipeline.session.get.assert_called_once_with(
            "https://example.com/feed.xml", timeout=20
        )
        mock_disable_warnings.assert_not_called()

    def test_get_rejects_non_http_or_missing_host_urls(self) -> None:
        pipeline = self._build_pipeline()
        invalid_urls = [
            "file:///etc/passwd",
            "ftp://example.com/feed.xml",
            "javascript:alert(1)",
            "https://",
            "",
            None,
        ]

        for bad_url in invalid_urls:
            with self.subTest(url=bad_url):
                with self.assertRaises(ValueError):
                    pipeline._get(bad_url)  # type: ignore[arg-type]

        pipeline.session.get.assert_not_called()

    def test_collect_ranked_articles_logs_and_skips_ssl_failure_without_retry(self) -> None:
        pipeline = self._build_pipeline(sources=["theverge"])
        pipeline.session.get.side_effect = requests.exceptions.SSLError("expired cert")

        with patch.object(news_pipeline, "warning") as mock_warning, patch.object(
            news_pipeline, "save_latest_news_candidates"
        ) as mock_save:
            articles = pipeline.collect_ranked_articles()

        expected_urls = [
            NewsPipeline.SOURCE_CONFIG["theverge"]["rss"],
            NewsPipeline.SOURCE_CONFIG["theverge"]["homepage"],
        ]
        called_urls = [call.args[0] for call in pipeline.session.get.call_args_list]
        self.assertEqual(articles, [])
        self.assertEqual(called_urls, expected_urls)
        for call in pipeline.session.get.call_args_list:
            self.assertNotIn("verify", call.kwargs)
        self.assertEqual(mock_warning.call_count, len(expected_urls))
        mock_save.assert_called_once_with([])


class RssFetcherSecurityTests(unittest.TestCase):
    def test_fetch_rss_rejects_non_http_and_file_urls_before_urlopen(self) -> None:
        invalid_urls = [
            "file:///etc/passwd",
            "ftp://example.com/rss.xml",
            "data:text/xml,<rss/>",
            "http://",
            "",
            123,
        ]

        with patch("urllib.request.urlopen") as mock_urlopen:
            for bad_url in invalid_urls:
                with self.subTest(url=bad_url):
                    with self.assertRaises(ValueError):
                        fetch_rss(
                            bad_url,  # type: ignore[arg-type]
                            source_id="s",
                            source_name="S",
                            source_tier="tier",
                        )
            mock_urlopen.assert_not_called()

    def test_fetch_rss_allows_http_and_https_urls(self) -> None:
        rss_xml = b"""<?xml version="1.0"?>
        <rss><channel>
          <item>
            <title>Test Title</title>
            <link>https://example.com/post</link>
            <description>Summary</description>
          </item>
        </channel></rss>"""

        for url in ("https://example.com/rss.xml", "http://example.com/rss.xml"):
            mock_response = Mock()
            mock_response.read.return_value = rss_xml
            mock_cm = Mock()
            mock_cm.__enter__ = Mock(return_value=mock_response)
            mock_cm.__exit__ = Mock(return_value=False)

            with self.subTest(url=url):
                with patch("urllib.request.urlopen", return_value=mock_cm) as mock_urlopen, patch(
                    "news.fetcher.time.sleep"
                ):
                    articles = fetch_rss(
                        url,
                        source_id="src",
                        source_name="Source",
                        source_tier="official_primary",
                    )

                self.assertEqual(len(articles), 1)
                self.assertEqual(articles[0]["url"], "https://example.com/post")
                mock_urlopen.assert_called_once()


class SafeZipAndDownloadSecurityTests(unittest.TestCase):
    def test_safe_extract_zip_rejects_malicious_entries_fail_closed(self) -> None:
        symlink_attr = (stat.S_IFLNK | 0o777) << 16
        malicious_entries = [
            ("", b"x", None),
            ("../evil.mp3", b"x", None),
            ("..\\evil.mp3", b"x", None),
            ("sub/../../evil.mp3", b"x", None),
            ("/abs/evil.mp3", b"x", None),
            ("\\abs\\evil.mp3", b"x", None),
            ("C:evil.mp3", b"x", None),
            ("C:\\evil.mp3", b"x", None),
            ("symlink.mp3", b"/etc/passwd", symlink_attr),
        ]

        for entry_name, data, ext_attr in malicious_entries:
            with self.subTest(entry=entry_name):
                with tempfile.TemporaryDirectory() as tmpdir:
                    dest_dir = Path(tmpdir) / "dest"
                    dest_dir.mkdir()
                    raw_zip = _build_zip_bytes(
                        [
                            ("good.mp3", b"valid-audio", None),
                            (entry_name, data, ext_attr),
                        ]
                    )
                    with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
                        with self.assertRaises(ValueError):
                            utils.safe_extract_zip(zf, dest_dir)

                    # Fail-closed: valid entry before the malicious one must not be written.
                    self.assertEqual(list(dest_dir.rglob("*")), [])

    def test_safe_extract_zip_extracts_valid_entries_and_respects_extension_filter(self) -> None:
        raw_zip = _build_zip_bytes(
            [
                ("pack/", b"", None),
                ("pack/track.mp3", b"mp3data", None),
                ("pack/README.txt", b"readme", None),
            ]
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            dest_dir = Path(tmpdir) / "songs"
            dest_dir.mkdir()
            with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf, patch.object(
                utils, "warning"
            ) as mock_warning:
                extracted = utils.safe_extract_zip(
                    zf, dest_dir, allowed_extensions=(".mp3",)
                )

            self.assertEqual(extracted, [(dest_dir / "pack" / "track.mp3").resolve()])
            self.assertEqual((dest_dir / "pack" / "track.mp3").read_bytes(), b"mp3data")
            self.assertFalse((dest_dir / "pack" / "README.txt").exists())
            mock_warning.assert_called_once()

    def test_fetch_songs_rejects_non_http_url_before_requests_get(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(utils, "ROOT_DIR", tmpdir), patch.object(
                utils, "get_zip_url", return_value="file:///tmp/songs.zip"
            ), patch.object(utils, "DEFAULT_SONG_ARCHIVE_URLS", []), patch.object(
                utils, "info"
            ), patch.object(utils, "warning") as mock_warning, patch.object(
                utils, "error"
            ) as mock_error, patch("requests.get") as mock_get:
                utils.fetch_songs()

            mock_get.assert_not_called()
            mock_warning.assert_called()
            mock_error.assert_called()

    def test_fetch_songs_rejects_poisoned_zip_and_cleans_up_archive(self) -> None:
        raw_zip = _build_zip_bytes(
            [
                ("good.mp3", b"audio", None),
                ("..\\escape.mp3", b"evil", None),
            ]
        )
        mock_response = Mock()
        mock_response.content = raw_zip
        mock_response.raise_for_status = Mock()

        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(utils, "ROOT_DIR", tmpdir), patch.object(
                utils, "get_zip_url", return_value="https://example.com/songs.zip"
            ), patch.object(utils, "DEFAULT_SONG_ARCHIVE_URLS", []), patch.object(
                utils, "info"
            ), patch.object(utils, "warning"), patch.object(
                utils, "error"
            ) as mock_error, patch("requests.get", return_value=mock_response):
                utils.fetch_songs()

            songs_dir = Path(tmpdir) / "Songs"
            self.assertEqual(list(songs_dir.rglob("*")), [])
            self.assertFalse((Path(tmpdir) / "escape.mp3").exists())
            mock_error.assert_called_once()

    def test_fetch_songs_extracts_safe_audio_only(self) -> None:
        raw_zip = _build_zip_bytes(
            [
                ("song.mp3", b"audio-bytes", None),
                ("notes.txt", b"ignore", None),
            ]
        )
        mock_response = Mock()
        mock_response.content = raw_zip
        mock_response.raise_for_status = Mock()

        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(utils, "ROOT_DIR", tmpdir), patch.object(
                utils, "get_zip_url", return_value="https://example.com/songs.zip"
            ), patch.object(utils, "DEFAULT_SONG_ARCHIVE_URLS", []), patch.object(
                utils, "info"
            ), patch.object(utils, "warning"), patch.object(
                utils, "success"
            ) as mock_success, patch.object(utils, "error") as mock_error, patch(
                "requests.get", return_value=mock_response
            ):
                utils.fetch_songs()

            songs_dir = Path(tmpdir) / "Songs"
            self.assertEqual((songs_dir / "song.mp3").read_bytes(), b"audio-bytes")
            self.assertFalse((songs_dir / "notes.txt").exists())
            self.assertFalse((songs_dir / "songs.zip").exists())
            mock_success.assert_called_once()
            mock_error.assert_not_called()

    def test_outreach_unzip_file_validates_url_http_status_and_zip_entries(self) -> None:
        outreach = Outreach.__new__(Outreach)

        # 1. Reject non-http(s) URL before making network call
        with patch("classes.Outreach.requests.get") as mock_get:
            with self.assertRaises(ValueError):
                outreach.unzip_file("file:///tmp/scraper.zip")
            mock_get.assert_not_called()

        # 2. Propagate HTTP error from raise_for_status()
        bad_resp = Mock()
        bad_resp.raise_for_status.side_effect = requests.HTTPError("404 Not Found")
        with patch("classes.Outreach.requests.get", return_value=bad_resp):
            with self.assertRaises(requests.HTTPError):
                outreach.unzip_file("https://example.com/scraper.zip")
        bad_resp.raise_for_status.assert_called_once()

        # 3. Reject traversal/drive/absolute/symlink entries and extract valid archive
        symlink_attr = (stat.S_IFLNK | 0o777) << 16
        for bad_entry, ext_attr in (
            ("../evil", None),
            ("..\\evil", None),
            ("/abs/evil", None),
            ("\\abs\\evil", None),
            ("C:evil", None),
            ("link", symlink_attr),
        ):
            with self.subTest(bad_entry=bad_entry):
                malicious_resp = Mock()
                malicious_resp.content = _build_zip_bytes(
                    [("google-maps-scraper-1/go.mod", b"module test\n", None), (bad_entry, b"x", ext_attr)]
                )
                malicious_resp.raise_for_status = Mock()

                with tempfile.TemporaryDirectory() as tmpdir:
                    prev_cwd = os.getcwd()
                    os.chdir(tmpdir)
                    try:
                        with patch("classes.Outreach.requests.get", return_value=malicious_resp):
                            with self.assertRaises(ValueError):
                                outreach.unzip_file("https://example.com/scraper.zip")
                        self.assertEqual(list(Path(tmpdir).rglob("*")), [])
                    finally:
                        os.chdir(prev_cwd)

        valid_resp = Mock()
        valid_resp.content = _build_zip_bytes(
            [("google-maps-scraper-1/go.mod", b"module scraper\n", None)]
        )
        valid_resp.raise_for_status = Mock()
        with tempfile.TemporaryDirectory() as tmpdir:
            prev_cwd = os.getcwd()
            os.chdir(tmpdir)
            try:
                with patch("classes.Outreach.requests.get", return_value=valid_resp):
                    outreach.unzip_file("https://example.com/scraper.zip")
                self.assertEqual(
                    (Path(tmpdir) / "google-maps-scraper-1" / "go.mod").read_text(encoding="utf-8"),
                    "module scraper\n",
                )
            finally:
                os.chdir(prev_cwd)


class OutreachScraperArgvTests(unittest.TestCase):
    def test_run_scraper_passes_list_and_tuple_directly_without_shlex_split(self) -> None:
        outreach = Outreach.__new__(Outreach)
        weird_output = r'C:\tmp\my "quoted" path\out & results.csv'
        completed = subprocess.CompletedProcess(args=[], returncode=0)

        with patch("classes.Outreach.info"), patch(
            "classes.Outreach.shlex.split",
            side_effect=AssertionError("shlex.split should not be called for sequence args"),
        ), patch("classes.Outreach.subprocess.run", return_value=completed) as mock_run:
            outreach.run_scraper_with_args_for_30_seconds(
                ["-input", "niche.txt", "-results", weird_output], timeout=45
            )
            outreach.run_scraper_with_args_for_30_seconds(
                ("-input", "niche.txt", "-results", weird_output), timeout=45
            )

        self.assertEqual(mock_run.call_count, 2)
        for call in mock_run.call_args_list:
            cmd = call.args[0]
            self.assertEqual(cmd[1:], ["-input", "niche.txt", "-results", weird_output])
            self.assertEqual(call.kwargs["timeout"], 45.0)

    def test_run_scraper_preserves_shlex_split_for_string_args(self) -> None:
        outreach = Outreach.__new__(Outreach)
        completed = subprocess.CompletedProcess(args=[], returncode=0)

        with patch("classes.Outreach.info"), patch(
            "classes.Outreach.shlex.split", wraps=shlex.split
        ) as mock_split, patch(
            "classes.Outreach.subprocess.run", return_value=completed
        ) as mock_run:
            outreach.run_scraper_with_args_for_30_seconds(
                '-input niche.txt -results "out dir/results.csv"', timeout=30
            )

        mock_split.assert_called_once()
        cmd = mock_run.call_args.args[0]
        self.assertEqual(cmd[1:], ["-input", "niche.txt", "-results", "out dir/results.csv"])

    def test_outreach_start_passes_output_path_with_spaces_and_quotes_as_fixed_argv(self) -> None:
        outreach = Outreach.__new__(Outreach)
        outreach.niche = "coffee shops"
        outreach.email_creds = {}
        completed = subprocess.CompletedProcess(args=[], returncode=0)

        with tempfile.TemporaryDirectory() as tmpdir:
            tricky_output = str(Path(tmpdir) / 'sub "dir" \'quoted\'' / "results.csv")
            prev_cwd = os.getcwd()
            os.chdir(tmpdir)
            try:
                with patch.object(outreach, "is_go_installed", return_value=True), patch.object(
                    outreach, "unzip_file"
                ), patch.object(outreach, "build_scraper"), patch(
                    "classes.Outreach.get_google_maps_scraper_zip_url",
                    return_value="https://example.com/scraper.zip",
                ), patch(
                    "classes.Outreach.get_results_cache_path", return_value=tricky_output
                ), patch(
                    "classes.Outreach.get_outreach_message_subject", return_value="Hello"
                ), patch(
                    "classes.Outreach.get_outreach_message_body_file", return_value="body.txt"
                ), patch(
                    "classes.Outreach.get_scraper_timeout", return_value=120
                ), patch(
                    "classes.Outreach.info"
                ), patch(
                    "classes.Outreach.error"
                ), patch(
                    "classes.Outreach.shlex.split",
                    side_effect=AssertionError("Outreach.start must pass fixed argv list"),
                ), patch(
                    "classes.Outreach.subprocess.run", return_value=completed
                ) as mock_run:
                    outreach.start()
            finally:
                os.chdir(prev_cwd)

        mock_run.assert_called_once()
        cmd = mock_run.call_args.args[0]
        self.assertEqual(cmd[1:], ["-input", "niche.txt", "-results", tricky_output])
        self.assertEqual(mock_run.call_args.kwargs["timeout"], 120.0)


if __name__ == "__main__":
    unittest.main()
