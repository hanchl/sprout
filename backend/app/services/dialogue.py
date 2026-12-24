from __future__ import annotations

import os
import re
from collections.abc import Sequence
from typing import Any, Protocol

import httpx

from app.curriculum import CurriculumStore
from app.models import (
    DialogueTurnRequest,
    DialogueTurnResponse,
    DialogueTurnScript,
    LessonUnit,
    VisemeID,
    VisemeTimelineCue,
)
from app.services.budget_guard import GCPBudgetGuard
from app.services.gemini_client import (
    GeminiAuthMode,
    GeminiModelCooldownRegistry,
    GeminiRESTClient,
    TokenProvider,
)

# Strictly enforced blocklist to ensure child-safe 6-year-old responses even if an external LLM is enabled.
UNSAFE_WORDS: frozenset[str] = frozenset(
    {
        "stupid",
        "dumb",
        "idiot",
        "hate",
        "kill",
        "wrong",
        "fail",
        "bad",
        "terrible",
        "ugly",
        "shut up",
    }
)


def build_viseme_timeline(text: str, focus_viseme: VisemeID) -> list[VisemeTimelineCue]:
    """Generates a lightweight millisecond Viseme animation timeline for the virtual teacher."""
    cleaned = re.sub(r"[^a-zA-Z\s]", " ", text.lower()).strip()
    if not cleaned:
        return [
            VisemeTimelineCue(start_ms=0, duration_ms=260, viseme_id=focus_viseme, intensity=0.95),
            VisemeTimelineCue(start_ms=260, duration_ms=200, viseme_id="EE_WIDE_SMILE", intensity=0.75),
        ]

    tokens = [tok for tok in cleaned.split() if tok]
    cues: list[VisemeTimelineCue] = []
    cursor_ms = 0

    for word in tokens[:14]:
        viseme = _word_to_primary_viseme(word, default=focus_viseme)
        duration = max(140, min(320, 110 + len(word) * 28))
        cues.append(
            VisemeTimelineCue(
                start_ms=cursor_ms,
                duration_ms=duration,
                viseme_id=viseme,
                intensity=1.0 if viseme == focus_viseme else 0.82,
            )
        )
        cursor_ms += duration + 40

    # End with a warm teacher smile
    cues.append(
        VisemeTimelineCue(
            start_ms=cursor_ms,
            duration_ms=240,
            viseme_id="EE_WIDE_SMILE",
            intensity=0.85,
        )
    )
    return cues


def _word_to_primary_viseme(word: str, default: VisemeID) -> VisemeID:
    if "th" in word:
        return "TH_TONGUE"
    if "sh" in word or "ch" in word:
        return "SH_CH_FUNNEL"
    if word.startswith(("f", "v")) or "f" in word:
        return "F_V_BITE"
    if "oo" in word or "ui" in word or word in ("you", "to", "too", "blue", "zoo"):
        return "OO_ROUND_LIPS"
    if "ee" in word or "ea" in word or word in ("me", "we", "see", "please", "sweet"):
        return "EE_WIDE_SMILE"
    if word.startswith("r") or "gr" in word:
        return "R_CURL"
    if word.startswith("l") or "ll" in word:
        return "L_TIP_UP"
    if word.startswith(("m", "b", "p")):
        return "M_B_P_CLOSED"
    if word.startswith(("s", "z")):
        return "S_Z_TEETH"
    if "a" in word:
        return "AE_BIG_OPEN"
    return default


def enforce_child_safe_reply(candidate_en: str, fallback_en: str) -> str:
    """Guarantees short, warm, age-appropriate English (<= 14 words, zero harsh wording)."""
    normalized = " ".join(candidate_en.strip().split())
    if not normalized:
        return fallback_en
    lower = normalized.lower()
    if any(bad in lower for bad in UNSAFE_WORDS):
        return fallback_en
    words = normalized.split()
    if len(words) > 14:
        return fallback_en
    return normalized


class ExternalDialogueProvider(Protocol):
    async def generate_reply(
        self,
        unit: LessonUnit,
        script: DialogueTurnScript,
        child_utterance: str,
    ) -> str | None:
        ...


class GeminiDialogueProvider:
    """Primary cloud dialogue provider using GCP Vertex AI (priority) or Gemini API.

    Reads credentials strictly from official environment variables (`GOOGLE_CLOUD_PROJECT`,
    `GOOGLE_CLOUD_LOCATION`, `VERTEX_ACCESS_TOKEN`/ADC, `GEMINI_API_KEY`, `SPROUT_GEMINI_MODEL`).
    NEVER borrows or reuses `agy` Antigravity OAuth credentials.
    """

    uses_gcp_budget: bool = True

    def __init__(
        self,
        project_id: str | None = None,
        location: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        fallback_models: Sequence[str] | None = None,
        vertex_access_token: str | None = None,
        auth_mode: GeminiAuthMode = "auto",
        timeout_seconds: float = 10.0,
        cooldown_registry: GeminiModelCooldownRegistry | None = None,
        token_provider: TokenProvider | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        client: GeminiRESTClient | None = None,
    ) -> None:
        self.client = client or GeminiRESTClient(
            project_id=project_id,
            location=location,
            api_key=api_key,
            model=model,
            fallback_models=fallback_models,
            vertex_access_token=vertex_access_token,
            auth_mode=auth_mode,
            timeout_seconds=timeout_seconds,
            cooldown_registry=cooldown_registry,
            token_provider=token_provider,
            transport=transport,
        )
        self.last_model_used: str | None = None

    @property
    def is_configured(self) -> bool:
        return self.client.is_configured

    @property
    def provider_name(self) -> str:
        if self.client.resolved_mode == "vertex":
            return "gemini_vertex_safe"
        if self.client.resolved_mode == "api_key":
            return "gemini_api_safe"
        return "curriculum_local"

    def build_request_payload(
        self,
        unit: LessonUnit,
        script: DialogueTurnScript,
        child_utterance: str,
    ) -> dict[str, Any]:
        system_prompt = (
            "You are Miss Sprout, a warm English teacher for a 6-year-old Chinese beginner. "
            "Reply in 1-2 super short, cheerful English sentences (max 12 words total). "
            "Use simple A0 vocabulary only. Never say wrong, fail, bad, or no. "
            "If the child missed the target word, gently recast it in a fun sentence."
        )
        user_prompt = (
            f"Unit: {unit.title_en}. Teacher asked: '{script.teacher_prompt_en}'. "
            f"Target viseme: {script.target_viseme_id}. "
            f"Expected keywords: {script.expected_keywords}. "
            f"Child said: '{child_utterance or '(quiet smile)'}'."
        )
        return {
            "systemInstruction": {
                "parts": [{"text": system_prompt}],
            },
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": user_prompt}],
                }
            ],
            "generationConfig": {
                "temperature": 0.4,
                "maxOutputTokens": 64,
            },
        }

    async def generate_reply_with_model(
        self,
        unit: LessonUnit,
        script: DialogueTurnScript,
        child_utterance: str,
    ) -> tuple[str | None, str | None]:
        if not self.is_configured:
            return None, None

        payload = self.build_request_payload(unit, script, child_utterance)
        response_json, model_used = await self.client.generate_content_with_model(payload)
        self.last_model_used = model_used
        text = GeminiRESTClient.extract_text(response_json)
        return (text or None), model_used

    async def generate_reply(
        self,
        unit: LessonUnit,
        script: DialogueTurnScript,
        child_utterance: str,
    ) -> str | None:
        text, _ = await self.generate_reply_with_model(unit, script, child_utterance)
        return text


class OpenAICompatibleDialogueProvider:
    """Optional external LLM adapter (disabled unless SPROUT_LLM_API_KEY is set)."""

    provider_name: str = "external_llm_safe"

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
    ) -> None:
        self.api_key = (
            os.getenv("SPROUT_LLM_API_KEY", "") if api_key is None else api_key
        ).strip()
        raw_base = (
            os.getenv("SPROUT_LLM_BASE_URL", "https://api.openai.com/v1")
            if base_url is None
            else base_url
        )
        self.base_url = raw_base.rstrip("/")
        self.model = (
            os.getenv("SPROUT_LLM_MODEL", "gpt-4o-mini") if model is None else model
        ).strip()

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key)

    async def generate_reply(
        self,
        unit: LessonUnit,
        script: DialogueTurnScript,
        child_utterance: str,
    ) -> str | None:
        if not self.is_configured:
            return None

        system_prompt = (
            "You are Miss Sprout, a warm English teacher for a 6-year-old Chinese beginner. "
            "Reply in 1-2 super short, cheerful English sentences (max 12 words total). "
            "Use simple A0 vocabulary only. Never say wrong, fail, or no. "
            "If the child missed the target word, gently recast it in a fun sentence."
        )
        user_prompt = (
            f"Unit: {unit.title_en}. Teacher asked: '{script.teacher_prompt_en}'. "
            f"Expected keywords: {script.expected_keywords}. "
            f"Child said: '{child_utterance or '(quiet smile)'}'."
        )

        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={
                    "model": self.model,
                    "temperature": 0.4,
                    "max_tokens": 48,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                },
            )
            resp.raise_for_status()
            data = resp.json()
            return data["choices"][0]["message"]["content"]


class ChildSafeDialogueService:
    """Curriculum-anchored dialogue engine for 6-year-olds with Viseme timeline synthesis."""

    def __init__(
        self,
        curriculum: CurriculumStore,
        external_provider: ExternalDialogueProvider | None = None,
        budget_guard: GCPBudgetGuard | None = None,
    ) -> None:
        self.curriculum = curriculum
        self.external_provider = external_provider
        self.budget_guard = budget_guard or GCPBudgetGuard.from_env()

    @property
    def active_provider_name(self) -> str:
        if self.external_provider is None:
            return "curriculum_local"
        return str(getattr(self.external_provider, "provider_name", "external_llm_safe"))

    async def handle_turn(self, request: DialogueTurnRequest) -> DialogueTurnResponse:
        unit = self.curriculum.get_unit(request.unit_id)
        if unit is None:
            raise ValueError(f"Unknown unit_id: {request.unit_id}")

        idx = max(0, min(request.turn_index - 1, len(unit.dialogue_turns) - 1))
        script = unit.dialogue_turns[idx]

        utterance_clean = request.child_utterance.strip().lower()
        matched_keyword = any(kw.lower() in utterance_clean for kw in script.expected_keywords)

        default_reply_en = script.praise_en if matched_keyword else script.gentle_recast_en
        reply_zh = script.praise_zh if matched_keyword else script.gentle_recast_zh
        provider_name = "curriculum_local"
        model_used: str | None = None
        reply_en = default_reply_en
        budget_fallback = False

        if self.external_provider is not None:
            provider_configured = bool(getattr(self.external_provider, "is_configured", True))
            uses_gcp_budget = bool(getattr(self.external_provider, "uses_gcp_budget", False))
            if provider_configured:
                if uses_gcp_budget and not self.budget_guard.try_consume_call():
                    budget_fallback = True
                else:
                    try:
                        candidate_model: str | None = None
                        if hasattr(self.external_provider, "generate_reply_with_model"):
                            llm_reply, candidate_model = await self.external_provider.generate_reply_with_model(  # type: ignore[attr-defined]
                                unit, script, request.child_utterance
                            )
                        else:
                            llm_reply = await self.external_provider.generate_reply(
                                unit, script, request.child_utterance
                            )
                        if llm_reply:
                            normalized_llm = " ".join(llm_reply.strip().split())
                            safe_reply = enforce_child_safe_reply(
                                llm_reply, fallback_en=default_reply_en
                            )
                            if safe_reply == normalized_llm:
                                provider_name = str(
                                    getattr(
                                        self.external_provider,
                                        "provider_name",
                                        "external_llm_safe",
                                    )
                                )
                                model_used = candidate_model
                            reply_en = safe_reply
                    except Exception:
                        reply_en = default_reply_en

        reply_en = enforce_child_safe_reply(reply_en, fallback_en=default_reply_en)
        next_turn = request.turn_index + 1 if request.turn_index < len(unit.dialogue_turns) else None
        is_complete = next_turn is None
        stars = 3 if matched_keyword else 2

        timeline = build_viseme_timeline(reply_en, focus_viseme=script.target_viseme_id)

        return DialogueTurnResponse(
            unit_id=unit.unit_id,
            turn_index=script.turn_index,
            next_turn_index=next_turn,
            is_unit_complete=is_complete,
            teacher_reply_en=reply_en,
            teacher_reply_zh=reply_zh,
            praise_en=script.praise_en,
            praise_zh=script.praise_zh,
            stars=stars,
            focus_viseme_id=script.target_viseme_id,
            viseme_timeline=timeline,
            provider=provider_name,
            model_used=model_used,
            budget_fallback=budget_fallback,
        )


def build_dialogue_service(
    curriculum: CurriculumStore,
    budget_guard: GCPBudgetGuard | None = None,
    cooldown_registry: GeminiModelCooldownRegistry | None = None,
) -> ChildSafeDialogueService:
    """Resolve active child-safe dialogue provider by priority:

    1. Explicit `SPROUT_DIALOGUE_PROVIDER` (`vertex` / `gemini` / `gemini_api` / `openai` / `local`)
    2. GCP Vertex AI (`GOOGLE_CLOUD_PROJECT`)
    3. Google AI Studio / Gemini API (`GEMINI_API_KEY`)
    4. OpenAI-compatible external LLM (`SPROUT_LLM_API_KEY`)
    5. Zero-key offline curriculum dialogue engine
    """
    explicit = os.getenv("SPROUT_DIALOGUE_PROVIDER", "").strip().lower()
    if explicit:
        if explicit in ("local", "curriculum", "curriculum_local"):
            return ChildSafeDialogueService(
                curriculum=curriculum, external_provider=None, budget_guard=budget_guard
            )
        if explicit in ("vertex", "gcp", "gemini_vertex", "vertex_ai"):
            vertex_dlg = GeminiDialogueProvider(
                auth_mode="vertex", cooldown_registry=cooldown_registry
            )
            return ChildSafeDialogueService(
                curriculum=curriculum,
                external_provider=vertex_dlg if vertex_dlg.is_configured else None,
                budget_guard=budget_guard,
            )
        if explicit in ("gemini_api", "ai_studio", "aistudio"):
            api_dlg = GeminiDialogueProvider(
                auth_mode="api_key", cooldown_registry=cooldown_registry
            )
            return ChildSafeDialogueService(
                curriculum=curriculum,
                external_provider=api_dlg if api_dlg.is_configured else None,
                budget_guard=budget_guard,
            )
        if explicit == "gemini":
            gemini_dlg = GeminiDialogueProvider(
                auth_mode="auto", cooldown_registry=cooldown_registry
            )
            return ChildSafeDialogueService(
                curriculum=curriculum,
                external_provider=gemini_dlg if gemini_dlg.is_configured else None,
                budget_guard=budget_guard,
            )
        if explicit in ("openai", "openai_compatible", "external_llm"):
            openai_dlg = OpenAICompatibleDialogueProvider()
            return ChildSafeDialogueService(
                curriculum=curriculum,
                external_provider=openai_dlg if openai_dlg.is_configured else None,
                budget_guard=budget_guard,
            )

    gemini_vertex = GeminiDialogueProvider(
        auth_mode="vertex", cooldown_registry=cooldown_registry
    )
    if gemini_vertex.is_configured:
        return ChildSafeDialogueService(
            curriculum=curriculum, external_provider=gemini_vertex, budget_guard=budget_guard
        )

    gemini_api = GeminiDialogueProvider(
        auth_mode="api_key", cooldown_registry=cooldown_registry
    )
    if gemini_api.is_configured:
        return ChildSafeDialogueService(
            curriculum=curriculum, external_provider=gemini_api, budget_guard=budget_guard
        )

    llm = OpenAICompatibleDialogueProvider()
    return ChildSafeDialogueService(
        curriculum=curriculum,
        external_provider=llm if llm.is_configured else None,
        budget_guard=budget_guard,
    )
