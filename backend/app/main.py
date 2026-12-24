from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from app.curriculum import CurriculumStore
from app.models import (
    CurriculumCatalog,
    DialogueTurnRequest,
    DialogueTurnResponse,
    PhonemeVisemeCatalog,
    PronunciationAssessRequest,
    PronunciationAssessResponse,
)
from app.services.dialogue import ChildSafeDialogueService, build_dialogue_service
from app.services.pronunciation import PronunciationAssessor, build_pronunciation_assessor

STATIC_PREVIEW_HTML = Path(__file__).resolve().parent / "static" / "ipad-preview" / "index.html"


def create_app(
    curriculum: CurriculumStore | None = None,
    assessor: PronunciationAssessor | None = None,
    dialogue_service: ChildSafeDialogueService | None = None,
) -> FastAPI:
    store = curriculum or CurriculumStore()
    pron_assessor = assessor or build_pronunciation_assessor(store)
    dlg_service = dialogue_service or build_dialogue_service(store)

    app = FastAPI(
        title="Sprout English AI Gateway",
        version="0.1.0",
        description="iPad 6yo English enlightenment pronunciation & child-safe dialogue API.",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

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
        }

    @app.get("/api/v1/phonemes", response_model=PhonemeVisemeCatalog)
    async def list_phonemes() -> PhonemeVisemeCatalog:
        return store.viseme_catalog

    @app.get("/api/v1/lessons", response_model=CurriculumCatalog)
    async def list_lessons() -> CurriculumCatalog:
        return store.curriculum_catalog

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
