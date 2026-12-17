import subprocess

try:
    import ollama
except ImportError:
    ollama = None

try:
    import requests
except ModuleNotFoundError:
    requests = None

from config import get_nanobanana2_api_base_url
from config import get_nanobanana2_api_key
from config import get_hermes_model
from config import get_hermes_provider
from config import get_ollama_base_url
from config import get_text_provider

_selected_model: str | None = None


def _client():
    if ollama is None:
        raise RuntimeError(
            "The 'ollama' Python package is not installed. Install dependencies to use local LLM features."
        )
    return ollama.Client(host=get_ollama_base_url())


def list_models() -> list[str]:
    """
    Lists all models available on the local Ollama server.

    Returns:
        models (list[str]): Sorted list of model names.
    """
    response = _client().list()
    return sorted(m.model for m in response.models)


def select_model(model: str) -> None:
    """
    Sets the model to use for all subsequent generate_text calls.

    Args:
        model (str): An Ollama model name (must be already pulled).
    """
    global _selected_model
    _selected_model = model


def get_active_model() -> str | None:
    """
    Returns the currently selected model, or None if none has been selected.
    """
    return _selected_model


def _normalize_gemini_model(model_name: str | None) -> str:
    """Strip whitespace and an optional leading models/ prefix."""
    raw = str(model_name or "").strip()
    if raw.lower().startswith("models/"):
        raw = raw.split("/", 1)[1].strip()
    return raw


def _is_gemini_model(model_name: str | None) -> bool:
    """
    Returns True when the model should be routed to Google's Gemini API.
    """
    return _normalize_gemini_model(model_name).lower().startswith("gemini")


def _is_hermes_model(model_name: str | None) -> bool:
    """Returns True when the model should be routed through Hermes CLI."""
    normalized = str(model_name or "").strip().lower()
    return normalized == "hermes" or normalized.startswith("hermes:")


def _normalize_hermes_model(model_name: str | None) -> str:
    """Strip the optional hermes: prefix and fall back to configured Hermes model."""
    raw = str(model_name or "").strip()
    if raw.lower().startswith("hermes:"):
        raw = raw.split(":", 1)[1].strip()
    if not raw or raw.lower() == "hermes":
        return get_hermes_model()
    return raw


def _clean_hermes_cli_stdout(stdout: str) -> str:
    """Remove Hermes CLI diagnostic warnings from text-generation output."""
    lines = []
    for line in str(stdout or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("Warning: Unknown toolsets:"):
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def _run_hermes_chat(prompt: str, model_name: str | None = None) -> str:
    """Generate text via Hermes CLI single-query mode."""
    command = ["hermes", "chat", "-q", prompt, "--quiet"]
    model = _normalize_hermes_model(model_name)
    if model:
        command.extend(["--model", model])
    provider = get_hermes_provider()
    if provider:
        command.extend(["--provider", provider])

    completed = subprocess.run(
        command,
        input=None,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
        check=False,
    )
    if completed.returncode != 0:
        stderr = str(completed.stderr or "").strip()
        stdout = str(completed.stdout or "").strip()
        detail = stderr or stdout or f"exit code {completed.returncode}"
        raise RuntimeError(f"Hermes text generation failed: {detail}")

    response = _clean_hermes_cli_stdout(completed.stdout)
    if not response:
        raise RuntimeError("Hermes text generation returned an empty response.")
    return response


def _generate_text_with_gemini(prompt: str, model_name: str) -> str:
    """
    Generates text using the Google Generative Language API.

    Args:
        prompt (str): User prompt
        model_name (str): Gemini model name

    Returns:
        response (str): Generated text
    """
    api_key = get_nanobanana2_api_key()
    if not api_key:
        raise RuntimeError(
            "No Google API key configured. Set 'nanobanana2_api_key' or 'GEMINI_API_KEY'."
        )

    global requests
    if requests is None:
        import requests as requests_module
        requests = requests_module

    base_url = get_nanobanana2_api_base_url().rstrip("/")
    normalized_model = _normalize_gemini_model(model_name)
    endpoint = f"{base_url}/models/{normalized_model}:generateContent"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.7,
        },
    }

    response = requests.post(
        endpoint,
        headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
        json=payload,
        timeout=180,
    )
    response.raise_for_status()
    body = response.json()

    candidates = body.get("candidates") or []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        content = candidate.get("content") or {}
        if not isinstance(content, dict):
            continue
        parts = content.get("parts") or []
        answer_texts = [
            str(part.get("text", ""))
            for part in parts
            if isinstance(part, dict)
            and not part.get("thought")
            and str(part.get("text", "")).strip()
        ]
        joined = "".join(answer_texts).strip()
        if joined:
            return joined
        fallback_texts = [
            str(part.get("text", ""))
            for part in parts
            if isinstance(part, dict) and str(part.get("text", "")).strip()
        ]
        fallback = "".join(fallback_texts).strip()
        if fallback:
            return fallback

    raise RuntimeError(f"Gemini did not return a text response. Response: {body}")


def generate_text(prompt: str, model_name: str = None) -> str:
    """
    Generates text using the local Ollama server.

    Args:
        prompt (str): User prompt
        model_name (str): Optional model name override

    Returns:
        response (str): Generated text
    """
    model = str(model_name or "").strip() or str(_selected_model or "").strip()
    if get_text_provider() == "hermes" and not model:
        model = f"hermes:{get_hermes_model()}"
    if not model:
        raise RuntimeError(
            "No text model selected. Call select_model() first or pass model_name."
        )

    if _is_hermes_model(model):
        return _run_hermes_chat(prompt, model_name=_normalize_hermes_model(model)).strip()

    if _is_gemini_model(model):
        return _generate_text_with_gemini(prompt, _normalize_gemini_model(model))

    response = _client().chat(
        model=model,
        messages=[{"role": "user", "content": prompt}],
    )

    return response["message"]["content"].strip()
