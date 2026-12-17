import os
import json

from typing import List
from config import ROOT_DIR

def get_cache_path() -> str:
    """
    Gets the path to the cache file.

    Returns:
        path (str): The path to the cache folder
    """
    return os.path.join(ROOT_DIR, '.mp')

def get_afm_cache_path() -> str:
    """
    Gets the path to the Affiliate Marketing cache file.

    Returns:
        path (str): The path to the AFM cache folder
    """
    return os.path.join(get_cache_path(), 'afm.json')

def get_twitter_cache_path() -> str:
    """
    Gets the path to the Twitter cache file.

    Returns:
        path (str): The path to the Twitter cache folder
    """
    return os.path.join(get_cache_path(), 'twitter.json')

def get_youtube_cache_path() -> str:
    """
    Gets the path to the YouTube cache file.

    Returns:
        path (str): The path to the YouTube cache folder
    """
    return os.path.join(get_cache_path(), 'youtube.json')

def get_provider_cache_path(provider: str) -> str:
    """
    Gets the cache path for a supported account provider.

    Args:
        provider (str): The provider name ("twitter" or "youtube")

    Returns:
        path (str): The provider-specific cache path

    Raises:
        ValueError: If the provider is unsupported
    """
    if provider == "twitter":
        return get_twitter_cache_path()
    if provider == "youtube":
        return get_youtube_cache_path()

    raise ValueError(f"Unsupported provider '{provider}'. Expected 'twitter' or 'youtube'.")

def _read_json_dict(path: str) -> dict:
    """Read a JSON object cache file, returning an empty dict on corrupt/non-dict data."""
    try:
        with open(path, 'r', encoding='utf-8') as file:
            parsed = json.load(file)
    except (OSError, json.JSONDecodeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def get_accounts(provider: str) -> List[dict]:
    """
    Gets the accounts from the cache.

    Args:
        provider (str): The provider to get the accounts for

    Returns:
        account (List[dict]): The accounts
    """
    cache_path = get_provider_cache_path(provider)
    os.makedirs(get_cache_path(), exist_ok=True)

    if not os.path.exists(cache_path):
        # Create the cache file
        with open(cache_path, 'w', encoding='utf-8') as file:
            json.dump({
                "accounts": []
            }, file, indent=4, ensure_ascii=False)

    parsed = _read_json_dict(cache_path)
    accounts = parsed.get('accounts', [])
    return accounts if isinstance(accounts, list) else []

def add_account(provider: str, account: dict) -> None:
    """
    Adds an account to the cache.

    Args:
        provider (str): The provider to add the account to ("twitter" or "youtube")
        account (dict): The account to add

    Returns:
        None
    """
    cache_path = get_provider_cache_path(provider)

    # Get the current accounts
    accounts = get_accounts(provider)

    # Add the new account
    accounts.append(account)

    # Write the new accounts to the cache
    with open(cache_path, 'w', encoding='utf-8') as file:
        json.dump({
            "accounts": accounts
        }, file, indent=4, ensure_ascii=False)

def remove_account(provider: str, account_id: str) -> None:
    """
    Removes an account from the cache.

    Args:
        provider (str): The provider to remove the account from ("twitter" or "youtube")
        account_id (str): The ID of the account to remove

    Returns:
        None
    """
    # Get the current accounts
    accounts = get_accounts(provider)

    # Remove the account
    accounts = [
        account
        for account in accounts
        if not (isinstance(account, dict) and account.get('id') == account_id)
    ]

    # Write the new accounts to the cache
    cache_path = get_provider_cache_path(provider)

    with open(cache_path, 'w', encoding='utf-8') as file:
        json.dump({
            "accounts": accounts
        }, file, indent=4, ensure_ascii=False)

def get_products() -> List[dict]:
    """
    Gets the products from the cache.

    Returns:
        products (List[dict]): The products
    """
    os.makedirs(get_cache_path(), exist_ok=True)
    if not os.path.exists(get_afm_cache_path()):
        # Create the cache file
        with open(get_afm_cache_path(), 'w', encoding='utf-8') as file:
            json.dump({
                "products": []
            }, file, indent=4, ensure_ascii=False)

    parsed = _read_json_dict(get_afm_cache_path())
    products = parsed.get("products", [])
    return products if isinstance(products, list) else []
    
def add_product(product: dict) -> None:
    """
    Adds a product to the cache.

    Args:
        product (dict): The product to add

    Returns:
        None
    """
    # Get the current products
    products = get_products()

    # Add the new product
    products.append(product)

    # Write the new products to the cache
    with open(get_afm_cache_path(), 'w', encoding='utf-8') as file:
        json.dump({
            "products": products
        }, file, indent=4, ensure_ascii=False)
    
def get_results_cache_path() -> str:
    """
    Gets the path to the results cache file.

    Returns:
        path (str): The path to the results cache folder
    """
    return os.path.join(get_cache_path(), 'scraper_results.csv')

def get_news_cache_path() -> str:
    """
    Gets the path to the collected news cache file.

    Returns:
        path (str): The path to the news cache file
    """
    return os.path.join(get_cache_path(), 'news.json')

def _ensure_news_cache() -> None:
    cache_path = get_news_cache_path()
    os.makedirs(get_cache_path(), exist_ok=True)
    if not os.path.exists(cache_path):
        with open(cache_path, 'w', encoding='utf-8') as file:
            json.dump({"processed_urls": [], "latest_candidates": []}, file, indent=4)

def get_processed_news_urls() -> List[str]:
    """
    Gets previously processed news article URLs.

    Returns:
        urls (List[str]): List of processed URLs
    """
    _ensure_news_cache()

    parsed = _read_json_dict(get_news_cache_path())

    urls = parsed.get("processed_urls", [])
    if not isinstance(urls, list):
        return []

    return [str(url).strip() for url in urls if str(url).strip()]

def mark_news_processed(url: str) -> None:
    """
    Marks a news URL as processed.

    Args:
        url (str): Article URL

    Returns:
        None
    """
    normalized_url = str(url).strip()
    if not normalized_url:
        return

    _ensure_news_cache()

    parsed = _read_json_dict(get_news_cache_path())

    processed_urls = parsed.get("processed_urls", [])
    if not isinstance(processed_urls, list):
        processed_urls = []

    if normalized_url not in processed_urls:
        processed_urls.append(normalized_url)

    parsed["processed_urls"] = processed_urls[-500:]

    with open(get_news_cache_path(), 'w', encoding='utf-8') as file:
        json.dump(parsed, file, indent=4, ensure_ascii=False)

def save_latest_news_candidates(candidates: List[dict]) -> None:
    """
    Saves the latest ranked news candidates for later inspection.

    Args:
        candidates (List[dict]): Ranked candidates

    Returns:
        None
    """
    _ensure_news_cache()

    parsed = _read_json_dict(get_news_cache_path())

    parsed["latest_candidates"] = candidates

    with open(get_news_cache_path(), 'w', encoding='utf-8') as file:
        json.dump(parsed, file, indent=4, ensure_ascii=False)

def get_latest_news_candidates() -> List[dict]:
    """
    Gets the latest ranked news candidates.

    Returns:
        candidates (List[dict]): Latest candidates
    """
    _ensure_news_cache()

    parsed = _read_json_dict(get_news_cache_path())

    candidates = parsed.get("latest_candidates", [])
    if not isinstance(candidates, list):
        return []

    return candidates
