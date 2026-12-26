from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import threading
import time
import weakref
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timezone
from typing import Any, Literal

import httpx

logger = logging.getLogger(__name__)

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_GEMINI_FALLBACK_MODELS: tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-3-flash-preview",
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash",
    "gemini-3.7-flash",
)
DEFAULT_GCP_LOCATION = "us-central1"
GCP_CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"

TRANSIENT_COOLDOWN_SECONDS = 60.0
NOT_FOUND_COOLDOWN_SECONDS = 3600.0
DEEP_THINKING_TIMEOUT_SECONDS = 10.0
ADC_TOKEN_CACHE_TTL_SECONDS = 300.0
ADC_EXPIRY_SAFETY_MARGIN_SECONDS = 120.0

THINKING_CONFIG_ERROR_MARKERS: tuple[str, ...] = (
    "thinkingconfig",
    "thinking_config",
    "thinkingbudget",
    "thinking_budget",
)

DEEP_THINKING_EXACT_MODELS: frozenset[str] = frozenset(
    {
        "gemini-3.5-flash",
        "gemini-3.7-flash",
    }
)

GeminiAuthMode = Literal["auto", "vertex", "api_key"]
ResolvedGeminiMode = Literal["vertex", "api_key", "none"]
TokenProvider = Callable[[], Awaitable[str | None]]


def is_deep_thinking_model(model: str) -> bool:
    """Identify models that enable deep thinking by default and need tighter latency guards."""
    lower = model.strip().lower()
    if lower in DEEP_THINKING_EXACT_MODELS:
        return True
    return lower.startswith(("gemini-3.5-flash", "gemini-3.7-flash")) and "lite" not in lower


def resolve_gemini_model_chain(
    model: str | None = None,
    fallback_models: Sequence[str] | None = None,
) -> tuple[str, ...]:
    """Resolve the ordered, deduplicated Gemini fallback model chain.

    Precedence:
    - Base chain: explicit `fallback_models` arg > `SPROUT_GEMINI_FALLBACK_MODELS` (comma-separated)
      > `DEFAULT_GEMINI_FALLBACK_MODELS`.
    - Primary model: explicit `model` arg > `SPROUT_GEMINI_MODEL`. If non-empty, placed first
      in the chain and deduplicated.
    """
    if fallback_models is not None:
        base_chain = [m.strip() for m in fallback_models if isinstance(m, str) and m.strip()]
    else:
        raw_env_chain = os.getenv("SPROUT_GEMINI_FALLBACK_MODELS", "").strip()
        if raw_env_chain:
            base_chain = [part.strip() for part in raw_env_chain.split(",") if part.strip()]
        else:
            base_chain = list(DEFAULT_GEMINI_FALLBACK_MODELS)

    primary = (
        os.getenv("SPROUT_GEMINI_MODEL", "").strip()
        if model is None
        else model.strip()
    )

    combined: list[str] = []
    if primary:
        combined.append(primary)
    combined.extend(base_chain)

    deduped: list[str] = []
    seen: set[str] = set()
    for name in combined:
        if name and name not in seen:
            seen.add(name)
            deduped.append(name)

    if not deduped:
        return (DEFAULT_GEMINI_MODEL,)
    return tuple(deduped)


class GeminiModelCooldownRegistry:
    """Thread-safe in-memory cooldown tracker for Gemini fallback model rotation."""

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        self._clock: Callable[[], float] = clock or time.monotonic
        self._lock = threading.Lock()
        self._cooldowns: dict[str, tuple[float, str]] = {}
        self._unsupported_thinking_config: set[str] = set()

    def _prune_expired_locked(self, now: float) -> None:
        expired = [name for name, (expires_at, _) in self._cooldowns.items() if expires_at <= now]
        for name in expired:
            del self._cooldowns[name]

    def mark_cooldown(self, model: str, duration_seconds: float, reason: str = "") -> None:
        if duration_seconds <= 0:
            return
        now = self._clock()
        new_expiry = now + duration_seconds
        with self._lock:
            self._prune_expired_locked(now)
            existing = self._cooldowns.get(model)
            if existing is None or new_expiry > existing[0]:
                self._cooldowns[model] = (new_expiry, reason)

    def clear_cooldown(self, model: str) -> None:
        with self._lock:
            self._cooldowns.pop(model, None)

    def remaining_seconds(self, model: str) -> float:
        now = self._clock()
        with self._lock:
            self._prune_expired_locked(now)
            entry = self._cooldowns.get(model)
            if entry is None:
                return 0.0
            return max(0.0, entry[0] - now)

    def is_in_cooldown(self, model: str) -> bool:
        return self.remaining_seconds(model) > 0.0

    def mark_thinking_config_unsupported(self, model: str) -> None:
        with self._lock:
            self._unsupported_thinking_config.add(model)

    def is_thinking_config_unsupported(self, model: str) -> bool:
        with self._lock:
            return model in self._unsupported_thinking_config

    def select_attempt_order(self, models: Sequence[str]) -> list[str]:
        """Return models to try in order, skipping cooling models.

        If every model in `models` is currently in cooldown, return a single-element list
        containing the earliest-expiring model (tie-breaking by chain order) to avoid deadlock.
        """
        if not models:
            return []
        now = self._clock()
        with self._lock:
            self._prune_expired_locked(now)
            available = [m for m in models if m not in self._cooldowns]
            if available:
                return available
            earliest_model = min(models, key=lambda m: self._cooldowns[m][0])
            return [earliest_model]

    def cooldown_snapshot(self, models: Sequence[str] | None = None) -> dict[str, float]:
        """Return `{model: remaining_seconds}` for currently cooling models (secret-free)."""
        now = self._clock()
        with self._lock:
            self._prune_expired_locked(now)
            result: dict[str, float] = {}
            ordered_keys = list(models) if models is not None else list(self._cooldowns.keys())
            for name in ordered_keys:
                entry = self._cooldowns.get(name)
                if entry is not None and entry[0] > now:
                    result[name] = round(max(0.1, entry[0] - now), 1)
            for name, entry in self._cooldowns.items():
                if name not in result and entry[0] > now:
                    result[name] = round(max(0.1, entry[0] - now), 1)
            return result


def get_model_chain_status(
    fallback_models: Sequence[str] | None = None,
    cooldown_registry: GeminiModelCooldownRegistry | None = None,
    last_model_used: str | None = None,
) -> dict[str, Any]:
    """Build a secret-free status snapshot of the Gemini model chain and cooldowns."""
    chain = (
        tuple(fallback_models)
        if fallback_models is not None
        else resolve_gemini_model_chain()
    )
    registry = cooldown_registry or GeminiModelCooldownRegistry()
    cooldowns = registry.cooldown_snapshot(chain)
    attempt_order = registry.select_attempt_order(chain)
    return {
        "chain": list(chain),
        "active_model": attempt_order[0] if attempt_order else None,
        "cooldowns": cooldowns,
        "last_model_used": last_model_used,
    }


_adc_cache_lock = threading.Lock()
_adc_cached_token: tuple[str, float] | None = None
_adc_cached_google_creds: Any | None = None
_adc_inflight_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    weakref.WeakKeyDictionary()
)


def clear_adc_token_cache() -> None:
    """Clear cached Vertex ADC token and google.auth credentials (used on 401 or in tests)."""
    global _adc_cached_token, _adc_cached_google_creds
    with _adc_cache_lock:
        _adc_cached_token = None
        _adc_cached_google_creds = None


def _get_cached_adc_token() -> str | None:
    now = time.monotonic()
    with _adc_cache_lock:
        if _adc_cached_token is not None and _adc_cached_token[1] > now:
            return _adc_cached_token[0]
        return None


def _store_cached_adc_token(token: str, ttl_seconds: float = ADC_TOKEN_CACHE_TTL_SECONDS) -> None:
    if not token or ttl_seconds <= 0:
        return
    expires_at = time.monotonic() + ttl_seconds
    with _adc_cache_lock:
        global _adc_cached_token
        _adc_cached_token = (token, expires_at)


def _get_adc_loop_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    with _adc_cache_lock:
        lock = _adc_inflight_locks.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            _adc_inflight_locks[loop] = lock
        return lock


def _compute_creds_remaining_seconds(creds: Any) -> float | None:
    expiry = getattr(creds, "expiry", None)
    if not isinstance(expiry, datetime):
        return None
    expiry_utc = (
        expiry.replace(tzinfo=timezone.utc)
        if expiry.tzinfo is None
        else expiry.astimezone(timezone.utc)
    )
    return (expiry_utc - datetime.now(timezone.utc)).total_seconds()


async def _default_adc_token_lookup() -> str | None:
    """Resolve an official GCP Application Default Credentials (ADC) access token.

    Strictly uses standard GCP ADC (`google.auth` or `gcloud auth application-default`)
    with bounded in-memory TTL caching and proper subprocess cleanup on timeout.
    NEVER reads or reuses `agy` / Antigravity OAuth credentials.
    """
    cached = _get_cached_adc_token()
    if cached:
        return cached

    async with _get_adc_loop_lock():
        cached = _get_cached_adc_token()
        if cached:
            return cached

        try:
            import google.auth  # type: ignore[import-not-found]
            from google.auth.transport.requests import Request  # type: ignore[import-not-found]

            def _fetch_sync() -> tuple[str | None, float]:
                global _adc_cached_google_creds
                with _adc_cache_lock:
                    creds = _adc_cached_google_creds
                if creds is None:
                    creds, _ = google.auth.default(scopes=[GCP_CLOUD_PLATFORM_SCOPE])
                    with _adc_cache_lock:
                        _adc_cached_google_creds = creds

                token = getattr(creds, "token", None)
                remaining = _compute_creds_remaining_seconds(creds)
                needs_refresh = (
                    not token
                    or not bool(getattr(creds, "valid", False))
                    or (remaining is not None and remaining <= ADC_EXPIRY_SAFETY_MARGIN_SECONDS)
                )
                if needs_refresh:
                    creds.refresh(Request())
                    token = getattr(creds, "token", None)
                    remaining = _compute_creds_remaining_seconds(creds)

                clean_token = str(token).strip() if token else None
                if not clean_token:
                    return None, 0.0
                if remaining is not None:
                    ttl = min(
                        ADC_TOKEN_CACHE_TTL_SECONDS,
                        max(1.0, remaining - ADC_EXPIRY_SAFETY_MARGIN_SECONDS),
                    )
                else:
                    ttl = ADC_TOKEN_CACHE_TTL_SECONDS
                return clean_token, ttl

            token, ttl = await asyncio.to_thread(_fetch_sync)
            if token:
                _store_cached_adc_token(token, ttl_seconds=ttl)
                return token
        except Exception:
            pass

        proc: asyncio.subprocess.Process | None = None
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
                    _store_cached_adc_token(token, ttl_seconds=ADC_TOKEN_CACHE_TTL_SECONDS)
                    return token
        except BaseException as exc:
            if proc is not None and proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                with contextlib.suppress(Exception):
                    await proc.wait()
            if isinstance(exc, asyncio.CancelledError):
                raise

        return None


def _is_thinking_config_rejection(resp: httpx.Response) -> bool:
    """Return True only when an HTTP 400 body specifically rejects thinkingConfig/thinkingBudget."""
    try:
        body_lower = resp.text.lower()
    except Exception:
        return False
    return any(marker in body_lower for marker in THINKING_CONFIG_ERROR_MARKERS)


class GeminiRESTClient:
    """Official GCP Vertex AI (priority) & Google AI Studio Gemini REST client
    with automatic multi-model fallback chain and per-model cooldown protection.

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
        fallback_models: Sequence[str] | None = None,
        vertex_access_token: str | None = None,
        auth_mode: GeminiAuthMode = "auto",
        timeout_seconds: float = 15.0,
        thinking_model_timeout_seconds: float = DEEP_THINKING_TIMEOUT_SECONDS,
        transient_cooldown_seconds: float = TRANSIENT_COOLDOWN_SECONDS,
        not_found_cooldown_seconds: float = NOT_FOUND_COOLDOWN_SECONDS,
        cooldown_registry: GeminiModelCooldownRegistry | None = None,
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
        self.fallback_models: tuple[str, ...] = resolve_gemini_model_chain(
            model=model,
            fallback_models=fallback_models,
        )
        self.model: str = self.fallback_models[0]
        self.vertex_access_token = (
            os.getenv("VERTEX_ACCESS_TOKEN", "")
            if vertex_access_token is None
            else vertex_access_token
        ).strip()
        self.auth_mode: GeminiAuthMode = auth_mode
        self.timeout_seconds = timeout_seconds
        self.thinking_model_timeout_seconds = thinking_model_timeout_seconds
        self.transient_cooldown_seconds = transient_cooldown_seconds
        self.not_found_cooldown_seconds = not_found_cooldown_seconds
        self.cooldown_registry = cooldown_registry or GeminiModelCooldownRegistry()
        self._token_provider = token_provider
        self._transport = transport
        self.last_model_used: str | None = None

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

    def build_endpoint_url(self, model: str | None = None) -> str:
        target_model = (model or self.model).strip() or DEFAULT_GEMINI_MODEL
        mode = self.resolved_mode
        if mode == "vertex":
            if self.location == "global":
                host = "aiplatform.googleapis.com"
            else:
                host = f"{self.location}-aiplatform.googleapis.com"
            return (
                f"https://{host}/v1/projects/{self.project_id}"
                f"/locations/{self.location}/publishers/google/models/{target_model}:generateContent"
            )
        if mode == "api_key":
            return f"https://generativelanguage.googleapis.com/v1beta/models/{target_model}:generateContent"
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

    def _timeout_for_model(self, model: str) -> float:
        if is_deep_thinking_model(model):
            return min(self.timeout_seconds, self.thinking_model_timeout_seconds)
        return self.timeout_seconds

    def _prepare_payload_for_model(
        self,
        payload: dict[str, Any],
        model: str,
    ) -> tuple[dict[str, Any], bool]:
        """Inject lightweight `thinkingConfig` for deep-thinking models without mutating caller input."""
        if not is_deep_thinking_model(model):
            return payload, False
        if self.cooldown_registry.is_thinking_config_unsupported(model):
            return payload, False

        gen_cfg = payload.get("generationConfig")
        if isinstance(gen_cfg, dict) and "thinkingConfig" in gen_cfg:
            return payload, False

        cloned = dict(payload)
        new_gen_cfg = dict(gen_cfg) if isinstance(gen_cfg, dict) else {}
        new_gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
        cloned["generationConfig"] = new_gen_cfg
        return cloned, True

    def get_model_chain_status(self) -> dict[str, Any]:
        """Return secret-free model fallback chain order and active cooldown seconds."""
        return get_model_chain_status(
            fallback_models=self.fallback_models,
            cooldown_registry=self.cooldown_registry,
            last_model_used=self.last_model_used,
        )

    async def generate_content_with_model(
        self,
        payload: dict[str, Any],
    ) -> tuple[dict[str, Any], str]:
        """Invoke Gemini across the fallback chain with cooldown rotation; returns `(json, model_used)`."""
        headers = await self.build_headers()
        attempt_models = self.cooldown_registry.select_attempt_order(self.fallback_models)
        if not attempt_models:
            raise RuntimeError("No Gemini models configured in fallback chain.")

        client_kwargs: dict[str, Any] = {"timeout": self.timeout_seconds}
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        last_error: Exception | None = None
        attempts = 0

        async with httpx.AsyncClient(**client_kwargs) as client:
            for model_name in attempt_models:
                attempts += 1
                endpoint = self.build_endpoint_url(model=model_name)
                req_timeout = self._timeout_for_model(model_name)
                effective_payload, injected_thinking = self._prepare_payload_for_model(
                    payload, model_name
                )

                try:
                    resp = await client.post(
                        endpoint,
                        headers=headers,
                        json=effective_payload,
                        timeout=req_timeout,
                    )
                except httpx.TimeoutException as exc:
                    last_error = exc
                    self.cooldown_registry.mark_cooldown(
                        model_name,
                        self.transient_cooldown_seconds,
                        reason="timeout",
                    )
                    logger.warning(
                        "Gemini model=%s timed out after %.1fs; applying %.0fs cooldown",
                        model_name,
                        req_timeout,
                        self.transient_cooldown_seconds,
                    )
                    continue
                except httpx.RequestError as exc:
                    last_error = exc
                    self.cooldown_registry.mark_cooldown(
                        model_name,
                        self.transient_cooldown_seconds,
                        reason="network_error",
                    )
                    logger.warning(
                        "Gemini model=%s network error (%s); applying %.0fs cooldown",
                        model_name,
                        type(exc).__name__,
                        self.transient_cooldown_seconds,
                    )
                    continue

                # If we auto-injected thinkingConfig and the model explicitly rejected
                # thinkingConfig/thinkingBudget with HTTP 400, strip it and retry once on the SAME model.
                if (
                    resp.status_code == 400
                    and injected_thinking
                    and _is_thinking_config_rejection(resp)
                ):
                    self.cooldown_registry.mark_thinking_config_unsupported(model_name)
                    logger.info(
                        "Gemini model=%s rejected thinkingConfig with HTTP 400; retrying once without it",
                        model_name,
                    )
                    try:
                        resp = await client.post(
                            endpoint,
                            headers=headers,
                            json=payload,
                            timeout=req_timeout,
                        )
                    except httpx.TimeoutException as exc:
                        last_error = exc
                        self.cooldown_registry.mark_cooldown(
                            model_name,
                            self.transient_cooldown_seconds,
                            reason="timeout",
                        )
                        logger.warning(
                            "Gemini model=%s retry timed out after %.1fs; applying %.0fs cooldown",
                            model_name,
                            req_timeout,
                            self.transient_cooldown_seconds,
                        )
                        continue
                    except httpx.RequestError as exc:
                        last_error = exc
                        self.cooldown_registry.mark_cooldown(
                            model_name,
                            self.transient_cooldown_seconds,
                            reason="network_error",
                        )
                        logger.warning(
                            "Gemini model=%s retry network error (%s); applying %.0fs cooldown",
                            model_name,
                            type(exc).__name__,
                            self.transient_cooldown_seconds,
                        )
                        continue

                if 200 <= resp.status_code < 300:
                    data = resp.json()
                    self.cooldown_registry.clear_cooldown(model_name)
                    self.last_model_used = model_name
                    logger.info(
                        "Gemini generateContent succeeded: mode=%s model_used=%s attempts=%d",
                        self.resolved_mode,
                        model_name,
                        attempts,
                    )
                    return data, model_name

                status = resp.status_code
                last_error = httpx.HTTPStatusError(
                    f"Gemini model '{model_name}' failed with HTTP {status}",
                    request=resp.request,
                    response=resp,
                )

                if status == 404:
                    self.cooldown_registry.mark_cooldown(
                        model_name,
                        self.not_found_cooldown_seconds,
                        reason="http_404",
                    )
                    logger.warning(
                        "Gemini model=%s returned HTTP 404 (unavailable); applying %.0fs cooldown",
                        model_name,
                        self.not_found_cooldown_seconds,
                    )
                    continue

                if status in (429, 503) or status >= 500:
                    self.cooldown_registry.mark_cooldown(
                        model_name,
                        self.transient_cooldown_seconds,
                        reason=f"http_{status}",
                    )
                    logger.warning(
                        "Gemini model=%s returned HTTP %d; applying %.0fs cooldown",
                        model_name,
                        status,
                        self.transient_cooldown_seconds,
                    )
                    continue

                if status in (401, 403):
                    if (
                        status == 401
                        and self.resolved_mode == "vertex"
                        and not self.vertex_access_token
                        and self._token_provider is None
                    ):
                        clear_adc_token_cache()
                    logger.warning(
                        "Gemini auth failed with HTTP %d on model=%s; aborting fallback chain",
                        status,
                        model_name,
                    )
                    raise last_error

                if 400 <= status < 500 and status not in (404, 408, 429):
                    logger.warning(
                        "Gemini client payload rejected with HTTP %d on model=%s; aborting fallback chain",
                        status,
                        model_name,
                    )
                    raise last_error

                logger.warning(
                    "Gemini model=%s returned HTTP %d; trying next fallback model",
                    model_name,
                    status,
                )

        if last_error is not None:
            raise last_error
        raise RuntimeError("All configured Gemini fallback models failed.")

    async def generate_content(self, payload: dict[str, Any]) -> dict[str, Any]:
        data, _ = await self.generate_content_with_model(payload)
        return data

    @staticmethod
    def extract_text(response_json: dict[str, Any]) -> str:
        candidates = response_json.get("candidates") or []
        if not candidates:
            return ""
        content = candidates[0].get("content") or {}
        parts = content.get("parts") or []
        chunks = [str(part.get("text", "")) for part in parts if isinstance(part, dict) and part.get("text")]
        return "\n".join(chunks).strip()
