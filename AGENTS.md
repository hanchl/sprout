# AGENTS.md — Sprout Project Guidelines

## 1. Mission & Audience
**Sprout** is an iPad-first English enlightenment companion for **6-year-old children**, focused on:
1. Phoneme-level pronunciation & articulation coaching (Phonics + Viseme mouth demonstration).
2. On-device mouth-shape coaching (ARKit TrueDepth 52 BlendShapes, Vision 2D fallback).
3. Daily high-frequency vocabulary and 3-turn situational micro-dialogues.

Every engineering and design decision must respect the cognitive load, safety, and delight of a 6-year-old learner.

---

## 2. Hard Red Lines (Privacy, COPPA & Apple Kids Category)
1. **Camera strictly on-device**: Front-camera frames, ARKit face meshes, and Vision face landmarks MUST NEVER leave the iPad, be uploaded to any server, or be persisted to disk. Only coarse, anonymized numeric summaries (or local rule results) may be kept in transient memory during a session.
2. **Audio minimization**: Microphone audio is captured only while the child actively presses/holds the speaking button. Do not record passively. Any audio sent to an optional cloud pronunciation provider must be transmitted over TLS, not stored for training, and stripped of child PII.
3. **No third-party ad/tracking SDKs**: Never add analytics SDKs, ad networks, or external un-gated links in the child-facing iPad UI.
4. **Parental Gate**: Settings, API endpoint configuration, privacy notices, and any external links must sit behind `ParentalGateView` (simple multiplication gate suitable for adults, opaque to a 6-year-old).
5. **Eye-care guard**: Sessions are designed for 5–8 minutes; a gentle eye-rest break modal must trigger after 10 minutes of active screen time.

---

## 3. Pedagogical & UX Principles (6-Year-Old Friendly)
1. **Positive-only encouragement**: NEVER show red X icons, "Wrong!", "Fail", or harsh error buzzers. Always award **1 to 3 stars** (`1` = great try + gentle mouth tip, `2` = super close, `3` = awesome sparkle) with playful bilingual (`zh` + `en`) cues.
2. **Zero-reading-dependency UI**: Landscape-first iPad layout, oversized tap targets (>= 64pt), clear icons/emojis, visual mouth animations, and spoken audio prompts so a non-reading 6-year-old can navigate independently.
3. **Gentle recast in dialogue**: When a child mispronounces or answers briefly in dialogue, the virtual teacher warmly acknowledges, naturally models the full short sentence (<= 8 words), and invites the next turn.

---

## 4. Architecture & Code Standards
- **Shared Source of Truth (`curriculum/`)**: Both the iPad SwiftUI app and the Python FastAPI backend read `curriculum/phoneme_visemes.json` and `curriculum/units.json`. Keep JSON keys in `snake_case` and preserve schema compatibility across Swift `Codable` models and Pydantic models.
- **iPad Client (`ipad/`)**:
  - Target **iPadOS 17.0+**, Swift 5.9+, SwiftUI, `@Observable` / `ObservableObject` MVVM.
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
