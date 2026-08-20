import sys
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


class ChannelPolicy20260810Tests(unittest.TestCase):
    def test_observed_scope_drift_is_blocked_without_hardware_or_fda_false_positives(self):
        from news.ranker import is_channel_scope_excluded

        blocked = [
            "18개 구단 대 18개 구단, 리그스컵 애플 TV서 개막",
            "5% 돌려받는 Galaxy Card, 애플 카드와 맞붙나",
            "삼성 Galaxy Card 출시, 결제액 5% 리워드",
            "금빛 MoonSwatch Royal Pop 출시",
            "문스와치 로열 팝 아날로그 시계 출시",
        ]
        allowed = [
            "RTX 5090 그래픽카드 국내 출시",
            "갤럭시 워치9 사전판매, 50달러 기프트카드 증정",
            "Apple Watch 수면무호흡 기능 Food and Drug Administration 승인",
            "갤럭시 워치 수면무호흡 기능 미국 식품의약국 승인",
        ]

        for title in blocked:
            with self.subTest(blocked=title):
                self.assertTrue(is_channel_scope_excluded({"title": title}))
        for title in allowed:
            with self.subTest(allowed=title):
                self.assertFalse(is_channel_scope_excluded({"title": title}))

    def test_non_editorial_hashtags_require_source_grounding_even_without_digits(self):
        from classes.youtube_content import clean_grounded_hashtags

        cleaned = clean_grounded_hashtags(
            "새 소식 #HBM #OLED #삼성 #스마트폰 #IT뉴스",
            "애플 노트북 가격 변화",
        )
        grounded = clean_grounded_hashtags(
            "새 소식 #HBM #삼성 #IT뉴스",
            "삼성 HBM 공급망 변화",
        )

        self.assertEqual(cleaned, "새 소식 #IT뉴스")
        self.assertIn("#HBM", grounded)
        self.assertIn("#삼성", grounded)
        self.assertIn("#IT뉴스", grounded)

    def test_context_aware_scope_guards_cover_regulators_tips_and_enterprise_displays(self):
        from news.ranker import is_channel_scope_excluded

        allowed = [
            "갤럭시 워치9 아날로그 시계 화면 업데이트",
            "갤럭시 워치 수면무호흡 기능 식품의약품안전처 승인",
            "SK하이닉스 기업용 HBM4 양산 시작",
        ]
        blocked = [
            "문스와치 아날로그 시계 신제품 출시",
            "아이폰 업데이트 배터리 절약하는 법",
            "기업용 회의실 디스플레이 신제품 출시",
            "FDA approves new diabetes drug treatment",
            "식약처, 수면무호흡 치료제 승인",
        ]
        for title in allowed:
            with self.subTest(allowed=title):
                self.assertFalse(is_channel_scope_excluded({"title": title}))
        for title in blocked:
            with self.subTest(blocked=title):
                self.assertTrue(is_channel_scope_excluded({"title": title}))

        self.assertTrue(is_channel_scope_excluded({
            "title": "기업용 OLED 회의실 디스플레이 신제품 출시",
            "audience_fit": "consumer",
        }))

    def test_game_software_subject_is_rejected_even_when_platform_is_gaming_hardware(self):
        from news.ranker import is_game_software_release

        blocked = (
            "Cyberpunk remaster launches for gaming PC",
            "Zelda remaster launches on Nintendo Switch OLED",
        )
        allowed = (
            "ASUS ROG gaming monitor launches",
            "ASUS ROG RTX gaming GPU launches",
            "ASUS ROG gaming laptop launches",
            "ASUS ROG gaming keyboard launches",
        )
        for title in blocked:
            with self.subTest(blocked=title):
                self.assertTrue(is_game_software_release(title))
        for title in allowed:
            with self.subTest(allowed=title):
                self.assertFalse(is_game_software_release(title))

    def test_script_and_metadata_prompts_apply_32_to_38_seconds_and_conclusion_first(self):
        from classes.YouTube import YouTube
        from news.shorts import build_shorts_script_prompt

        article = {"title": "삼성 HBM 공급 확대", "raw_excerpt": "출하량이 20% 늘었다."}
        news_prompt = build_shorts_script_prompt(article)
        self.assertIn("32~38초", news_prompt)
        self.assertIn("결론", news_prompt)
        self.assertNotIn("30~40초", news_prompt)

        youtube = YouTube.for_local_generation()
        youtube.news_article = article
        youtube.script = "삼성 HBM 공급이 늘어납니다."
        prompts = []
        with patch.object(
            youtube,
            "generate_response",
            side_effect=lambda prompt, model_name=None: prompts.append(prompt) or (
                '{"approved": true, "score": 95, "issues": [], "revised_script": "공급이 늘었습니다."}'
                if "JSON만 반환" in prompt
                else "삼성 HBM 공급 20% 증가 #HBM #삼성 #IT뉴스"
            ),
        ), patch("classes.YouTube.get_script_review_enabled", return_value=True), patch.object(
            youtube, "_persist_script_review"
        ):
            youtube.review_script_with_local_ollama("공급이 늘었습니다.")
            youtube.generate_metadata()

        self.assertTrue(any("32~38초" in prompt for prompt in prompts))
        self.assertTrue(any("결론" in prompt and "먼저" in prompt for prompt in prompts))


if __name__ == "__main__":
    unittest.main()
