from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable
from typing import Any, Literal

import httpx

DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
DEFAULT_GCP_LOCATION = "us-central1"
GCP_CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"

GeminiAuthMode = Literal["auto", "vertex", "api_key"]
ResolvedGeminiMode = Literal["vertex", "api_key", "none"]
TokenProvider = Callable[[], Awaitable[str | None]]


async def _default_adc_token_lookup() -> str | None:
    """Resolve an official GCP Application Default Credentials (ADC) access token.

    Strictly uses standard GCP ADC (`google.auth` or `gcloud auth application-default`).
    NEVER reads or reuses `agy` / Antigravity OAuth credentials.
    """
    try:
        import google.auth  # type: ignore[import-not-found]
        from google.auth.transport.requests import Request  # type: ignore[import-not-found]

        def _fetch_sync() -> str | None:
            creds, _ = google.auth.default(scopes=[GCP_CLOUD_PLATFORM_SCOPE])
            creds.refresh(Request())
            token = getattr(creds, "token", None)
            return str(token).strip() if token else None

        token = await asyncio.to_thread(_fetch_sync)
        if token:
            return token
    except Exception:
        pass

    try:
        proc = await asyncio.create_subprocess_exec(
            "gcloud",
            "auth",
            "application-default",
            "print-access-token",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=5.0)
        if proc.returncode == 0:
            token = stdout.decode("utf-8", errors="ignore").strip()
            if token:
                return token
    except Exception:
        pass

    return None


class GeminiRESTClient:
    """Official GCP Vertex AI (priority) & Google AI Studio Gemini REST client.

    Auth resolution (environment variables only; never hardcodes or prints secrets,
    and NEVER borrows or reuses `agy` Antigravity OAuth credentials):
    1. GCP Vertex AI: `GOOGLE_CLOUD_PROJECT` (+ optional `GOOGLE_CLOUD_LOCATION`,
       default `us-central1`, and `VERTEX_ACCESS_TOKEN` or GCP ADC).
    2. Google AI Studio / Gemini API: `GEMINI_API_KEY`.
    """

    def __init__(
        self,
        project_id: str | None = None,
        location: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        vertex_access_token: str | None = None,
        auth_mode: GeminiAuthMode = "auto",
        timeout_seconds: float = 15.0,
        token_provider: TokenProvider | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.project_id = (
            os.getenv("GOOGLE_CLOUD_PROJECT", "") if project_id is None else project_id
        ).strip()
        self.location = (
            os.getenv("GOOGLE_CLOUD_LOCATION", DEFAULT_GCP_LOCATION) if location is None else location
        ).strip() or DEFAULT_GCP_LOCATION
        self.api_key = (os.getenv("GEMINI_API_KEY", "") if api_key is None else api_key).strip()
        self.model = (
            os.getenv("SPROUT_GEMINI_MODEL", DEFAULT_GEMINI_MODEL) if model is None else model
        ).strip() or DEFAULT_GEMINI_MODEL
        self.vertex_access_token = (
            os.getenv("VERTEX_ACCESS_TOKEN", "")
            if vertex_access_token is None
            else vertex_access_token
        ).strip()
        self.auth_mode: GeminiAuthMode = auth_mode
        self.timeout_seconds = timeout_seconds
        self._token_provider = token_provider
        self._transport = transport

    @property
    def resolved_mode(self) -> ResolvedGeminiMode:
        if self.auth_mode == "vertex":
            return "vertex" if self.project_id else "none"
        if self.auth_mode == "api_key":
            return "api_key" if self.api_key else "none"
        if self.project_id:
            return "vertex"
        if self.api_key:
            return "api_key"
        return "none"

    @property
    def is_configured(self) -> bool:
        return self.resolved_mode != "none"

    def build_endpoint_url(self) -> str:
        mode = self.resolved_mode
        if mode == "vertex":
            if self.location == "global":
                host = "aiplatform.googleapis.com"
            else:
                host = f"{self.location}-aiplatform.googleapis.com"
            return (
                f"https://{host}/v1/projects/{self.project_id}"
                f"/locations/{self.location}/publishers/google/models/{self.model}:generateContent"
            )
        if mode == "api_key":
            return f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        raise RuntimeError("Gemini client is not configured with Vertex AI or Gemini API credentials.")

    async def resolve_vertex_token(self) -> str | None:
        if self.vertex_access_token:
            return self.vertex_access_token
        if self._token_provider is not None:
            return await self._token_provider()
        return await _default_adc_token_lookup()

    async def build_headers(self) -> dict[str, str]:
        mode = self.resolved_mode
        if mode == "vertex":
            token = await self.resolve_vertex_token()
            if not token:
                raise RuntimeError("No official GCP Vertex AI access token available.")
            return {
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            }
        if mode == "api_key":
            return {
                "x-goog-api-key": self.api_key,
                "Content-Type": "application/json",
            }
        raise RuntimeError("Gemini client is not configured.")

    async def generate_content(self, payload: dict[str, Any]) -> dict[str, Any]:
        endpoint = self.build_endpoint_url()
        headers = await self.build_headers()

        client_kwargs: dict[str, Any] = {"timeout": self.timeout_seconds}
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        async with httpx.AsyncClient(**client_kwargs) as client:
            resp = await client.post(endpoint, headers=headers, json=payload)
            resp.raise_for_status()
            return resp.json()

    @staticmethod
    def extract_text(response_json: dict[str, Any]) -> str:
        candidates = response_json.get("candidates") or []
        if not candidates:
            return ""
        content = candidates[0].get("content") or {}
        parts = content.get("parts") or []
        chunks = [str(part.get("text", "")) for part in parts if isinstance(part, dict) and part.get("text")]
        return "\n".join(chunks).strip()
