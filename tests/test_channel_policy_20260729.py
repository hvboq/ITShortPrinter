import sys
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


class ChannelPolicy20260729Tests(unittest.TestCase):
    def test_generic_tips_and_non_strategic_b2b_products_are_hard_excluded(self):
        from news.ranker import channel_policy_rejection_reason, is_channel_scope_excluded, rank_articles

        blocked = [
            {
                "title": "전원을 껐는데도 스마트폰 배터리가 줄어드는 이유와 절약 팁",
                "raw_excerpt": "누구나 따라 하는 일반적인 사용 방법을 설명한다.",
            },
            {
                "title": "기업용 바코드 스캐너 신제품 출시",
                "raw_excerpt": "B2B 물류 기업 고객을 위한 업무용 단일 제품이다.",
            },
            {
                "title": "비트엠 보급형 풀HD 터치 모니터 출시",
                "raw_excerpt": "사무 환경을 위한 단일 모니터 제품이다.",
            },
        ]
        for article in blocked:
            with self.subTest(title=article["title"]):
                self.assertTrue(is_channel_scope_excluded(article))
                self.assertIsNotNone(channel_policy_rejection_reason(article))

        strategic = {
            "title": "기업용 엔비디아 GPU 서버 2만대 공급 계약",
            "raw_excerpt": "AI 반도체 공급망 확대로 고객 출하를 시작한다.",
            "source_tier": "news_secondary",
        }
        self.assertFalse(is_channel_scope_excluded(strategic))
        self.assertEqual([item["title"] for item in rank_articles(blocked + [strategic])], [strategic["title"]])

    def test_quantified_confirmed_semiconductor_wins_saturated_score_tie(self):
        from news.ranker import rank_articles

        consumer = {
            "title": "갤럭시 Z 폴드 8 신제품 출시",
            "raw_excerpt": "소비자용 폴더블 스마트폰의 가격과 판매를 공개했다.",
            "source_tier": "official_primary",
        }
        semiconductor = {
            "title": "삼성전자와 브로드컴 2000억달러 AI 반도체 협력 발표",
            "raw_excerpt": "첨단 패키징 공급망에 2000억달러를 투자하는 공식 협력이다.",
            "source_tier": "official_primary",
        }

        ranked = rank_articles([consumer, semiconductor])

        self.assertEqual(ranked[0]["title"], semiconductor["title"])
        self.assertEqual(ranked[0]["shorts_score"], ranked[1]["shorts_score"])
        self.assertGreater(ranked[0]["engagement_evidence_bonus"], 0)

    def test_non_choice_news_loses_forced_comment_question_but_keeps_information_hook(self):
        from news.shorts import remove_forbidden_choice_questions

        article = {
            "title": "새 와이파이 표준 공개",
            "raw_excerpt": "전송 효율 개선 내용을 공식 발표했다.",
            "audience_fit": "prosumer",
        }
        script = "왜 빨라질까요? 전송 효율이 개선되기 때문입니다. 여러분은 어느 쪽을 고르시겠어요? 댓글로 알려 주세요."

        cleaned = remove_forbidden_choice_questions(script, article)

        self.assertIn("왜 빨라질까요?", cleaned)
        self.assertIn("전송 효율이 개선되기 때문입니다.", cleaned)
        self.assertNotIn("여러분은", cleaned)
        self.assertNotIn("댓글", cleaned)

    def test_b2b_cleanup_preserves_informational_which_questions(self):
        from news.shorts import remove_forbidden_choice_questions

        article = {
            "title": "기업용 GPU 서버 성능 개선",
            "raw_excerpt": "공급망 고객을 위한 새 모델의 처리 속도가 향상됐다.",
            "audience_fit": "business_user",
        }
        script = (
            "어떤 것이 달라졌을까요? 메모리 대역폭이 커졌습니다. "
            "어떤 모델이 더 빨라졌을까요? X2 모델의 처리 속도가 20% 높아졌습니다. "
            "여러분은 어떤 모델을 선택하시겠어요? 둘 중 하나를 댓글로 골라 주세요."
        )

        cleaned = remove_forbidden_choice_questions(script, article)

        self.assertIn("어떤 것이 달라졌을까요?", cleaned)
        self.assertIn("어떤 모델이 더 빨라졌을까요?", cleaned)
        self.assertNotIn("선택하시겠어요", cleaned)
        self.assertNotIn("댓글", cleaned)
        self.assertNotIn("골라", cleaned)

    def test_description_digit_hashtags_are_grounded_in_article_source(self):
        from classes.YouTube import YouTube

        youtube = YouTube.for_local_generation()
        youtube.news_article = {
            "title": "Samsung Galaxy S27 출시",
            "raw_excerpt": "Galaxy S27의 카메라 변경이 공개됐다.",
        }
        youtube.script = "갤럭시 S27의 카메라 변경 소식입니다."

        with patch.object(
            youtube,
            "generate_response",
            side_effect=[
                "갤럭시 S27 카메라 변경 #GalaxyS27 #IT뉴스",
                "카메라 변경을 정리했습니다. #GalaxyS27 #GalaxyS28 #IT뉴스",
            ],
        ):
            metadata = youtube.generate_metadata()

        self.assertIn("#GalaxyS27", metadata["description"])
        self.assertNotIn("#GalaxyS28", metadata["description"])
        self.assertIn("#IT뉴스", metadata["description"])

    def test_title_truncation_never_leaves_a_partial_digit_hashtag(self):
        from classes.youtube_content import clean_metadata_title

        prefix = "가" * 82
        title = clean_metadata_title(
            f"{prefix} #GalaxyS27 #IT뉴스",
            source_text="Galaxy S27 출시",
        )

        self.assertLessEqual(len(title), 92)
        self.assertNotRegex(title, r"#GalaxyS\d*…$")
        self.assertNotIn("#GalaxyS2…", title)

    def test_metadata_prompt_requires_source_grounded_numbers_and_dates(self):
        from classes.YouTube import YouTube

        youtube = YouTube.for_local_generation()
        youtube.news_article = {
            "title": "AI 반도체 투자 발표",
            "raw_excerpt": "투자 계획과 공급망 변화를 공개했다.",
        }
        youtube.script = "AI 반도체 공급망이 바뀝니다."
        prompts = []

        with patch.object(
            youtube,
            "generate_response",
            side_effect=lambda prompt: prompts.append(prompt) or ("AI 반도체 투자 변화 #반도체 #AI #IT뉴스" if len(prompts) == 1 else "설명"),
        ):
            youtube.generate_metadata()

        self.assertIn("원문에 실제 존재하는 수치나 날짜만", prompts[0])
        self.assertIn("수치나 날짜가 없으면 창작하지", prompts[0])
    def test_advanced_conversion_preserves_quantified_semiconductor_evidence(self):
        from news.collector import _advanced_article_to_ranked_dict

        article = _advanced_article_to_ranked_dict({
            "source": "advanced",
            "title": "삼성전자와 브로드컴 2000억달러 AI 반도체 협력 발표",
            "summary": "첨단 패키징 공급망에 2000억달러를 투자한다.",
            "score": 80,
            "source_tier": "official_primary",
        })

        self.assertGreater(article["engagement_evidence_bonus"], 0)

    def test_advanced_filter_runs_before_limit_and_backfills_eligible_candidate(self):
        from news.collector import _collect_ranked_news_from_pipeline

        blocked = {"title": "서울 아파트 AI 분양", "summary": "부동산 뉴스", "score": 99}
        eligible = {"title": "SK하이닉스 HBM4 출하 시작", "summary": "반도체 공급망 공식 발표", "score": 90}

        with patch("news.collector.get_news_pipeline_config", return_value={"enabled": True}), patch(
            "news_pipeline.NewsPipeline"
        ) as pipeline_cls:
            pipeline_cls.return_value.collect_ranked_articles.return_value = [blocked, eligible]
            selected = _collect_ranked_news_from_pipeline(limit=1)

        self.assertEqual([item["title"] for item in selected], [eligible["title"]])


if __name__ == "__main__":
    unittest.main()
