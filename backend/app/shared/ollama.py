"""Configurable Ollama embedding and authenticated chat clients.

All configuration comes from backend settings; tokens are never logged or
returned to clients. Embeddings are strictly dimension-validated so a single
model-specific vector index never receives mixed dimensions.
"""

from __future__ import annotations

import math
from typing import Any

import httpx

from app.shared.config import redact_text, settings


class OllamaClientError(RuntimeError):
    """Raised when the configured Ollama endpoint fails or is misconfigured."""


class EmbeddingDimensionError(OllamaClientError):
    """Raised when an embedding response has an unexpected dimension."""


def _redact_detail(value: str) -> str:
    return redact_text(value)[:300]


def _token_value(value: object) -> str:
    if value is None:
        return ""
    return str(value.get_secret_value()) if hasattr(value, "get_secret_value") else str(value)


def _embed_headers() -> dict[str, str]:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    token = _token_value(settings.ollama_embed_token)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _chat_headers() -> dict[str, str]:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    token = _token_value(settings.ollama_chat_token)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def validate_embeddings(
    embeddings: list[list[float]],
    *,
    expected_count: int,
    expected_dimensions: int,
) -> None:
    if not isinstance(embeddings, list) or len(embeddings) != expected_count:
        raise OllamaClientError("Embedding provider returned an unexpected number of vectors.")
    for vector in embeddings:
        if not isinstance(vector, list) or len(vector) != expected_dimensions:
            raise EmbeddingDimensionError(
                f"Embedding provider returned {len(vector) if isinstance(vector, list) else 0} "
                f"dimensions; expected {expected_dimensions}."
            )
        if any(not isinstance(value, (int, float)) or not math.isfinite(value) for value in vector):
            raise OllamaClientError("Embedding provider returned a non-finite vector value.")


async def embed_texts(
    texts: list[str],
    *,
    model: str | None = None,
    expected_dimensions: int | None = None,
    base_url: str | None = None,
    token: str | None = None,
    timeout_seconds: float | None = None,
) -> list[list[float]]:
    """Embed a batch of texts with the configured Ollama `/api/embed` endpoint."""
    if not texts:
        return []
    configured_model = model or settings.ollama_embed_model
    configured_dimensions = (
        expected_dimensions
        if expected_dimensions is not None
        else settings.ollama_embed_dimensions
    )
    endpoint = (base_url or settings.ollama_embed_base_url).rstrip("/") + "/api/embed"
    headers = _embed_headers()
    if token is not None:
        if token:
            headers["Authorization"] = f"Bearer {token}"
        else:
            headers.pop("Authorization", None)
    timeout = timeout_seconds if timeout_seconds is not None else settings.ollama_timeout_seconds

    payload: dict[str, Any] = {"model": configured_model, "input": texts}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(endpoint, json=payload, headers=headers)
    except (httpx.TimeoutException, httpx.TransportError) as exc:
        raise OllamaClientError("Embedding provider is unavailable or timed out.") from exc

    if response.status_code != 200:
        raise OllamaClientError(
            f"Embedding provider returned HTTP {response.status_code}: "
            f"{_redact_detail(response.text)}"
        )
    try:
        data = response.json()
    except ValueError as exc:
        raise OllamaClientError("Embedding provider returned invalid JSON.") from exc
    if not isinstance(data, dict) or "embeddings" not in data:
        raise OllamaClientError("Embedding provider response is missing embeddings.")

    returned_model = data.get("model")
    if returned_model and returned_model != configured_model:
        raise OllamaClientError(
            "Embedding provider model mismatch: "
            f"expected {_redact_detail(configured_model)}."
        )
    embeddings = data["embeddings"]
    validate_embeddings(
        embeddings, expected_count=len(texts), expected_dimensions=configured_dimensions
    )
    return [list(vector) for vector in embeddings]


async def chat_completion(
    messages: list[dict[str, str]],
    *,
    model: str | None = None,
    temperature: float = 0.0,
    json_mode: bool = False,
    base_url: str | None = None,
    token: str | None = None,
    timeout_seconds: float | None = None,
) -> str:
    """Call the authenticated Ollama OpenAI-compatible chat proxy."""
    endpoint = (base_url or settings.ollama_chat_base_url).rstrip("/") + "/v1/chat/completions"
    headers = _chat_headers()
    if token is not None:
        if token:
            headers["Authorization"] = f"Bearer {token}"
        else:
            headers.pop("Authorization", None)
    timeout = timeout_seconds if timeout_seconds is not None else settings.ollama_chat_timeout_seconds

    payload: dict[str, Any] = {
        "model": model or settings.ollama_chat_model,
        "messages": messages,
        "temperature": temperature,
        "stream": False,
    }
    if json_mode:
        payload["format"] = "json"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(endpoint, json=payload, headers=headers)
    except (httpx.TimeoutException, httpx.TransportError) as exc:
        raise OllamaClientError("Chat provider is unavailable or timed out.") from exc

    if response.status_code != 200:
        raise OllamaClientError(
            f"Chat provider returned HTTP {response.status_code}: "
            f"{_redact_detail(response.text)}"
        )
    try:
        data = response.json()
    except ValueError as exc:
        raise OllamaClientError("Chat provider returned invalid JSON.") from exc
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise OllamaClientError("Chat provider response is missing message content.") from exc
    if not isinstance(content, str):
        raise OllamaClientError("Chat provider returned non-text message content.")
    return content
