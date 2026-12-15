import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


class SubtitleWrappingAndSplittingBugTests(unittest.TestCase):
    def test_wrap_text_by_pixels_wraps_oversized_first_word(self):
        from classes.YouTube import YouTube
        from classes import youtube_subtitles

        font_path = YouTube.for_local_generation()._subtitle_font_path()
        image = Image.new("RGBA", (1080, 360), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        stroke_width = 7
        max_width = 960
        long_token = "초고성능인공지능반도체아키텍처공개소식테스트문자열입니다"

        font, lines = youtube_subtitles._fit_text_lines(
            draw,
            long_token,
            font_path,
            max_width=max_width,
            max_lines=2,
            initial_size=58,
            min_size=42,
            stroke_width=stroke_width,
        )

        self.assertGreaterEqual(len(lines), 1)
        for line in lines:
            width = youtube_subtitles._text_width(draw, line, font, stroke_width)
            self.assertLessEqual(
                width,
                max_width,
                f"Rendered line {line!r} width {width}px exceeds max_width {max_width}px",
            )

    def test_split_script_for_subtitles_splits_oversized_word_after_existing_chunk(self):
        from classes import youtube_subtitles

        long_word = "초고성능인공지능반도체아키텍처업데이트소식"
        chunks = youtube_subtitles.split_script_for_subtitles(
            f"속보 {long_word} 발표",
            max_chars=12,
        )

        self.assertTrue(chunks)
        for chunk in chunks:
            self.assertLessEqual(
                len(chunk),
                12,
                f"Subtitle chunk {chunk!r} exceeds max_chars=12 (len={len(chunk)})",
            )


class NewsPipelineTimezoneAndParsingBugTests(unittest.TestCase):
    def _pipeline(self, max_age_hours: int = 48):
        from news_pipeline import NewsPipeline

        config = {
            "enabled": True,
            "max_article_age_hours": max_age_hours,
            "max_candidates_per_source": 3,
            "max_selected_articles": 3,
            "use_llm_scoring": False,
            "sources": ["theverge"],
            "priority_keywords": ["samsung"],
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

    def test_parse_datetime_converts_aware_timestamps_to_utc_naive(self):
        pipeline = self._pipeline(max_age_hours=48)
        kst_tz = timezone(timedelta(hours=9))

        class KstLocalDatetime(datetime):
            def astimezone(self, tz=None):
                return super().astimezone(kst_tz if tz is None else tz)

        with patch("news_pipeline.datetime", KstLocalDatetime):
            parsed_utc = pipeline._parse_datetime("2026-07-26T12:00:00Z")
            parsed_kst = pipeline._parse_datetime("2026-07-26T21:00:00+09:00")

        self.assertEqual(parsed_utc, datetime(2026, 7, 26, 12, 0, 0))
        self.assertEqual(parsed_kst, datetime(2026, 7, 26, 12, 0, 0))

    def test_is_recent_rejects_52h_old_utc_article_under_48h_limit_on_kst_host(self):
        pipeline = self._pipeline(max_age_hours=48)
        kst_tz = timezone(timedelta(hours=9))
        fixed_now_utc = datetime(2026, 7, 26, 12, 0, 0, tzinfo=timezone.utc)
        stale_iso = (fixed_now_utc - timedelta(hours=52)).isoformat()

        class KstFixedDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                if tz is not None:
                    return fixed_now_utc.astimezone(tz)
                return fixed_now_utc.astimezone(kst_tz).replace(tzinfo=None)

            def astimezone(self, tz=None):
                return super().astimezone(kst_tz if tz is None else tz)

        with patch("news_pipeline.datetime", KstFixedDatetime):
            self.assertFalse(pipeline._is_recent(stale_iso))

    def test_atom_parsing_prefers_alternate_link_over_leading_enclosure(self):
        from news.fetcher import parse_rss

        atom_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <title>Galaxy Fold Launch</title>
            <link rel="enclosure" type="image/jpeg" href="https://news.hada.io/thumb.jpg" />
            <link rel="alternate" type="text/html" href="https://news.hada.io/topic?id=99999" />
            <summary>New foldable device details.</summary>
          </entry>
        </feed>
        """
        articles = parse_rss(
            atom_xml,
            source_id="geeknews",
            source_name="GeekNews",
            source_tier="tech_secondary",
        )
        self.assertEqual(len(articles), 1)
        self.assertEqual(articles[0]["url"], "https://news.hada.io/topic?id=99999")

        pipeline = self._pipeline()
        mock_resp = Mock(text=atom_xml, status_code=200)
        mock_resp.raise_for_status = Mock()
        pipeline.session.get.return_value = mock_resp
        atom_urls = pipeline._fetch_rss_urls(
            "https://feeds.feedburner.com/geeknews-feed",
            "geeknews",
            {"news.hada.io"},
        )
        self.assertEqual(atom_urls, ["https://news.hada.io/topic?id=99999"])

    def test_rss_parsing_does_not_corrupt_cdata_query_urls(self):
        pipeline = self._pipeline()
        rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <rss><channel><item>
          <title>Bloter news</title>
          <link><![CDATA[https://www.bloter.net/news/articleView.html?idxno=12345&sc_section_code=S1N4]]></link>
        </item></channel></rss>
        """
        mock_resp = Mock(text=rss_xml, status_code=200)
        mock_resp.raise_for_status = Mock()
        pipeline.session.get.return_value = mock_resp
        rss_urls = pipeline._fetch_rss_urls(
            "https://cdn.bloter.net/rss/gns_allArticle.xml",
            "bloter",
            {"www.bloter.net", "bloter.net"},
        )
        self.assertEqual(
            rss_urls,
            ["https://www.bloter.net/news/articleView.html?idxno=12345&sc_section_code=S1N4"],
        )

    def test_rss_parsing_handles_utf8_bom_and_xml_control_chars(self):
        from news.fetcher import parse_rss

        xml_with_bom_and_ctrl = (
            "\ufeff<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
            "<rss><channel><item>\n"
            "  <title>Galaxy\x0b S27\x08 Launch</title>\n"
            "  <link>https://www.theverge.com/tech/123/galaxy</link>\n"
            "  <description>Details\x0c here.</description>\n"
            "</item></channel></rss>"
        )
        articles = parse_rss(
            xml_with_bom_and_ctrl,
            source_id="the_verge",
            source_name="The Verge",
            source_tier="news_secondary",
        )
        self.assertEqual(len(articles), 1)
        self.assertEqual(articles[0]["url"], "https://www.theverge.com/tech/123/galaxy")

        pipeline = self._pipeline()
        mock_resp = Mock(text=xml_with_bom_and_ctrl, status_code=200)
        mock_resp.raise_for_status = Mock()
        pipeline.session.get.return_value = mock_resp
        urls = pipeline._fetch_rss_urls(
            "https://www.theverge.com/rss/index.xml",
            "theverge",
            {"www.theverge.com", "theverge.com"},
        )
        self.assertEqual(urls, ["https://www.theverge.com/tech/123/galaxy"])

    def test_extract_container_handles_nested_divs_and_preserves_paragraph_newlines(self):
        pipeline = self._pipeline()
        html_doc = """
        <html>
          <body>
            <div id="articleBody">
              <div class="photo-box"><img src="a.jpg" /><span>Photo caption</span></div>
              <p>삼성전자가 차세대 갤럭시 스마트폰에 탑재할 새로운 디스플레이 기술을 공식 발표했습니다.</p>
              <p>이번 패널은 소비 전력을 줄이면서도 야외 시인성을 크게 높여 실제 배터리 체감 시간을 개선합니다.</p>
            </div>
          </body>
        </html>
        """
        content = pipeline._extract_content(html_doc, "zdnet_korea")
        self.assertIn("차세대 갤럭시 스마트폰", content)
        self.assertIn("야외 시인성", content)

        br_only_html = (
            '<div id="articleBody">'
            "첫 번째 문단은 새로운 반도체 패키징 공정의 핵심 기술 변화를 자세히 설명하고 있습니다.<br>"
            "두 번째 문단은 올해 하반기 양산 일정과 주요 고객사 공급 계획을 정리하고 있습니다."
            "</div>"
        )
        paragraphs = pipeline._extract_paragraphs(br_only_html)
        self.assertEqual(len(paragraphs), 2)

    def test_collect_source_articles_keeps_rss_candidates_when_homepage_fails(self):
        pipeline = self._pipeline(max_age_hours=9999)
        rss_resp = Mock(
            text="""<?xml version="1.0"?><rss><channel>
            <item><link>https://www.theverge.com/tech/123/galaxy-launch</link></item>
            </channel></rss>""",
            status_code=200,
        )
        rss_resp.raise_for_status = Mock()

        homepage_resp = Mock(status_code=403)
        homepage_resp.raise_for_status.side_effect = RuntimeError("HTTP 403 Forbidden")

        article_resp = Mock(
            text="""<html><head>
            <meta property="og:title" content="Samsung Galaxy smartphone battery launch" />
            <meta property="article:published_time" content="2026-04-21T10:00:00+00:00" />
            <meta property="og:description" content="Samsung unveiled a new Galaxy smartphone with higher battery efficiency." />
            </head><body><article>
            <p>Samsung unveiled a new Galaxy smartphone featuring a silicon-carbon battery and brighter OLED display for mainstream consumers.</p>
            <p>The company said the new consumer device ships next month with improved charging speed and longer daily endurance.</p>
            <p>Analysts expect the hardware upgrade to push rival phone makers to adopt denser battery cells across flagship devices.</p>
            </article></body></html>""",
            status_code=200,
        )
        article_resp.raise_for_status = Mock()

        pipeline.session.get.side_effect = [rss_resp, homepage_resp, article_resp]
        articles = pipeline._collect_source_articles("theverge")
        self.assertEqual(len(articles), 1)
        self.assertEqual(articles[0].url, "https://www.theverge.com/tech/123/galaxy-launch")


class NewsArchiveLifecyclePreservationBugTests(unittest.TestCase):
    def test_archive_articles_upsert_preserves_shorts_lifecycle_and_prevents_pruning(self):
        from news.archive import archive_articles, mark_shorts_status, prune_daily_top_articles
        from news.ranker import score_article

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "archive.sqlite3"
            article = score_article(
                {
                    "id": "article-uploaded-1",
                    "source_id": "theverge",
                    "source_name": "The Verge",
                    "source_tier": "news_secondary",
                    "title": "Samsung launches new Galaxy OLED phone",
                    "url": "https://example.com/galaxy-oled",
                    "canonical_url": "https://example.com/galaxy-oled",
                    "fetched_at": "2026-07-26T01:00:00+00:00",
                    "raw_excerpt": "Samsung launched a new Galaxy phone with brighter OLED display.",
                }
            )
            archive_articles([article], db_path=db_path)
            mark_shorts_status(article, "selected", rank=1, db_path=db_path)
            mark_shorts_status(
                article,
                "uploaded",
                rank=1,
                video_path="/tmp/video.mp4",
                uploaded_url="https://youtu.be/abc123",
                db_path=db_path,
            )

            # Re-archiving a freshly collected copy (without lifecycle fields) must NOT clobber status.
            refreshed = dict(article)
            refreshed["shorts_score"] = 10
            archive_articles([refreshed], db_path=db_path)

            higher = {
                "id": "article-higher-1",
                "title": "Higher scored article",
                "url": "https://example.com/higher",
                "canonical_url": "https://example.com/higher",
                "fetched_at": "2026-07-26T01:05:00+00:00",
                "shorts_score": 95,
            }
            archive_articles([higher], db_path=db_path)
            prune_daily_top_articles(per_day_limit=1, keep_ties=True, db_path=db_path)

            con = sqlite3.connect(db_path)
            try:
                row = con.execute(
                    """
                    SELECT shorts_video_status, shorts_rank, shorts_video_path,
                           shorts_uploaded_url, shorts_selected_at, shorts_uploaded_at
                    FROM articles
                    WHERE id = ?
                    """,
                    ("article-uploaded-1",),
                ).fetchone()
            finally:
                con.close()

            self.assertIsNotNone(row, "Uploaded article must not be pruned after re-archiving")
            self.assertEqual(row[0], "uploaded")
            self.assertEqual(row[1], 1)
            self.assertEqual(row[2], "/tmp/video.mp4")
            self.assertEqual(row[3], "https://youtu.be/abc123")
            self.assertTrue(row[4])
            self.assertTrue(row[5])


class TtsAndComposerBugTests(unittest.TestCase):
    def test_run_async_succeeds_inside_running_event_loop(self):
        from classes import Tts as tts_module

        async def sample_coro():
            await asyncio.sleep(0)
            return "ok-from-coro"

        async def runner():
            return tts_module._run_async(sample_coro())

        self.assertEqual(asyncio.run(runner()), "ok-from-coro")

    def test_tts_synthesize_handles_bare_filename_without_directory(self):
        from classes import Tts as tts_module

        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with patch.object(tts_module, "get_tts_provider", return_value="silent"):
                    tts = tts_module.TTS()
                    out = tts.synthesize("테스트 대본입니다.", output_file="bare_output.wav")
                self.assertEqual(out, "bare_output.wav")
                self.assertTrue((Path(tmp) / "bare_output.wav").exists())
            finally:
                os.chdir(old_cwd)

    def test_compose_short_video_handles_bare_output_filename(self):
        from classes import youtube_composer

        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with patch("moviepy.editor.AudioFileClip", side_effect=RuntimeError("reached_audio_clip")):
                    with self.assertRaisesRegex(RuntimeError, "reached_audio_clip"):
                        youtube_composer.compose_short_video(
                            image_paths=["img.png"],
                            tts_path="tts.wav",
                            background_music_path="bgm.wav",
                            output_path="bare_video.mp4",
                        )
            finally:
                os.chdir(old_cwd)


class YouTubeStateCacheAndTextCleanerBugTests(unittest.TestCase):
    def test_clean_generated_korean_text_replaces_agentic_aiagentic(self):
        from classes.youtube_content import clean_generated_korean_text

        self.assertEqual(
            clean_generated_korean_text("Agentic AIagentic 기능과 agentic AIagentic 변화"),
            "에이전틱 AI 기능과 에이전틱 AI 변화",
        )

    def test_generate_video_resets_per_video_state_across_runs(self):
        from classes.YouTube import YouTube

        youtube = YouTube.for_local_generation(niche="IT News", language="Korean")
        youtube.images = ["stale_from_run_1.png"]
        youtube.image_prompts = ["stale prompt"]
        youtube.subtitles_path = "stale.srt"
        youtube.has_placeholder_visuals = True
        youtube.placeholder_visual_reasons = ["stale placeholder"]

        def fake_generate_image(_prompt):
            youtube.images.append("fresh_run_2.png")
            return "fresh_run_2.png"

        with patch.object(youtube, "generate_topic", side_effect=lambda: setattr(youtube, "subject", "주제") or "주제"), patch.object(
            youtube, "generate_script", side_effect=lambda: setattr(youtube, "script", "대본") or "대본"
        ), patch.object(
            youtube, "generate_metadata", side_effect=lambda: setattr(youtube, "metadata", {"title": "제목"}) or {"title": "제목"}
        ), patch.object(
            youtube, "_add_article_lead_image", return_value=None
        ), patch.object(
            youtube, "generate_prompts", side_effect=lambda: setattr(youtube, "image_prompts", ["fresh prompt"]) or ["fresh prompt"]
        ), patch.object(
            youtube, "generate_image", side_effect=fake_generate_image
        ), patch.object(
            youtube, "generate_script_to_speech", return_value="tts.wav"
        ), patch.object(
            youtube, "combine", return_value="run2.mp4"
        ):
            youtube.generate_video(object())

        self.assertEqual(youtube.images, ["fresh_run_2.png"])
        self.assertFalse(youtube.has_placeholder_visuals)
        self.assertEqual(youtube.placeholder_visual_reasons, [])
        self.assertEqual(youtube.subtitles_path, "")

    def test_generate_script_bounds_retries_for_oversized_response(self):
        from classes.YouTube import YouTube

        youtube = YouTube.for_local_generation(niche="IT News", language="Korean")
        youtube.subject = "테스트"
        huge = "가" * 5100

        with patch.object(youtube, "generate_response", return_value=huge) as mock_gen, patch(
            "classes.YouTube.get_script_review_enabled", return_value=False
        ):
            with self.assertRaises(RuntimeError) as ctx:
                youtube.generate_script()

        self.assertNotIsInstance(ctx.exception, RecursionError)
        self.assertLessEqual(mock_gen.call_count, 6)

    def test_youtube_get_videos_creates_missing_cache_directory(self):
        import cache
        from classes.YouTube import YouTube

        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(cache, "ROOT_DIR", tmp), patch("classes.YouTube.ROOT_DIR", tmp):
                youtube = YouTube.for_local_generation(niche="IT 뉴스", language="Korean")
                self.assertEqual(youtube.get_videos(), [])

    def test_cache_and_youtube_store_read_and_write_utf8_korean_json(self):
        import cache
        from classes.YouTube import YouTube

        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(cache, "ROOT_DIR", tmp), patch("classes.YouTube.ROOT_DIR", tmp):
                yt_cache = Path(cache.get_youtube_cache_path())
                yt_cache.parent.mkdir(parents=True, exist_ok=True)
                payload = {
                    "accounts": [
                        {
                            "id": "local-no-upload",
                            "nickname": "IT한 하루 🚀",
                            "firefox_profile": "",
                            "niche": "한국어 IT 뉴스",
                            "language": "Korean",
                            "videos": [{"title": "갤럭시 S27 공개 🚀", "url": "https://youtu.be/xyz"}],
                        }
                    ]
                }
                yt_cache.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

                accounts = cache.get_accounts("youtube")
                self.assertEqual(accounts[0]["nickname"], "IT한 하루 🚀")

                youtube = YouTube.for_local_generation(niche="한국어 IT 뉴스", language="Korean")
                videos = youtube.get_videos()
                self.assertEqual(len(videos), 1)
                self.assertEqual(videos[0]["title"], "갤럭시 S27 공개 🚀")

                youtube.add_video({"title": "애플 M5 맥북 공개 ✨", "url": "https://youtu.be/uvw"})
                self.assertEqual(len(youtube.get_videos()), 2)


class DuplicateGuardFileLockBugTests(unittest.TestCase):
    def test_file_lock_allows_stale_recovery_and_does_not_unlink_new_owner_lock(self):
        from news.duplicate_guard import file_lock

        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "upload_history.lock"
            entered = threading.Event()
            release_first = threading.Event()
            errors: list[BaseException] = []

            def holder_one():
                try:
                    with file_lock(lock_path, stale_seconds=10):
                        entered.set()
                        release_first.wait(timeout=5)
                except BaseException as exc:  # pragma: no cover
                    errors.append(exc)

            t1 = threading.Thread(target=holder_one)
            t1.start()
            try:
                self.assertTrue(entered.wait(timeout=5))

                old_time = time.time() - 60
                os.utime(lock_path, (old_time, old_time))

                with file_lock(lock_path, stale_seconds=10):
                    release_first.set()
                    t1.join(timeout=5)
                    self.assertFalse(t1.is_alive())
                    self.assertEqual(errors, [])
                    self.assertTrue(
                        lock_path.exists(),
                        "Original holder deleted the new owner's active lock file!",
                    )
            finally:
                release_first.set()
                t1.join(timeout=5)


class HermesImageEncodingGeminiTextAndOutreachBugTests(unittest.TestCase):
    def test_hermes_cli_image_decodes_utf8_output_on_non_utf8_locale(self):
        from classes import youtube_visuals

        with tempfile.TemporaryDirectory() as tmp:
            generated = Path(tmp) / "out.png"
            Image.new("RGB", (1080, 1920), color=(20, 40, 60)).save(generated)

            def fake_run(args, **kwargs):
                self.assertEqual(kwargs.get("encoding"), "utf-8")
                return subprocess.CompletedProcess(
                    args,
                    0,
                    stdout=f"✅ 생성 완료\n{generated}\n",
                    stderr="",
                )

            images: list[str] = []
            with patch.dict(os.environ, {"HERMES_ENABLE_CLI_IMAGE_GENERATION": "1"}), patch(
                "classes.youtube_visuals.subprocess.run", side_effect=fake_run
            ):
                result = youtube_visuals.generate_hermes_cli_image("프롬프트", images)

            self.assertIsNotNone(result)
            self.assertEqual(len(images), 1)
            Path(result).unlink(missing_ok=True)

    def test_gemini_text_skips_thought_parts_and_joins_multipart_response(self):
        import llm_provider

        fake_response = Mock()
        fake_response.raise_for_status = Mock()
        fake_response.json.return_value = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"text": "Internal chain of thought...", "thought": True},
                            {"text": "첫 번째 문장입니다. "},
                            {"text": "두 번째 문장입니다."},
                        ]
                    }
                }
            ]
        }

        with patch.object(llm_provider, "get_nanobanana2_api_key", return_value="fake-key"), patch.object(
            llm_provider, "get_nanobanana2_api_base_url", return_value="https://example.test"
        ), patch("llm_provider.requests") as mock_requests:
            mock_requests.post.return_value = fake_response
            text = llm_provider._generate_text_with_gemini("prompt", "gemini-2.5-flash")

        self.assertEqual(text, "첫 번째 문장입니다. 두 번째 문장입니다.")

    def test_outreach_set_email_for_website_returns_extracted_email(self):
        fake_yagmail = types.ModuleType("yagmail")
        fake_yagmail.SMTP = object
        with patch.dict(sys.modules, {"yagmail": fake_yagmail}):
            from classes.Outreach import Outreach

            with tempfile.TemporaryDirectory() as tmp:
                csv_path = Path(tmp) / "results.csv"
                csv_path.write_text("name,website\nAcme Corp,https://acme.example\n", encoding="utf-8")

                outreach = Outreach.__new__(Outreach)
                fake_resp = Mock(status_code=200, text="Contact us at sales@acme.example today!")

                with patch("classes.Outreach.requests.get", return_value=fake_resp):
                    extracted = outreach.set_email_for_website(1, "https://acme.example", str(csv_path))

            self.assertEqual(extracted, "sales@acme.example")


if __name__ == "__main__":
    unittest.main()
