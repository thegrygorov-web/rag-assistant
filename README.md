# Dataforest.ai RAG Assistant (PoC)

Step-by-step implementation of the Dataforest.ai website RAG assistant.

## Current Progress

- **Stage 1 — FastAPI Skeleton:** App config (`app/config.py`), `GET /health` endpoint, basic tests.
- **Stage 2 — Knowledge Base & Ingestion:** Markdown documents in `knowledge/raw/` cleaned and chunked with metadata into `knowledge/prepared/` (`app/rag/ingest.py`).
- **Stage 3 — Embeddings & Qdrant:** Local `BAAI/bge-small-en-v1.5` embeddings (cached in `./.hf_cache`) and local Qdrant storage (`./qdrant_data`) with idempotent indexing (`app/rag/embeddings.py`, `app/rag/vectorstore.py`).
- **Stage 4 — Retrieval Evaluation & Threshold Calibration:** Explicit retrieval status separation (`SUFFICIENT`, `LOW_RELEVANCE`, `NO_CONTEXT`, `TECHNICAL_ERROR`) in `app/rag/retriever.py`, 30-query evaluation set (`eval/retrieval_eval_set.json`), and threshold calibration (`app/rag/evaluate.py`, calibrated `RETRIEVAL_TOP_K=5`, `SIMILARITY_THRESHOLD=0.74`).
- **Stage 5 — RAG API & Gemini Guardrails:** Grounded generation with Google Gemini (`app/rag/prompts.py`, `app/rag/generator.py`), verified fallback catalog and Lead Magnet offer (`app/rag/catalog.py`, `resources/lead_magnets/pain_to_solution_guide.md`), and `POST /chat` endpoint (`app/api/schemas.py`, `app/api/routes.py`).
- **Stage 6 — Sessions & State Machine:** Explicit 14-state machine (`app/sessions/state_machine.py`), SQLite persistence behind repositories (`app/sessions/repository.py`), 10-minute inactivity timeout & 30-minute recovery window (`app/sessions/service.py`), plus `session_id`/`state` in `POST /chat` and `GET /sessions/{session_id}` / `POST /sessions/{session_id}/close`.
- **Stage 7 — Web Widget:** Thin HTML/CSS/JS floating chat widget (`app/static/index.html`, `app/static/widget.css`, `app/static/widget.js`) served by FastAPI at `/` and `/static/*` with CORS enabled (`app/main.py`). Stores only `visitor_id` and `session_id` in `localStorage` and delegates all RAG & session logic to the backend.
- **Stage 8 — Lead Magnet & Email Delivery:** Explicit consent flow, email validation (`CAPTURING_EMAIL` loop on invalid email), separate SQLite `contacts` table (`app/leads/repository.py`), pluggable email senders (`mock`, `smtp`, `resend` in `app/leads/email_sender.py`), delivery orchestrator (`app/leads/service.py`), `POST /leads/deliver`, conversational consent/email capture in `app/sessions/service.py`, and interactive consent/email UI in the widget.
- **Stage 8.5 — KB Refresh, UX & Relevance Optimization:** Updated knowledge base to 40 active documents / 563 chunks (archived closed-industry docs and added pricing, NDA/security, tech stack, company overview, AI agents, logistics, and recruiting/legal/audit docs); added two-tier fallback (`OFF_TOPIC` Bot-Radar `< 0.55` vs `LOW_RELEVANCE` Calendly CTA `0.55–0.74`); switched recommendations to pure vector relevance (top 3 `Explore next:` interactive chips); added soft-funnel Lead Magnet offer on turn 3; polished widget UX (client-language starter buttons, DATAFOREST logo on magnet card, clean URL parsing, scroll-to-question, mobile responsiveness).
- **Stage 9 — Analytics & Tracing:** Full PII-free event logging (`app/analytics/events.py`, `app/analytics/repository.py`, `app/analytics/service.py`) and structured per-turn execution tracing (`app/analytics/tracer.py` with optional `LangfuseHook`), wired into `SessionService`, `LeadService`, widget UI (`WIDGET_OPENED`, `WIDGET_CLOSED`, `CASE_VIEWED`, `ARTICLE_VIEWED`), and inspection endpoints (`POST /analytics/events`, `GET /analytics/events`, `GET /analytics/traces`, `GET /analytics/summary`).

## Quick Start

1. Activate the virtual environment (PowerShell):
   ```powershell
   .\.venv\Scripts\Activate.ps1
   ```
2. Copy `.env.example` to `.env` if you need custom local settings:
   ```powershell
   Copy-Item .env.example .env
   ```
3. Run all tests:
   ```powershell
   pytest -v
   ```
4. Start the development server:
   ```powershell
   uvicorn app.main:app --reload
   ```
   Open `http://127.0.0.1:8000/` (widget demo) or `http://127.0.0.1:8000/health` in your browser.

## RAG Pipeline Commands

- **Prepare & chunk knowledge base (Stage 2):**
  ```powershell
  python -m app.rag.ingest
  ```
- **Index chunks into local Qdrant (Stage 3):**
  ```powershell
  python -m app.rag.vectorstore index
  ```
- **Test vector search (Stage 3):**
  ```powershell
  python -m app.rag.vectorstore search "What engagement models do you offer?"
  ```
- **Run retrieval evaluation & threshold calibration (Stage 4):**
  ```powershell
  python -m app.rag.evaluate --output eval/calibration_report.json
  ```
- **Test the grounded chat endpoint (Stage 5, requires `GEMINI_API_KEY` in `.env`):**
  ```powershell
  uvicorn app.main:app --reload
  # In another PowerShell window:
  Invoke-RestMethod -Uri http://127.0.0.1:8000/chat -Method Post -ContentType "application/json" -Body '{"message": "What engagement models does DATAFOREST offer?"}'
  ```
