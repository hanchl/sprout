# AGENTS.md — Sprout Project Guidelines

## 1. Mission & Audience
**Sprout** is an iPad-first English enlightenment companion for **6-year-old children**, focused on:
1. Phoneme-level pronunciation & articulation coaching (Phonics + Viseme mouth demonstration).
2. On-device mouth-shape coaching (ARKit TrueDepth 52 BlendShapes, Vision 2D fallback).
3. Daily high-frequency vocabulary and 3-turn situational micro-dialogues.

Every engineering and design decision must respect the cognitive load, safety, and delight of a 6-year-old learner.

---

## 2. Hard Red Lines (Privacy, COPPA, Apple Kids Category & OAuth Compliance)
1. **Camera strictly on-device**: Front-camera frames, ARKit face meshes, and Vision face landmarks MUST NEVER leave the iPad, be uploaded to any server, or be persisted to disk. Only coarse, anonymized numeric summaries (or local rule results) may be kept in transient memory during a session.
2. **Audio minimization**: Microphone audio is captured only while the child actively presses/holds the speaking button. Do not record passively. Any audio sent to an optional cloud pronunciation provider must be transmitted over TLS, not stored for training, and stripped of child PII.
3. **Strict OAuth & Credential Boundary (NEVER reuse `agy` OAuth)**: NEVER borrow, read, or reuse `agy` (Antigravity) OAuth credentials to power the Sprout backend API. Cloud AI calls must exclusively use official GCP Vertex AI credentials (ADC / `GOOGLE_APPLICATION_CREDENTIALS` / `VERTEX_ACCESS_TOKEN`) or an independent Google AI Studio `GEMINI_API_KEY` (or optional Azure/OpenAI keys) injected strictly via environment variables—never hardcoded, logged, or committed.
4. **No third-party ad/tracking SDKs**: Never add analytics SDKs, ad networks, or external un-gated links in the child-facing iPad UI.
5. **Parental Gate**: Settings, API endpoint & relay gateway Bearer token configuration, privacy notices, and any external links must sit behind `ParentalGateView` (simple multiplication gate suitable for adults, opaque to a 6-year-old).
6. **Eye-care guard**: Sessions are designed for 5–8 minutes; a gentle eye-rest break modal must trigger after 10 minutes of active screen time.
7. **Offline-First Assets (Save GCP Quota)**: Never spend live GCP/Gemini quota at runtime to generate static illustrations, virtual teacher art, reward stickers, standard word audio demos, Viseme timelines, or canned curriculum scripts. Generate all offline-able assets during development (e.g., via `agy` / Nano Banana) and package them under `assets/` (`assets/teacher/`, `assets/cards/`, `assets/audio/`) for iPad Bundle inclusion or zero-GCP static serving via `/assets`. Reserve GCP strictly for real-time dynamic inference (child pronunciation assessment & open-ended dialogue), protected by `GCPBudgetGuard`.
8. **Mandatory `oci-main-sg` Relay Architecture (No iPad VPN)**: The iPad operates without a VPN/proxy and MUST NEVER connect directly to Google/GCP or store any GCP credentials. All cloud traffic MUST flow `iPad → HTTPS (oci-main-sg FastAPI gateway) → GCP Vertex AI / Gemini`, protected on public endpoints by `SPROUT_GATEWAY_TOKEN` Bearer auth.

---

## 3. Pedagogical & UX Principles (6-Year-Old Friendly)
1. **Positive-only encouragement**: NEVER show red X icons, "Wrong!", "Fail", or harsh error buzzers. Always award **1 to 3 stars** (`1` = great try + gentle mouth tip, `2` = super close, `3` = awesome sparkle) with playful bilingual (`zh` + `en`) cues.
2. **Zero-reading-dependency UI**: Landscape-first iPad layout, oversized tap targets (>= 64pt), clear icons/emojis, visual mouth animations, and spoken audio prompts so a non-reading 6-year-old can navigate independently.
3. **Gentle recast in dialogue**: When a child mispronounces or answers briefly in dialogue, the virtual teacher warmly acknowledges, naturally models the full short sentence (<= 8 words), and invites the next turn.

---

## 4. Architecture & Code Standards
- **Shared Source of Truth (`curriculum/` & `assets/`)**:
  - Both the iPad SwiftUI app and the Python FastAPI backend read `curriculum/phoneme_visemes.json` and `curriculum/units.json`. Keep JSON keys in `snake_case` and preserve schema compatibility across Swift `Codable` models and Pydantic models.
  - Pre-generated static assets live under `assets/` (`assets/teacher/`, `assets/cards/`, `assets/audio/`) and are served statically by FastAPI at `/assets` (zero GCP cost) and/or bundled into the iPad app.
- **Primary Cloud AI Route & Mandatory SG Relay**:
  - Network topology: **`iPad (no VPN, zero GCP keys) → HTTPS (oci-main-sg FastAPI gateway) → GCP Vertex AI / Gemini 2.5 Flash`**.
  - Default primary cloud stack is **GCP Vertex AI / Gemini 2.5 Flash native audio multimodality** (`GeminiAudioPronunciationAssessor` + `GeminiDialogueProvider`) paired with iPad on-device ARKit/Vision mouth-shape metrics.
  - Send raw child audio + target word/phonemes + on-device mouth BlendShape numeric metrics directly to Gemini 2.5 Flash (avoiding generic STT text auto-correction that masks child mispronunciations).
  - Provider resolution priority: explicit `SPROUT_PRONUNCIATION_PROVIDER` > GCP Vertex AI (`GOOGLE_CLOUD_PROJECT`) > Gemini API (`GEMINI_API_KEY`) > optional `AzureSpeechAssessor` (`AZURE_SPEECH_KEY`) > offline `HeuristicLocalAssessor`.
  - Keep `AzureSpeechAssessor` and `OpenAICompatibleDialogueProvider` only as optional fallback adapters.
- **GCP Budget Guard & Relay Gateway Auth (`backend/`)**:
  - `backend/app/services/budget_guard.py` (`GCPBudgetGuard`) enforces `SPROUT_GCP_DAILY_CALL_LIMIT` (default `60`/day in `Asia/Shanghai`) and `SPROUT_MAX_AUDIO_BYTES` (default `512000` bytes). Exceeding either cap skips cloud calls, gracefully falls back to `HeuristicLocalAssessor` / local curriculum dialogue with `budget_fallback: true`, and exposes secret-free daily quota telemetry in `/health`.
  - `SPROUT_GATEWAY_TOKEN` (optional env var; required on `oci-main-sg` production) enforces `Authorization: Bearer <token>` on all `/api/v1/*` routes while keeping `/health` anonymous read-only and `/assets` statically served.
- **iPad Client (`ipad/`)**:
  - Target **iPadOS 17.0+**, Swift 5.9+, SwiftUI, `@Observable` / `ObservableObject` MVVM.
  - `BackendPronunciationClient` targets the `oci-main-sg` HTTPS relay gateway by default and supports optional `gatewayToken: String?` (`Authorization: Bearer ...`), automatically falling back to `LocalPreviewAssessor` when unreachable.
  - Keep geometry/rule evaluation (`MouthRuleEvaluator`) in pure Swift with zero UIKit/ARKit dependencies so it can be unit-tested on macOS/iOS simulators.
  - Guard ARKit code with `#if canImport(ARKit)` and provide graceful `VisionMouthAnalyzer` fallback for non-TrueDepth iPads.
  - Never fabricate Xcode build results when working on Linux hosts without Xcode; state clearly what was verified.
- **Backend Gateway (`backend/`)**:
  - Python 3.11+ managed with **`uv`** (`backend/pyproject.toml`).
  - FastAPI + Pydantic v2 + `httpx`.
  - All external speech/LLM providers must sit behind clean protocols/abstract interfaces and read secrets exclusively from environment variables (never hardcode API keys).
  - Always maintain a deterministic, zero-key local fallback (`HeuristicLocalAssessor` and curriculum dialogue engine) so the entire learning loop works offline and in automated tests.

---

## 5. Verification Checklist Before Committing
- Run `uv sync && uv run pytest -v` inside `backend/` — 100% of tests must pass.
- Validate `curriculum/*.json` referential integrity (every word/dialogue `viseme_id` must exist in `curriculum/phoneme_visemes.json`).
- Verify Swift files under `ipad/` have matching types, protocols, and `project.yml` paths.
- Never commit `.env`, `.venv/`, `*.xcodeproj/`, or secret keys.
