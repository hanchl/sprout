from __future__ import annotations

import hmac
import json
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.curriculum import CurriculumStore
from app.models import (
    CurriculumCatalog,
    DialogueTurnRequest,
    DialogueTurnResponse,
    PhonemeVisemeCatalog,
    PronunciationAssessRequest,
    PronunciationAssessResponse,
)
from app.services.budget_guard import GCPBudgetGuard
from app.services.dialogue import ChildSafeDialogueService, build_dialogue_service
from app.services.gemini_client import (
    GeminiModelCooldownRegistry,
    GeminiRESTClient,
    get_model_chain_status,
)
from app.services.pronunciation import PronunciationAssessor, build_pronunciation_assessor

STATIC_PREVIEW_HTML = Path(__file__).resolve().parent / "static" / "ipad-preview" / "index.html"
DEFAULT_ASSETS_DIR = Path(__file__).resolve().parents[2] / "assets"


def _resolve_assets_dir(assets_dir: Path | None) -> Path:
    if assets_dir is not None:
        return assets_dir
    env_assets = os.getenv("SPROUT_ASSETS_DIR", "").strip()
    if env_assets:
        return Path(env_assets)
    return DEFAULT_ASSETS_DIR


def _is_valid_bearer_token(auth_header: str, expected_token: str) -> bool:
    scheme, _, credentials = auth_header.strip().partition(" ")
    if scheme.lower() != "bearer":
        return False
    provided = credentials.strip()
    if not provided:
        return False
    return hmac.compare_digest(provided, expected_token)


def create_app(
    curriculum: CurriculumStore | None = None,
    assessor: PronunciationAssessor | None = None,
    dialogue_service: ChildSafeDialogueService | None = None,
    budget_guard: GCPBudgetGuard | None = None,
    cooldown_registry: GeminiModelCooldownRegistry | None = None,
    gateway_token: str | None = None,
    assets_dir: Path | None = None,
) -> FastAPI:
    store = curriculum or CurriculumStore()
    guard = budget_guard or GCPBudgetGuard.from_env()
    registry = cooldown_registry or GeminiModelCooldownRegistry()
    pron_assessor = assessor or build_pronunciation_assessor(
        store, budget_guard=guard, cooldown_registry=registry
    )
    dlg_service = dialogue_service or build_dialogue_service(
        store, budget_guard=guard, cooldown_registry=registry
    )

    def _collect_gemini_models_status() -> dict[str, object]:
        clients: list[GeminiRESTClient] = []
        pron_client = getattr(pron_assessor, "client", None)
        if isinstance(pron_client, GeminiRESTClient):
            clients.append(pron_client)
        dlg_provider = getattr(dlg_service, "external_provider", None)
        dlg_client = getattr(dlg_provider, "client", None)
        if isinstance(dlg_client, GeminiRESTClient) and dlg_client not in clients:
            clients.append(dlg_client)

        if not clients:
            return get_model_chain_status(cooldown_registry=registry)

        primary = clients[0].get_model_chain_status()
        if len(clients) == 1:
            return primary

        merged_cooldowns: dict[str, float] = dict(primary["cooldowns"])
        last_used = primary["last_model_used"]
        for extra in clients[1:]:
            extra_status = extra.get_model_chain_status()
            for model_name, rem in extra_status["cooldowns"].items():
                merged_cooldowns[model_name] = max(merged_cooldowns.get(model_name, 0.0), rem)
            if last_used is None and extra_status["last_model_used"] is not None:
                last_used = extra_status["last_model_used"]

        chain = list(primary["chain"])
        available = [m for m in chain if m not in merged_cooldowns]
        if available:
            active_model: str | None = available[0]
        elif chain:
            active_model = min(chain, key=lambda m: merged_cooldowns.get(m, 0.0))
        else:
            active_model = None

        return {
            "chain": chain,
            "active_model": active_model,
            "cooldowns": merged_cooldowns,
            "last_model_used": last_used,
        }

    resolved_gateway_token = (
        os.getenv("SPROUT_GATEWAY_TOKEN", "") if gateway_token is None else gateway_token
    ).strip()

    app = FastAPI(
        title="Sprout English AI Gateway",
        version="0.1.0",
        description=(
            "iPad 6yo English enlightenment pronunciation & child-safe dialogue API "
            "(oci-main-sg HTTPS relay gateway with offline-first assets & GCP budget guard)."
        ),
    )

    # Register Bearer token protection BEFORE CORSMiddleware so CORSMiddleware remains
    # outermost and attaches CORS headers cleanly (and handles OPTIONS preflight).
    @app.middleware("http")
    async def gateway_bearer_auth_middleware(request: Request, call_next):
        if (
            resolved_gateway_token
            and request.method != "OPTIONS"
            and request.url.path.startswith("/api/v1/")
        ):
            auth_header = request.headers.get("authorization", "")
            if not _is_valid_bearer_token(auth_header, resolved_gateway_token):
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Unauthorized: valid gateway bearer token required"},
                    headers={"WWW-Authenticate": "Bearer"},
                )
        return await call_next(request)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    resolved_assets_dir = _resolve_assets_dir(assets_dir)
    assets_mounted = resolved_assets_dir.is_dir()
    if assets_mounted:
        app.mount("/assets", StaticFiles(directory=str(resolved_assets_dir)), name="assets")

    @app.get("/health")
    async def health() -> dict[str, object]:
        return {
            "status": "ok",
            "service": "sprout-backend",
            "units_loaded": len(store.curriculum_catalog.units),
            "visemes_loaded": len(store.viseme_catalog.visemes),
            "pronunciation_provider": getattr(pron_assessor, "provider_name", "unknown"),
            "dialogue_provider": dlg_service.active_provider_name,
            "privacy_policy": "camera_strictly_on_device",
            "gateway_auth_enabled": bool(resolved_gateway_token),
            "assets_mounted": assets_mounted,
            "gcp_budget": guard.snapshot(),
            "gemini_models": _collect_gemini_models_status(),
        }

    @app.get("/api/v1/phonemes", response_model=PhonemeVisemeCatalog)
    async def list_phonemes() -> PhonemeVisemeCatalog:
        return store.viseme_catalog

    @app.get("/api/v1/lessons", response_model=CurriculumCatalog)
    async def list_lessons() -> CurriculumCatalog:
        return store.curriculum_catalog

    @app.get("/api/v1/audio-manifest")
    async def get_audio_manifest() -> dict[str, object]:
        manifest_path = resolved_assets_dir / "audio" / "manifest.json"
        if not manifest_path.is_file():
            raise HTTPException(
                status_code=404,
                detail="Offline audio manifest not found. Run scripts/generate_lesson_audio.py first.",
            )
        try:
            return json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise HTTPException(
                status_code=500,
                detail="Offline audio manifest is malformed.",
            ) from exc

    @app.post("/api/v1/assess-pronunciation", response_model=PronunciationAssessResponse)
    async def assess_pronunciation(
        payload: PronunciationAssessRequest,
    ) -> PronunciationAssessResponse:
        return await pron_assessor.assess(payload)

    @app.post("/api/v1/dialogue/turn", response_model=DialogueTurnResponse)
    async def dialogue_turn(payload: DialogueTurnRequest) -> DialogueTurnResponse:
        try:
            return await dlg_service.handle_turn(payload)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/", include_in_schema=False)
    async def ipad_preview() -> FileResponse:
        if not STATIC_PREVIEW_HTML.exists():
            raise HTTPException(status_code=404, detail="iPad preview page not found")
        return FileResponse(STATIC_PREVIEW_HTML, media_type="text/html")

    return app


app = create_app()
