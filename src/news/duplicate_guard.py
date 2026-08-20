from __future__ import annotations

import json
import os
import re
import time
from contextlib import contextmanager
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

TITLE_SIMILARITY_THRESHOLD = 0.90
TITLE_TOKEN_OVERLAP_THRESHOLD = 0.82
PENDING_UPLOAD_STALE_SECONDS = 6 * 60 * 60
SEMANTIC_TOPIC_WINDOW_SECONDS = 72 * 60 * 60
_LOCK_STALE_SECONDS = 10 * 60
_TRACKING_QUERY_PREFIXES = ("utm_",)
_TRACKING_QUERY_KEYS = {"fbclid", "gclid", "igshid", "mc_cid", "mc_eid", "ref", "ref_src"}


def normalize_text(value: Any) -> str:
    return " ".join(str(value or "").strip().casefold().split())


def normalize_title(value: Any) -> str:
    text = normalize_text(value)
    text = re.sub(r"[\[\]【】()（）{}<>〈〉:：|｜,，.!?！？'\"“”‘’]", " ", text)
    return " ".join(text.split())


def canonicalize_url(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
    except ValueError:
        return normalize_text(raw).rstrip("/")
    scheme = (parts.scheme or "https").lower()
    netloc = parts.netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]
    path = re.sub(r"/+", "/", parts.path or "/").rstrip("/") or "/"
    query_items = []
    for key, val in parse_qsl(parts.query, keep_blank_values=True):
        key_l = key.lower()
        if key_l in _TRACKING_QUERY_KEYS or any(key_l.startswith(prefix) for prefix in _TRACKING_QUERY_PREFIXES):
            continue
        query_items.append((key_l, val))
    query = urlencode(sorted(query_items), doseq=True)
    return urlunsplit((scheme, netloc, path, query, ""))


def article_urls(item: dict[str, Any]) -> set[str]:
    urls: set[str] = set()
    for key in ("article_url", "canonical_url", "url", "source_url", "link"):
        url = canonicalize_url(item.get(key))
        if url:
            urls.add(url)
    article = item.get("article")
    if isinstance(article, dict):
        urls.update(article_urls(article))
    return urls


def article_titles(item: dict[str, Any]) -> set[str]:
    """Return every trustworthy title variant carried through the pipeline.

    Upload rows keep both the source article title and the generated Korean
    metadata title. Comparing only the first one lost cross-language and
    publisher-rewrite duplicates, so both are evidence for the same item.
    """
    titles: set[str] = set()
    for key in ("article_title", "title"):
        title = normalize_title(item.get(key))
        if title:
            titles.add(title)
    metadata = item.get("metadata")
    if isinstance(metadata, dict):
        title = normalize_title(metadata.get("title"))
        if title:
            titles.add(title)
    article = item.get("article")
    if isinstance(article, dict):
        titles.update(article_titles(article))
    return titles


def article_title(item: dict[str, Any]) -> str:
    """Backward-compatible primary title accessor."""
    titles = article_titles(item)
    return sorted(titles, key=lambda value: (-len(value), value))[0] if titles else ""


def titles_similar(left: str, right: str) -> bool:
    left = normalize_title(left)
    right = normalize_title(right)
    if not left or not right:
        return False
    if left == right:
        return True
    if SequenceMatcher(None, left, right).ratio() >= TITLE_SIMILARITY_THRESHOLD:
        return True
    left_tokens = set(left.split())
    right_tokens = set(right.split())
    if not left_tokens or not right_tokens:
        return False
    overlap = len(left_tokens & right_tokens) / max(1, min(len(left_tokens), len(right_tokens)))
    return overlap >= TITLE_TOKEN_OVERLAP_THRESHOLD


_TOPIC_STOPWORDS = {
    "a", "an", "as", "at", "for", "in", "of", "on", "the", "to", "with",
    "and", "is", "are", "be", "it", "this", "that", "technology", "introduces",
    "new", "starts", "start", "started", "begins", "begin", "began", "secured",
    "launch", "launches", "launched", "shipping", "shipments", "ships",
    "새", "신제품", "시작", "개시", "출시", "공개", "발표", "국내", "한국",
    "왜", "이유", "어떻게", "얼마나", "정말", "다시", "주목", "예고",
}
_CANONICAL_SUBSTITUTIONS = (
    (r"(?:에스케이|sk)[\s-]*하이닉스", "skhynix"),
    (r"sk[\s-]+hynix", "skhynix"),
    (r"삼성\s*sds|samsung[\s-]*sds", "samsungsds"),
    (r"삼성\s*디스플레이|samsung[\s-]+display", "samsung display"),
    (r"삼성(?:전자)?", "samsung"),
    (r"애플", "apple"),
    (r"엔비디아", "nvidia"),
    (r"에이엠디", "amd"),
    (r"아이폰(?!\s*\d)|iphone(?!\s*\d)", "apple iphone"),
    (r"아이폰\s*(\d+)", r"iphone \1"),
    (r"갤럭시", "galaxy"),
    (r"라이젠", "ryzen"),
    (r"인공지능", "ai"),
    (r"(?:ai\s*)?(?:글래스|안경)|smart[\s-]*glasses?|ai[\s-]*glasses?", " smartglasses "),
    (r"서비스형\s*npu|npu\s*서비스|npu[\s-]*aas", " npuaas "),
    (r"교체형|탈착식|removable|replaceable", " removable "),
    (r"배터리폰", " battery phone "),
    (r"스마트폰|휴대폰|smartphones?", " phone "),
    (r"batteries", "battery"),
    (r"플렉스\s*티타늄|flex[\s-]*titanium", " flextitanium "),
    (r"폴더블|foldables?", " foldable "),
    (r"디스플레이|화면|displays?", " display "),
    (r"스마트\s*워치|워치|smart[\s-]*watch(?:es)?", " watch "),
    (r"사전\s*예약|예약\s*판매|사전\s*판매|pre[\s-]*orders?", " preorderevent "),
    (r"preorderevent\s*\d+(?:\.\d+)?\s*(?:만|천)?\s*(?:대|건)(?:\s*역대\s*(?:최다|기록))?", " preorderevent salesresultevent "),
    (r"대량\s*생산|양산|mass[\s-]*production", " massproductionevent "),
    (r"판매량|판매\s*기록|sales?\s+(?:reach|hit|record)|orders?\s+(?:reach|hit)|new\s+record", " salesresultevent "),
    (r"독립\s*(?:검증|시험)|내구성\s*(?:검증|시험|테스트)|independent\s+(?:test|validation)|durability\s+test|survives?", " validationevent "),
    (r"가격\s*확정|출고가\s*확정|official\s+(?:korean\s+)?price\s+confirmed", " priceconfirmedevent "),
    (r"(?:fda\s+)?(?:certification|certified|approvals?|approved)|인증|(?:규제\s*)?승인", " certificationevent "),
    (r"recalls?|recalled|recalling|리콜", " recallevent "),
    (r"리뷰|reviews?", " reviewevent "),
    (r"출시|내놨다|내놓았다|공개|발표|unveils?|introduces?|launch(?:es|ed)?", " launchevent "),
)
_BRAND_TOKENS = {"skhynix", "samsung", "samsungsds", "apple", "nvidia", "amd", "intel", "qualcomm"}
_SUPPLIER_BRAND_TOKENS = {"skhynix", "samsung", "samsungsds", "amd", "intel", "qualcomm"}
_EVENT_TOKENS = {"preorderevent", "massproductionevent", "reviewevent", "launchevent"}
_MATERIAL_NOVELTY_TOKENS = {
    "salesresultevent", "validationevent", "priceconfirmedevent",
    "certificationevent", "recallevent",
}
_UNCONFIRMED_MATERIAL_EVENT_PATTERN = re.compile(
    r"\b(?:not|never|no|without|awaits?|awaiting|pending|seeks?|seeking|"
    r"applies?|application|rumou?r(?:ed|s)?|unconfirmed|alleged|possible|potential|"
    r"may|might|could)\b|"
    r"아직|받지\s*못|안\s*받|되지\s*않|대기|신청|추진|예정|미확인|확인되지|"
    r"가능성|검토|부인|루머|소문|아님|아니다|사실\s*(?:이\s*)?없|"
    r"(?:certificationevent|recallevent)\s*설",
    re.IGNORECASE,
)
_TOPIC_CORE_TOKENS = {
    "ai", "battery", "china", "display", "flextitanium", "foldable", "galaxy",
    "gpu", "hbm", "iphone", "npu", "npuaas", "phone", "removable", "smartglasses",
    "watch", "appleintelligence", "preorderevent", "massproductionevent", "launchevent",
}
_MODEL_PATTERN = re.compile(
    r"(?<![a-z0-9])(?:hbm\s*\d+[a-z0-9]*|rtx\s*\d+[a-z0-9]*|gtx\s*\d+[a-z0-9]*|"
    r"iphone\s*\d+[a-z0-9]*|galaxy\s*(?:z\s*)?(?:fold|flip|폴드|플립)\s*\d+[a-z0-9]*|"
    r"galaxy\s*a\s*\d+[a-z0-9]*|galaxy\s*[sz]\s*\d+[a-z0-9]*|[sz]\s*\d{2}[a-z0-9]*|"
    r"ryzen(?:\s*\d+)?\s*\d{4,5}[a-z0-9]*|\d{4,5}x3d|core\s*ultra\s*\d+[a-z0-9]*|"
    r"m\s*\d+[a-z0-9]*)(?![a-z0-9])",
    re.IGNORECASE,
)


def _canonical_semantic_text(title: str) -> str:
    text = normalize_title(title)
    for pattern, replacement in _CANONICAL_SUBSTITUTIONS:
        text = re.sub(pattern, replacement, text, flags=re.IGNORECASE)
    return " ".join(text.split())


def _model_identifiers(title: str) -> set[str]:
    canonical = _canonical_semantic_text(title)
    models = {re.sub(r"\s+", "", match.casefold()) for match in _MODEL_PATTERN.findall(canonical)}
    for model in tuple(models):
        fold_generation = re.fullmatch(r"galaxyz?(?:fold|flip|폴드|플립)(\d+[a-z0-9]*)", model)
        if fold_generation:
            models.add(f"galaxyz{fold_generation.group(1)}")
    return models


def _topic_tokens(title: str) -> set[str]:
    normalized = _canonical_semantic_text(title)
    return {
        token
        for token in re.findall(r"[a-z0-9가-힣]+", normalized)
        if len(token) > 1 and token not in _TOPIC_STOPWORDS
    }


def _models_conflict(left: str, right: str) -> bool:
    left_models = _model_identifiers(left)
    right_models = _model_identifiers(right)
    return bool(left_models and right_models and left_models.isdisjoint(right_models))


def _unknown_supplier_identifier(title: str) -> str:
    """Return a leading, otherwise-unknown supplier in a launch headline."""
    canonical = _canonical_semantic_text(title)
    match = re.match(
        r"([a-z가-힣][a-z0-9가-힣-]*)(?:\s+[a-z0-9가-힣-]+){0,3}\s+launchevent\b",
        canonical,
    )
    if not match:
        return ""
    token = match.group(1)
    if token in _BRAND_TOKENS or token in _TOPIC_CORE_TOKENS or token in _TOPIC_STOPWORDS:
        return ""
    return token


def _confirmed_material_novelty_tokens(title: str, tokens: set[str]) -> set[str]:
    novelty = tokens & _MATERIAL_NOVELTY_TOKENS
    if not novelty & {"certificationevent", "recallevent"}:
        return novelty
    canonical = _canonical_semantic_text(title)
    if not _UNCONFIRMED_MATERIAL_EVENT_PATTERN.search(canonical):
        return novelty
    return novelty - {"certificationevent", "recallevent"}


def _semantic_facts_conflict(left: str, right: str) -> bool:
    if _models_conflict(left, right):
        return True
    left_tokens = _topic_tokens(left)
    right_tokens = _topic_tokens(right)
    left_brands = left_tokens & _BRAND_TOKENS
    right_brands = right_tokens & _BRAND_TOKENS
    if left_brands and right_brands and left_brands.isdisjoint(right_brands):
        return True
    left_suppliers = left_brands & _SUPPLIER_BRAND_TOKENS
    right_suppliers = right_brands & _SUPPLIER_BRAND_TOKENS
    if left_suppliers and right_suppliers and left_suppliers.isdisjoint(right_suppliers):
        return True
    left_unknown_supplier = _unknown_supplier_identifier(left)
    right_unknown_supplier = _unknown_supplier_identifier(right)
    if left_unknown_supplier and right_unknown_supplier and left_unknown_supplier != right_unknown_supplier:
        return True
    left_events = left_tokens & _EVENT_TOKENS
    right_events = right_tokens & _EVENT_TOKENS
    left_novelty = _confirmed_material_novelty_tokens(left, left_tokens)
    right_novelty = _confirmed_material_novelty_tokens(right, right_tokens)
    if left_novelty != right_novelty and (left_novelty or right_novelty):
        # Confirmed prices, measured sales, and independent validation are
        # materially new follow-up facts, not publisher rewrites.
        return True
    return bool(left_events and right_events and left_events.isdisjoint(right_events))


def _source_fact_titles(item: dict[str, Any]) -> set[str]:
    """Prefer source-article wording over generated metadata for fact guards."""
    titles: set[str] = set()
    title = normalize_title(item.get("article_title"))
    if title:
        titles.add(title)
    article = item.get("article")
    if isinstance(article, dict):
        nested_title = normalize_title(article.get("article_title") or article.get("title"))
        if nested_title:
            titles.add(nested_title)
    return titles or article_titles(item)


def _items_semantic_facts_conflict(left: dict[str, Any], right: dict[str, Any]) -> bool:
    return any(
        _semantic_facts_conflict(left_title, right_title)
        for left_title in _source_fact_titles(left)
        for right_title in _source_fact_titles(right)
    )


def semantic_topics_similar(left: str, right: str) -> bool:
    """Deterministic lexical topic match with explicit model/entity/event guards."""
    if _semantic_facts_conflict(left, right):
        return False
    left_tokens = _topic_tokens(left)
    right_tokens = _topic_tokens(right)
    common = left_tokens & right_tokens
    common_brands = common & _BRAND_TOKENS
    common_core = common & _TOPIC_CORE_TOKENS
    common_events = common & _EVENT_TOKENS
    if common_brands and len(common_core) >= 2:
        return True
    if common_brands and common_events and common_core:
        return True
    if len(common_core) >= 3:
        return True
    if len(common) < 3:
        return False
    overlap = len(common) / max(1, min(len(left_tokens), len(right_tokens)))
    return overlap >= 0.45


def _is_recent_topic_item(item: dict[str, Any], now: float) -> bool:
    raw_timestamp = item.get("uploaded_at_unix") or item.get("reserved_at_unix")
    if raw_timestamp in (None, ""):
        # Legacy rows have no timestamp; retain the prior conservative behavior.
        return True
    try:
        timestamp = float(raw_timestamp)
    except (TypeError, ValueError):
        return True
    return now - timestamp <= SEMANTIC_TOPIC_WINDOW_SECONDS


def is_stale_pending_upload(
    item: dict[str, Any],
    *,
    now: float | None = None,
    stale_seconds: int = PENDING_UPLOAD_STALE_SECONDS,
) -> bool:
    """Return whether a pending-upload reservation is too old to block reuse."""
    if item.get("upload_status") != "pending_upload":
        return False
    try:
        reserved_at = float(item.get("reserved_at_unix") or 0)
    except (TypeError, ValueError):
        reserved_at = 0
    if reserved_at <= 0:
        return True
    return (time.time() if now is None else now) - reserved_at > stale_seconds


def active_history_items(
    items: Iterable[dict[str, Any]],
    *,
    now: float | None = None,
    stale_seconds: int = PENDING_UPLOAD_STALE_SECONDS,
) -> list[dict[str, Any]]:
    """Drop stale pending-upload reservations from duplicate comparisons."""
    active: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if is_stale_pending_upload(item, now=now, stale_seconds=stale_seconds):
            continue
        active.append(item)
    return active


def duplicate_reason(
    candidate: dict[str, Any],
    existing_items: Iterable[dict[str, Any]],
    *,
    now: float | None = None,
) -> str | None:
    comparison_time = time.time() if now is None else now
    candidate_urls = article_urls(candidate)
    candidate_titles = article_titles(candidate)
    for item in active_history_items(existing_items, now=comparison_time):
        existing_urls = article_urls(item)
        if candidate_urls and existing_urls and candidate_urls & existing_urls:
            return "url"
        existing_titles = article_titles(item)
        title_comparison_active = (
            item.get("upload_status") in {"upload_started", "unknown_upload_outcome"}
            or _is_recent_topic_item(item, comparison_time)
        )
        candidate_source_title = normalize_title(candidate.get("article_title"))
        existing_source_title = normalize_title(item.get("article_title"))
        if title_comparison_active and candidate_source_title and existing_source_title:
            if candidate_source_title == existing_source_title:
                return "title_similarity"
            if (
                not _semantic_facts_conflict(candidate_source_title, existing_source_title)
                and titles_similar(candidate_source_title, existing_source_title)
            ):
                # Top-level source titles are more trustworthy than conflicting
                # nested/generated metadata, but model/event conflicts still win.
                return "title_similarity"
        if candidate_titles and existing_titles and _items_semantic_facts_conflict(candidate, item):
            # Item-level source facts dominate generic generated-title matches,
            # but not a trustworthy top-level source-title match handled above.
            continue
        if candidate_titles and existing_titles and title_comparison_active:
            for candidate_title in candidate_titles:
                for existing_title in existing_titles:
                    if _semantic_facts_conflict(candidate_title, existing_title):
                        continue
                    if titles_similar(candidate_title, existing_title):
                        return "title_similarity"
                    if semantic_topics_similar(candidate_title, existing_title):
                        return "semantic_topic"
    return None


def load_history(history_path: Path) -> list[dict[str, Any]]:
    if not history_path.exists():
        return []
    try:
        data = json.loads(history_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ValueError(f"Upload history is unreadable: {history_path}") from exc
    if not isinstance(data, list):
        raise ValueError(f"Upload history must contain a list: {history_path}")
    return data


def atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temp_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    os.replace(temp_path, path)


def write_history(history_path: Path, history: list[dict[str, Any]]) -> None:
    atomic_write_json(history_path, history)


@contextmanager
def file_lock(lock_path: Path, stale_seconds: int = _LOCK_STALE_SECONDS):
    """Hold a process-lifetime OS lock without deleting a shared path marker."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    del stale_seconds  # Retained for call compatibility; OS releases locks on process exit.
    os_lock_path = lock_path.with_name(f"{lock_path.name}.oslock")
    with os_lock_path.open("a+b") as lock_file:
        if os.name == "nt":
            import msvcrt

            lock_file.seek(0)
            while True:
                try:
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.2)
            try:
                yield
            finally:
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
