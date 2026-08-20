import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
SRC_DIR = PROJECT_ROOT / "src"
for path in (str(SCRIPTS_DIR), str(SRC_DIR)):
    if path not in sys.path:
        sys.path.insert(0, path)

import youtube_api_batch_upload as batch  # noqa: E402


class UploadSafety20260810Tests(unittest.TestCase):
    def _paths(self, tmp: Path, article_title: str = "RTX 5090 그래픽카드 국내 출시"):
        video = tmp / "video.mp4"
        video.write_bytes(b"video")
        manifest = tmp / "manifest.json"
        output = tmp / "output.json"
        history = tmp / "upload_history.json"
        lock = tmp / "upload_history.lock"
        history.write_text("[]", encoding="utf-8")
        manifest.write_text(json.dumps([{
            "rank": 1,
            "video_path": str(video),
            "article_title": article_title,
            "article_url": "https://example.com/article",
            "metadata": {"title": article_title, "description": "설명"},
        }], ensure_ascii=False), encoding="utf-8")
        return manifest, output, history, lock

    def _run(self, manifest: Path, output: Path, history: Path, lock: Path, **kwargs):
        with patch.dict(
            os.environ,
            {"ALLOW_PUBLIC_UPLOAD": "1", "ALLOW_UNREVIEWED_UPLOADS": "1"},
            clear=False,
        ):
            return batch.upload_manifest_with_api(
                source_manifest=manifest,
                output_manifest=output,
                visibility=kwargs.pop("visibility", "public"),
                update_history=kwargs.pop("update_history", True),
                update_archive=kwargs.pop("update_archive", False),
                start_label="START",
                done_label="DONE",
            )

    def _uploaded(self, title: str = "RTX 5090 그래픽카드 국내 출시"):
        return {
            "title": title,
            "description": "설명",
            "visibility": "public",
            "video_id": "video123",
            "uploaded_url": "https://youtu.be/video123",
        }

    def test_off_channel_manifest_is_rejected_before_api_call(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            manifest, output, history, lock = self._paths(tmp, "리그스컵 애플 TV서 개막")
            with patch.object(batch, "UPLOAD_HISTORY", history), patch.object(
                batch, "UPLOAD_HISTORY_LOCK", lock
            ), patch.object(batch, "get_youtube_channel_config", return_value={"id": "expected"}), patch.object(
                batch, "upload_video"
            ) as upload_mock:
                with self.assertRaisesRegex(ValueError, "channel policy"):
                    self._run(manifest, output, history, lock)
            upload_mock.assert_not_called()

    def test_blank_nested_article_cannot_hide_off_channel_top_level_title(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            manifest, output, history, lock = self._paths(tmp, "리그스컵 애플 TV서 개막")
            rows = json.loads(manifest.read_text(encoding="utf-8"))
            rows[0]["article"] = {"title": "", "raw_excerpt": "", "description": ""}
            manifest.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
            with patch.object(batch, "UPLOAD_HISTORY", history), patch.object(
                batch, "UPLOAD_HISTORY_LOCK", lock
            ), patch.object(batch, "get_youtube_channel_config", return_value={"id": "expected"}), patch.object(
                batch, "upload_video"
            ) as upload_mock:
                with self.assertRaisesRegex(ValueError, "channel policy"):
                    self._run(manifest, output, history, lock)
            upload_mock.assert_not_called()

    def test_off_channel_baked_script_cannot_be_laundered_by_safe_article_metadata(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            manifest, output, history, lock = self._paths(tmp)
            rows = json.loads(manifest.read_text(encoding="utf-8"))
            rows[0]["script"] = "리그스컵이 애플 TV에서 개막합니다. 우승팀을 댓글로 골라 주세요."
            manifest.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
            with patch.object(batch, "UPLOAD_HISTORY", history), patch.object(
                batch, "UPLOAD_HISTORY_LOCK", lock
            ), patch.object(batch, "get_youtube_channel_config", return_value={"id": "expected"}), patch.object(
                batch, "upload_video"
            ) as upload_mock:
                with self.assertRaisesRegex(ValueError, "channel policy"):
                    self._run(manifest, output, history, lock)
            upload_mock.assert_not_called()

    def test_wearable_article_title_cannot_launder_off_channel_medical_script(self):
        unsafe = {
            "article_title": "Galaxy Watch 9 wearable launch",
            "script": "FDA approves a new diabetes drug treatment",
        }
        with self.assertRaisesRegex(ValueError, "off_channel_medical_regulator"):
            batch.validate_manifest_channel_policy([unsafe])

        legitimate = {
            "article_title": "Galaxy Watch 9 wearable FDA feature launch",
            "script": "Galaxy Watch 9 wearable receives FDA approval for its health feature",
            "metadata": {
                "title": "Galaxy Watch 9 wearable FDA feature",
                "description": "Galaxy Watch wearable health feature receives FDA approval",
            },
        }
        batch.validate_manifest_channel_policy([legitimate])

    def test_nonblank_nested_article_cannot_hide_conflicting_top_level_policy_evidence(self):
        for off_channel_title in ("리그스컵 애플 TV서 개막", "Galaxy Card 결제액 5% 리워드"):
            with self.subTest(title=off_channel_title), tempfile.TemporaryDirectory() as tmpdir:
                tmp = Path(tmpdir)
                manifest, output, history, lock = self._paths(tmp, off_channel_title)
                rows = json.loads(manifest.read_text(encoding="utf-8"))
                rows[0]["article"] = {"title": "RTX 5090 그래픽카드 국내 출시", "raw_excerpt": "IT 하드웨어"}
                manifest.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
                with patch.object(batch, "UPLOAD_HISTORY", history), patch.object(
                    batch, "UPLOAD_HISTORY_LOCK", lock
                ), patch.object(batch, "get_youtube_channel_config", return_value={"id": "expected"}), patch.object(
                    batch, "upload_video"
                ) as upload_mock:
                    with self.assertRaisesRegex(ValueError, "channel policy"):
                        self._run(manifest, output, history, lock)
                upload_mock.assert_not_called()

    def test_nested_wearable_text_cannot_launder_top_level_medical_regulator_story(self):
        for off_channel_title in (
            "FDA approves new diabetes drug treatment",
            "식약처, 새 당뇨병 치료제 승인",
        ):
            with self.subTest(title=off_channel_title), tempfile.TemporaryDirectory() as tmpdir:
                tmp = Path(tmpdir)
                manifest, output, history, lock = self._paths(tmp, off_channel_title)
                rows = json.loads(manifest.read_text(encoding="utf-8"))
                rows[0]["article"] = {"title": "Galaxy Watch launch", "raw_excerpt": "wearable device"}
                manifest.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
                with patch.object(batch, "UPLOAD_HISTORY", history), patch.object(
                    batch, "UPLOAD_HISTORY_LOCK", lock
                ), patch.object(batch, "get_youtube_channel_config", return_value={"id": "expected"}), patch.object(
                    batch, "upload_video"
                ) as upload_mock:
                    with self.assertRaisesRegex(ValueError, "channel policy"):
                        self._run(manifest, output, history, lock)
                upload_mock.assert_not_called()

    def test_corrupt_existing_history_fails_closed_before_api_call(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            manifest, output, history, lock = self._paths(tmp)
            history.write_text("{broken", encoding="utf-8")
            with patch.object(batch, "UPLOAD_HISTORY", history), patch.object(
                batch, "UPLOAD_HISTORY_LOCK", lock
            ), patch.object(batch, "get_youtube_channel_config", return_value={"id": "expected"}), patch.object(
                batch, "upload_video"
            ) as upload_mock:
                with self.assertRaisesRegex(RuntimeError, "upload history"):
                    self._run(manifest, output, history, lock)
            upload_mock.assert_not_called()

    def test_unlisted_upload_is_durable_and_blocks_public_reupload(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            manifest, output, history, lock = self._paths(tmp)
            with patch.object(batch, "UPLOAD_HISTORY", history), patch.object(
                batch, "UPLOAD_HISTORY_LOCK", lock
            ), patch.object(batch, "get_youtube_channel_config", return_value={"id": "expected"}), patch.object(
                batch, "upload_video", return_value=self._uploaded()
            ) as upload_mock:
                first = self._run(
                    manifest, output, history, lock, visibility="unlisted", update_history=False
                )
                second = self._run(manifest, output, history, lock, visibility="public")

            saved = json.loads(history.read_text(encoding="utf-8"))
            self.assertEqual(len(first), 1)
            self.assertEqual(len(second), 1)
            self.assertTrue(second[0]["skipped"])
            self.assertEqual(second[0]["skip_reason"], "duplicate_url")
            self.assertEqual(saved[0]["video_id"], "video123")
            upload_mock.assert_called_once()

    def test_api_success_is_finalized_before_archive_bookkeeping_failure(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            manifest, output, history, lock = self._paths(tmp)
            with patch.object(batch, "UPLOAD_HISTORY", history), patch.object(
                batch, "UPLOAD_HISTORY_LOCK", lock
            ), patch.object(batch, "get_youtube_channel_config", return_value={"id": "expected"}), patch.object(
                batch, "upload_video", return_value=self._uploaded()
            ), patch.object(batch, "mark_shorts_status", side_effect=RuntimeError("archive failed")):
                with self.assertRaisesRegex(RuntimeError, "archive failed"):
                    self._run(manifest, output, history, lock, update_archive=True)

            saved = json.loads(history.read_text(encoding="utf-8"))
            self.assertEqual(saved[0]["video_id"], "video123")
            self.assertNotEqual(saved[0].get("upload_status"), "pending_upload")

    def test_ambiguous_upload_exception_is_retained_and_blocks_retry(self):
        def fail_after_upload_started(**kwargs):
            kwargs["on_upload_started"]()
            raise RuntimeError("response lost after request")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            manifest, output, history, lock = self._paths(tmp)
            with patch.object(batch, "UPLOAD_HISTORY", history), patch.object(
                batch, "UPLOAD_HISTORY_LOCK", lock
            ), patch.object(batch, "get_youtube_channel_config", return_value={"id": "expected"}), patch.object(
                batch, "upload_video", side_effect=fail_after_upload_started
            ) as upload_mock:
                with self.assertRaisesRegex(RuntimeError, "response lost"):
                    self._run(manifest, output, history, lock)

            saved = json.loads(history.read_text(encoding="utf-8"))
            self.assertEqual(saved[0]["upload_status"], "unknown_upload_outcome")

            with patch.object(batch, "UPLOAD_HISTORY", history), patch.object(
                batch, "UPLOAD_HISTORY_LOCK", lock
            ), patch.object(batch, "get_youtube_channel_config", return_value={"id": "expected"}), patch.object(
                batch, "upload_video"
            ) as retry_mock:
                retry_result = self._run(manifest, output, history, lock)
                self.assertEqual(len(retry_result), 1)
                self.assertTrue(retry_result[0]["skipped"])
                self.assertEqual(retry_result[0]["skip_reason"], "duplicate_url")
            retry_mock.assert_not_called()
            upload_mock.assert_called_once()

    def test_process_death_after_start_callback_leaves_nonexpiring_block(self):
        started_at = 2_000_000_000.0

        def abort_after_start(**kwargs):
            kwargs["on_upload_started"]()
            raise SystemExit("simulated process death")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            manifest, output, history, lock = self._paths(tmp)
            with patch.object(batch, "UPLOAD_HISTORY", history), patch.object(
                batch, "UPLOAD_HISTORY_LOCK", lock
            ), patch.object(batch, "get_youtube_channel_config", return_value={"id": "expected"}), patch.object(
                batch, "upload_video", side_effect=abort_after_start
            ), patch.object(batch.time, "time", return_value=started_at):
                with self.assertRaisesRegex(SystemExit, "process death"):
                    self._run(manifest, output, history, lock)

            saved = json.loads(history.read_text(encoding="utf-8"))
            self.assertEqual(saved[0]["upload_status"], "upload_started")

            after_pending_ttl = started_at + 7 * 60 * 60
            with patch.object(batch, "UPLOAD_HISTORY", history), patch.object(
                batch, "UPLOAD_HISTORY_LOCK", lock
            ), patch.object(batch, "get_youtube_channel_config", return_value={"id": "expected"}), patch.object(
                batch, "upload_video"
            ) as retry_mock, patch(
                "news.duplicate_guard.time.time", return_value=after_pending_ttl
            ):
                retry_result = self._run(manifest, output, history, lock)

            self.assertTrue(retry_result[0]["skipped"])
            self.assertEqual(retry_result[0]["skip_reason"], "duplicate_url")
            retry_mock.assert_not_called()

            rows = json.loads(manifest.read_text(encoding="utf-8"))
            rows[0]["article_url"] = "https://mirror.example.com/same-article"
            manifest.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
            after_semantic_window = started_at + 100 * 60 * 60
            with patch.object(batch, "UPLOAD_HISTORY", history), patch.object(
                batch, "UPLOAD_HISTORY_LOCK", lock
            ), patch.object(batch, "get_youtube_channel_config", return_value={"id": "expected"}), patch.object(
                batch, "upload_video"
            ) as semantic_retry_mock, patch(
                "news.duplicate_guard.time.time", return_value=after_semantic_window
            ):
                semantic_retry = self._run(manifest, output, history, lock)

            self.assertTrue(semantic_retry[0]["skipped"])
            self.assertEqual(
                semantic_retry[0]["skip_reason"], "duplicate_title_similarity"
            )
            semantic_retry_mock.assert_not_called()

    def test_malformed_success_response_is_retained_as_unknown_outcome(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            manifest, output, history, lock = self._paths(tmp)
            malformed = {"title": "RTX 5090", "description": "설명", "visibility": "public"}
            with patch.object(batch, "UPLOAD_HISTORY", history), patch.object(
                batch, "UPLOAD_HISTORY_LOCK", lock
            ), patch.object(batch, "get_youtube_channel_config", return_value={"id": "expected"}), patch.object(
                batch, "upload_video", return_value=malformed
            ):
                with self.assertRaises((KeyError, ValueError)):
                    self._run(manifest, output, history, lock)
            saved = json.loads(history.read_text(encoding="utf-8"))
            self.assertEqual(saved[0]["upload_status"], "unknown_upload_outcome")

    def test_deterministic_pre_request_failures_clear_reservation(self):
        failure_messages = (
            "dependency load failed before request",
            "credential service construction failed before request",
            "expected channel verification failed before request",
        )
        for message in failure_messages:
            with self.subTest(message=message), tempfile.TemporaryDirectory() as tmpdir:
                tmp = Path(tmpdir)
                manifest, output, history, lock = self._paths(tmp)
                with patch.object(batch, "UPLOAD_HISTORY", history), patch.object(
                    batch, "UPLOAD_HISTORY_LOCK", lock
                ), patch.object(batch, "get_youtube_channel_config", return_value={"id": "expected"}), patch.object(
                    batch, "upload_video", side_effect=RuntimeError(message)
                ):
                    with self.assertRaisesRegex(RuntimeError, "before request"):
                        self._run(manifest, output, history, lock)
                self.assertEqual(json.loads(history.read_text(encoding="utf-8")), [])

    def test_post_request_file_error_retains_unknown_outcome_and_blocks_retry(self):
        def fail_after_upload_started(**kwargs):
            kwargs["on_upload_started"]()
            raise FileNotFoundError("response handling lost local receipt")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            manifest, output, history, lock = self._paths(tmp)
            with patch.object(batch, "UPLOAD_HISTORY", history), patch.object(
                batch, "UPLOAD_HISTORY_LOCK", lock
            ), patch.object(batch, "get_youtube_channel_config", return_value={"id": "expected"}), patch.object(
                batch, "upload_video", side_effect=fail_after_upload_started
            ):
                with self.assertRaises(FileNotFoundError):
                    self._run(manifest, output, history, lock)

            saved = json.loads(history.read_text(encoding="utf-8"))
            self.assertEqual(saved[0]["upload_status"], "unknown_upload_outcome")

            with patch.object(batch, "UPLOAD_HISTORY", history), patch.object(
                batch, "UPLOAD_HISTORY_LOCK", lock
            ), patch.object(batch, "get_youtube_channel_config", return_value={"id": "expected"}), patch.object(
                batch, "upload_video"
            ) as retry_mock:
                retry_result = self._run(manifest, output, history, lock)

            self.assertTrue(retry_result[0]["skipped"])
            retry_mock.assert_not_called()

    def test_known_pre_request_file_error_clears_reservation_for_safe_retry(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            manifest, output, history, lock = self._paths(tmp)
            with patch.object(batch, "UPLOAD_HISTORY", history), patch.object(
                batch, "UPLOAD_HISTORY_LOCK", lock
            ), patch.object(batch, "get_youtube_channel_config", return_value={"id": "expected"}), patch.object(
                batch, "upload_video", side_effect=FileNotFoundError("local media disappeared")
            ):
                with self.assertRaises(FileNotFoundError):
                    self._run(manifest, output, history, lock)
            self.assertEqual(json.loads(history.read_text(encoding="utf-8")), [])

            with patch.object(batch, "UPLOAD_HISTORY", history), patch.object(
                batch, "UPLOAD_HISTORY_LOCK", lock
            ), patch.object(batch, "get_youtube_channel_config", return_value={"id": "expected"}), patch.object(
                batch, "upload_video", return_value=self._uploaded()
            ) as retry_mock:
                self.assertEqual(len(self._run(manifest, output, history, lock)), 1)
            retry_mock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
