import sys
import tempfile
import time
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from news.duplicate_guard import (  # noqa: E402
    active_history_items,
    canonicalize_url,
    duplicate_reason,
    file_lock,
    is_stale_pending_upload,
    load_history,
    titles_similar,
    write_history,
)


class DuplicateGuardTests(unittest.TestCase):
    def test_observed_channel_semantic_duplicates_are_blocked(self):
        now = 2_000_000_000.0
        duplicate_pairs = [
            (
                {
                    "article_title": "추억의 탈착식 배터리폰, 다시 주목…왜?",
                    "title": "사라진 탈착식 배터리폰, 왜 다시 주목받나?",
                },
                {
                    "article_title": "Why smartphone makers stopped using removable batteries, and why they",
                    "title": "스마트폰 교체형 배터리, 왜 사라졌고 유럽연합 새 법으로 돌아오나",
                },
            ),
            (
                {
                    "article_title": "삼성 AI 안경, 아이폰도 연동…갤럭시 생태계로 차별화",
                    "title": "삼성 인공지능 안경 연내 출시",
                },
                {
                    "article_title": '삼성전자 "AI 글래스, 스마트폰 경험 확장에 초점"',
                    "title": "삼성전자 연내 인공지능 안경 출시 예고",
                },
            ),
            (
                {
                    "article_title": "비싼 GPU 대신 쓰세요… 삼성SDS, 서비스형 NPU 출시",
                    "title": "삼성SDS가 서비스형 NPU를 내놨다",
                },
                {
                    "article_title": "삼성SDS, 국산 NPU 탑재 NPUaaS 본격 출시",
                    "title": "삼성SDS 국산 NPU 탑재 NPUaaS 출시",
                },
            ),
            (
                {
                    "article_title": "애플 인텔리전스, 중국 규제 문턱 넘었다…출시 임박",
                    "title": "중국 규제 문턱 넘은 애플 인텔리전스 현지 출시",
                },
                {
                    "article_title": "애플 인텔리전스, 중국 출시 초읽기…알리바바·바이두와 손잡는다",
                    "title": "애플 인텔리전스 중국 출시 임박",
                },
            ),
            (
                {
                    "article_title": "Samsung Introduces Flex Titanium Technology To Advance Foldable Displays",
                    "title": "삼성 플렉스 티타늄 폴더블 디스플레이 기술 공개",
                },
                {
                    "article_title": "Samsung’s new foldable display is harder to crease and damage",
                    "title": "삼성 새 폴더블 디스플레이 주름과 손상에 더 강해졌다",
                },
            ),
            (
                {
                    "article_title": "삼성전자 갤럭시 Z 폴드8·플립8·워치9 사전 판매 시작",
                    "title": "갤럭시 신제품 5종 사전 판매 시작",
                },
                {
                    "article_title": "미국보다 20% 싸다…갤럭시 Z8·워치 사전판매",
                    "title": "갤럭시 Z8·워치 국내 사전판매 시작",
                },
            ),
        ]

        for candidate, previous in duplicate_pairs:
            with self.subTest(candidate=candidate["article_title"]):
                previous = dict(previous, uploaded_at_unix=now - 60)
                self.assertIsNotNone(duplicate_reason(candidate, [previous], now=now))

    def test_semantic_dedupe_allows_materially_new_follow_up_facts(self):
        now = 2_000_000_000.0
        follow_ups = [
            (
                "Galaxy Z8 preorder sales reach 1.44 million, a new record",
                "Samsung Galaxy Z8 pre-orders begin",
            ),
            (
                "갤럭시 Z 폴드8 사전판매 144만대 역대 최다",
                "갤럭시 Z 폴드8 사전판매 시작",
            ),
            (
                "Samsung Flex Titanium survives an independent 500,000-fold durability test",
                "Samsung introduces Flex Titanium foldable display technology",
            ),
            (
                "Galaxy Z8 official Korean price confirmed at 1.8 million won",
                "Samsung unveils Galaxy Z8 design",
            ),
        ]

        for candidate_title, previous_title in follow_ups:
            with self.subTest(candidate=candidate_title):
                self.assertIsNone(duplicate_reason(
                    {"article_title": candidate_title},
                    [{"article_title": previous_title, "uploaded_at_unix": now - 60}],
                    now=now,
                ))

    def test_semantic_topic_duplicates_only_block_within_72_hours(self):
        now = 2_000_000_000.0
        candidate = {
            "article_title": "Samsung starts HBM4 mass production for Nvidia supply",
            "article_url": "https://new.example.com/hbm4-production",
        }
        recent = {
            "article_title": "Nvidia supply secured as Samsung begins mass production of HBM4",
            "article_url": "https://old.example.com/samsung-hbm4",
            "uploaded_at_unix": now - 71 * 60 * 60,
        }
        expired = dict(recent, uploaded_at_unix=now - 73 * 60 * 60)

        self.assertEqual(duplicate_reason(candidate, [recent], now=now), "semantic_topic")
        self.assertIsNone(duplicate_reason(candidate, [expired], now=now))

    def test_exact_url_is_permanently_blocked_but_stale_pending_is_ignored(self):
        now = 2_000_000_000.0
        candidate = {"article_url": "https://example.com/permanent?id=1&utm_source=new"}
        old_upload = {
            "article_url": "https://www.example.com/permanent?utm_medium=rss&id=1",
            "uploaded_at_unix": now - 365 * 24 * 60 * 60,
        }
        stale_pending = dict(
            old_upload,
            upload_status="pending_upload",
            reserved_at_unix=now - 7 * 60 * 60,
        )

        self.assertEqual(duplicate_reason(candidate, [old_upload], now=now), "url")
        self.assertIsNone(duplicate_reason(candidate, [stale_pending], now=now))

    def test_semantic_topic_dedupe_does_not_merge_distinct_product_generations(self):
        now = 2_000_000_000.0
        history = [{
            "article_title": "Samsung Galaxy S26 Ultra starts shipping in Korea",
            "uploaded_at_unix": now - 60,
        }]
        candidate = {"article_title": "Samsung begins Korea shipments of Galaxy S27 Ultra"}

        self.assertIsNone(duplicate_reason(candidate, history, now=now))
        self.assertIsNone(duplicate_reason(
            {"article_title": "Galaxy S27 Ultra officially launched"},
            [{"article_title": "Galaxy S26 Ultra officially launched", "uploaded_at_unix": now - 60}],
            now=now,
        ))

    def test_korean_english_synonyms_and_compact_models_are_semantic_duplicates(self):
        now = 2_000_000_000.0
        examples = [
            ("애플 아이폰18 사전예약 시작", "Apple begins pre-orders for iPhone 18"),
            ("SK하이닉스 HBM4 양산 시작", "SK Hynix begins mass production of HBM4"),
            ("AMD 라이젠 9 9900X3D 예약 판매", "AMD Ryzen 9 9900X3D pre-order sales begin"),
        ]
        for candidate_title, old_title in examples:
            with self.subTest(candidate_title=candidate_title):
                self.assertEqual(duplicate_reason(
                    {"article_title": candidate_title},
                    [{"article_title": old_title, "uploaded_at_unix": now - 60}],
                    now=now,
                ), "semantic_topic")

    def test_semantic_dedupe_keeps_different_supplier_or_event_distinct(self):
        now = 2_000_000_000.0
        self.assertIsNone(duplicate_reason(
            {"article_title": "삼성 HBM4 대량 생산 시작"},
            [{"article_title": "SK Hynix starts HBM4 mass production", "uploaded_at_unix": now - 60}],
            now=now,
        ))
        self.assertIsNone(duplicate_reason(
            {"article_title": "Samsung starts HBM4 mass production for Nvidia"},
            [{"article_title": "SK Hynix begins Nvidia HBM4 mass production", "uploaded_at_unix": now - 60}],
            now=now,
        ))
        self.assertIsNone(duplicate_reason(
            {"article_title": "Apple iPhone 18 pre-orders begin"},
            [{"article_title": "Apple launches iPhone 18 review", "uploaded_at_unix": now - 60}],
            now=now,
        ))

    def test_canonicalize_url_ignores_tracking_and_www(self):
        self.assertEqual(
            canonicalize_url("https://www.example.com/news/allwinner/?utm_source=x&ref=feed&id=7#top"),
            "https://example.com/news/allwinner?id=7",
        )

    def test_duplicate_reason_matches_nested_canonical_article_url(self):
        history = [
            {
                "article_title": "Allwinner unveils new RISC-V chip",
                "article_url": "https://news.example.com/allwinner-chip?utm_source=feed",
            }
        ]
        candidate = {
            "title": "Different generated title",
            "article": {"canonical_url": "https://news.example.com/allwinner-chip"},
        }

        self.assertEqual(duplicate_reason(candidate, history), "url")

    def test_duplicate_reason_matches_highly_similar_titles(self):
        history = [{"article_title": "Allwinner announces new AI chip for low cost devices"}]
        candidate = {"article_title": "Allwinner announces new AI chip for low-cost devices"}

        self.assertTrue(titles_similar(candidate["article_title"], history[0]["article_title"]))
        self.assertEqual(duplicate_reason(candidate, history), "title_similarity")

    def test_stale_pending_upload_reservation_does_not_block_candidate(self):
        now = time.time()
        stale_pending = {
            "article_title": "Nvidia launches a new GPU",
            "article_url": "https://example.com/gpu",
            "upload_status": "pending_upload",
            "reserved_at_unix": now - 25 * 60 * 60,
        }
        recent_pending = {
            "article_title": "AMD launches a new GPU",
            "article_url": "https://example.com/amd-gpu",
            "upload_status": "pending_upload",
            "reserved_at_unix": now,
        }

        self.assertTrue(is_stale_pending_upload(stale_pending, now=now))
        self.assertFalse(is_stale_pending_upload(recent_pending, now=now))
        self.assertEqual(active_history_items([stale_pending, recent_pending], now=now), [recent_pending])
        self.assertIsNone(duplicate_reason({"article_url": "https://example.com/gpu"}, [stale_pending]))
        self.assertEqual(duplicate_reason({"article_url": "https://example.com/amd-gpu"}, [recent_pending]), "url")

    def test_load_history_fails_closed_on_corrupt_json(self):
        path = Path(self.id().replace(".", "_"))
        path.write_text("{not-json", encoding="utf-8")
        try:
            with self.assertRaises(ValueError):
                load_history(path)
        finally:
            path.unlink(missing_ok=True)

    def test_write_history_uses_requested_json_shape(self):
        path = Path(self.id().replace(".", "_"))
        try:
            write_history(path, [{"article_url": "https://example.com/story"}])
            self.assertEqual(load_history(path), [{"article_url": "https://example.com/story"}])
        finally:
            path.unlink(missing_ok=True)

    def test_exact_top_level_article_title_match_overrides_conflicting_nested_titles(self):
        now = 2_000_000_000.0
        shared_title = "Samsung launches Galaxy S27 Ultra"
        candidate = {
            "article_title": shared_title,
            "article": {"article_title": "Samsung launches Galaxy S28 Ultra"},
        }
        previous = {
            "article_title": shared_title,
            "article": {"article_title": "Samsung launches Galaxy S26 Ultra"},
            "uploaded_at_unix": now - 60,
        }

        self.assertEqual(
            duplicate_reason(candidate, [previous], now=now),
            "title_similarity",
        )

    def test_highly_similar_top_level_article_titles_override_conflicting_nested_titles(self):
        now = 2_000_000_000.0
        candidate = {
            "article_title": "Samsung launches Galaxy S27 Ultra in Korea",
            "article": {"article_title": "Samsung launches Galaxy S28 Ultra"},
        }
        previous = {
            "article_title": "Samsung launches the Galaxy S27 Ultra in Korea",
            "article": {"article_title": "Samsung launches Galaxy S26 Ultra"},
            "uploaded_at_unix": now - 60,
        }

        self.assertEqual(
            duplicate_reason(candidate, [previous], now=now),
            "title_similarity",
        )

    def test_material_fact_or_generation_conflict_dominates_generic_generated_title(self):
        now = 2_000_000_000.0
        cases = [
            (
                {"article_title": "Galaxy Z8 official price confirmed at 1,799 dollars", "title": "Galaxy Z8 update"},
                {"article_title": "Samsung launches Galaxy Z8", "title": "Galaxy Z8 update", "uploaded_at_unix": now - 60},
            ),
            (
                {"article_title": "Samsung launches Galaxy S27", "title": "Galaxy launch news"},
                {"article_title": "Samsung launches Galaxy S26", "title": "Galaxy launch news", "uploaded_at_unix": now - 60},
            ),
            (
                {"article_title": "Acme X1 receives FDA certification", "title": "Acme X1 update"},
                {"article_title": "Acme launches X1 smartphone", "title": "Acme X1 update", "uploaded_at_unix": now - 60},
            ),
        ]
        for candidate, existing in cases:
            with self.subTest(candidate=candidate["article_title"]):
                self.assertIsNone(duplicate_reason(candidate, [existing], now=now))

    def test_unknown_suppliers_are_not_merged_by_generic_technology_tokens(self):
        now = 2_000_000_000.0
        self.assertIsNone(duplicate_reason(
            {"article_title": "Acme launches NPU as a service for GPU servers"},
            [{"article_title": "Nova launches NPU as a service for GPU servers", "uploaded_at_unix": now - 60}],
            now=now,
        ))

    def test_unknown_suppliers_with_intervening_models_are_not_merged(self):
        now = 2_000_000_000.0
        self.assertIsNone(duplicate_reason(
            {"article_title": "Acme X1 launches NPU service for GPU servers"},
            [{"article_title": "Nova X1 launches NPU service for GPU servers", "uploaded_at_unix": now - 60}],
            now=now,
        ))

    def test_fold_and_a_series_generation_conflicts_override_generic_metadata(self):
        now = 2_000_000_000.0
        cases = [
            ("Samsung Galaxy Z Fold9 launches", "Samsung Galaxy Z Fold8 launches"),
            ("Samsung Galaxy A38 launches", "Samsung Galaxy A37 launches"),
        ]
        for candidate_source, existing_source in cases:
            with self.subTest(candidate=candidate_source):
                self.assertIsNone(duplicate_reason(
                    {"article_title": candidate_source, "title": "Samsung Galaxy launch"},
                    [{"article_title": existing_source, "title": "Samsung Galaxy launch", "uploaded_at_unix": now - 60}],
                    now=now,
                ))

    def test_negated_awaiting_rumored_or_unconfirmed_material_events_still_dedupe(self):
        now = 2_000_000_000.0
        candidate_titles = (
            "Acme X1 has not received FDA approval",
            "Acme X1 is awaiting FDA certification",
            "Rumored FDA approval for Acme X1 remains unconfirmed",
            "FDA approval rumor for Acme X1",
            "Acme X1 recall remains unconfirmed",
            "Acme X1 FDA 승인 대기 중",
            "Acme X1 리콜설은 아직 미확인",
        )
        previous = {
            "article_title": "Acme launches X1 smartphone",
            "title": "Acme X1 update",
            "uploaded_at_unix": now - 60,
        }

        for candidate_title in candidate_titles:
            with self.subTest(candidate=candidate_title):
                self.assertEqual(
                    duplicate_reason(
                        {"article_title": candidate_title, "title": "Acme X1 update"},
                        [previous],
                        now=now,
                    ),
                    "title_similarity",
                )

    def test_common_korean_material_event_negations_still_dedupe(self):
        now = 2_000_000_000.0
        candidate_titles = (
            "Acme X1 FDA 승인을 안 받았다",
            "Acme X1 FDA 승인 아님",
            "Acme X1 리콜이 아니다",
            "Acme X1 리콜 사실 없음",
        )
        previous = {
            "article_title": "Acme launches X1 smartphone",
            "title": "Acme X1 update",
            "uploaded_at_unix": now - 60,
        }

        for candidate_title in candidate_titles:
            with self.subTest(candidate=candidate_title):
                self.assertEqual(
                    duplicate_reason(
                        {"article_title": candidate_title, "title": "Acme X1 update"},
                        [previous],
                        now=now,
                    ),
                    "title_similarity",
                )

    def test_english_approval_is_materially_new_after_launch(self):
        now = 2_000_000_000.0
        self.assertIsNone(duplicate_reason(
            {"article_title": "Acme X1 receives FDA approval", "title": "Acme X1 update"},
            [{"article_title": "Acme launches X1 smartphone", "title": "Acme X1 update", "uploaded_at_unix": now - 60}],
            now=now,
        ))

    def test_recall_is_materially_new_after_launch(self):
        now = 2_000_000_000.0
        self.assertIsNone(duplicate_reason(
            {"article_title": "Acme X1 smartphone recalled over battery defect"},
            [{"article_title": "Acme launches X1 smartphone with larger battery", "uploaded_at_unix": now - 60}],
            now=now,
        ))

    def test_file_lock_does_not_delete_a_replaced_owner_marker(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            lock_path = Path(tmpdir) / "ledger.lock"
            with file_lock(lock_path):
                lock_path.write_text("replacement-owner", encoding="utf-8")
            self.assertTrue(lock_path.exists())
            self.assertEqual(lock_path.read_text(encoding="utf-8"), "replacement-owner")


if __name__ == "__main__":
    unittest.main()
