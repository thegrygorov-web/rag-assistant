# Dataforest.ai RAG Assistant (PoC) — Project Context & Handoff

**Last updated:** 2026-12-30  
**Project root:** `D:\rag-assistant`  
**GitHub account:** `https://github.com/thegrygorov-web`

---

## 1. Product Goal & PoC Objectives

Build a **RAG Assistant** web chat widget for **Dataforest.ai** that answers prospective clients' questions strictly from approved internal company knowledge (services, case studies, transcripts, documentation, articles) and guides users toward relevant next steps without an intrusive contact form.

**PoC Goals:**
- Verify grounded answer quality using company knowledge base (English-only).
- Recommend relevant Dataforest.ai services, case studies, or articles when helpful.
- Surface knowledge base gaps and retrieval relevance issues.
- Validate the full conversation lifecycle (sessions, qualification, fallback, lead magnet consent, email delivery).
- Collect data to evaluate quality and technical stability before larger investment.

---

## 2. User Preferences & Working Style

- **Step-by-step execution:** Implement one stage at a time. Each stage must end with a concrete, runnable or testable check before moving on.
- **Educational explanations (required in every stage summary & in code):** The user is a beginner/non-specialist code reader. Always explain in plain, accessible language (minimal jargon, clear analogies where helpful) *what* was done, *how* it works, and *why* each decision was made. In code files, write generous, plain-language comments and docstrings—including brief comments next to each imported library at the top of the file explaining what it is used for—so someone learning Python/RAG can follow what each block does and why it is written that way.
- **Keep PoC simple at the start:**
  - **No Docker Desktop** installed locally -> use **Qdrant local file mode** (`QDRANT_MODE=local`, `./qdrant_data`) via `qdrant-client`.
  - Use **SQLite** for early session/event persistence if needed, keeping repositories easy to migrate to PostgreSQL later.
  - Use structured local logging/tracing first, with clean hooks for Langfuse later.
- **Local environment constraints:**
  - OS: Windows, Python `3.11.9`, Git `2.56.1` (`C:\Program Files\Git\cmd\git.exe`).
  - User is new to Git -> provide clear guidance for commits and GitHub setup.
  - Low disk space on `C:` -> project lives at `D:\rag-assistant`, and `.env` sets `HF_HOME=./.hf_cache` so HuggingFace models also cache on `D:`.
  - **No Gemini API key yet** (needed at Stage 5).
  - **KB materials & fallback catalog** not yet supplied (user will prepare `.md` files; recommended format is in `knowledge/README.md`).
  - **Lead magnet** choice is on the user; **email provider** choice is on the assistant (e.g., Resend or SMTP + mock sender for safe testing).

---

## 3. Target Architecture (v2.0)

**Active Stack:**
- **Language / API:** Python 3.11 + FastAPI + Uvicorn + Pydantic (`pydantic-settings`)
- **RAG Orchestration:** LangChain (used across document loading/splitting, embeddings integration, retrieval, and RAG orchestration — *not* a separate runtime hop between embeddings and Qdrant)
- **Embeddings:** Local model (`BAAI/bge-small-en-v1.5` candidate; `all-MiniLM-L6-v2` mentioned earlier — compare on real docs)
- **Vector DB:** Qdrant (local storage mode for PoC)
- **LLM:** Google Gemini API (specific model to be chosen based on quality/latency/cost; `gemini-2.5-flash` is placeholder in `.env.example`)
- **Frontend:** Floating web chat widget in HTML / CSS / JavaScript (thin UI layer only: renders chat, stores `session_id`, talks to FastAPI; all state machine, 5/15-min timeout, and email-consent logic stays in Python/FastAPI)
- **Auxiliary / Future Components:** PostgreSQL (sessions/history), Langfuse (tracing), Docker (containerization), Cloudflare Tunnel (temporary demo access only, not production), LangGraph (optional; start with explicit Python state machine)

**Historical / Deprecated Stack (DO NOT USE):**
- ChromaDB, FAISS, Ollama, Llama 3 8B, Mistral 7B, SQLite/CSV as final production analytics stack.

---

## 4. Conversation Flow & Business Rules (v2.1 — Scenarios S01–S39)

- **Language:** English-only knowledge base and assistant dialogue.
- **Session Lifecycle (v2.1):**
  - **Inactivity timeout:** **10 minutes** (configurable via `.env`) while in `WAITING_FOR_INPUT` -> transitions to `ABANDONED` (do **not** send inactivity reminder messages).
  - **Recovery window:** **30 minutes** (configurable via `.env`) after entering `ABANDONED`. Returning within 30 min restores context (`SESSION_RESUMED`); returning after 30 min starts a new session.
  - **No mandatory login:** Track anonymous visitors via controlled `session_id` / visitor identifier.
- **14 States:**
  `INITIALIZED`, `WAITING_FOR_INPUT`, `PROCESSING`, `RETRIEVING_CONTEXT`, `RESPONDING`, `QUALIFYING`, `FALLBACK`, `RECOMMENDING`, `OFFERING_MAGNET`, `CAPTURING_EMAIL`, `DELIVERING_RESOURCE`, `ABANDONED`, `COMPLETED`, `ERROR`.
- **Strict Grounding & Guardrails:**
  - Never invent Dataforest.ai services, clients, case studies, metrics, or capabilities.
  - Partial context -> answer only the confirmed part and ask at most a short clarifying question (avoid long interrogation; up to 3 qualification turns max).
  - Store verbatim user messages separately from analytical interpretation (`intent`, `need`, `pain points`).
  - Topic change or new standalone question during clarification -> handle as a new intent inside the **same session** (`TOPIC_CHANGED`).
  - Multiple problems -> store all detected needs and prioritize or clarify priority.
- **Error & Fallback Separation:**
  - `NO_CONTEXT`: nothing suitable found in KB.
  - `LOW_RELEVANCE`: chunks returned, but below similarity threshold (0.65 in docs is only an uncalibrated example). Do NOT use unreliable context for factual claims.
  - `TECHNICAL_ERROR`: Gemini or Qdrant unavailable. Never mask technical failures as `NO_CONTEXT`.
  - Log `NO_CONTEXT`, `LOW_RELEVANCE`, and `TECHNICAL_ERROR` separately.
- **Fallback Recommendation Order:**
  1. Direct grounded answer from sufficient context.
  2. Relevant Dataforest.ai service matching detected need.
  3. Related case study (explain why it is relevant).
  4. Related article / useful material.
  5. Lead magnet (only if prior options do not offer a useful next step).
- **Lead Magnet & Email Rules:**
  - Ask for email **only after explicit consent**.
  - Validate email format before delivery (`CAPTURING_EMAIL` stays active on invalid email).
  - Store contacts separately from analytics data.
  - `LEAD_CAPTURED` (contact saved) != `RESOURCE_DELIVERY_SUCCEEDED` (email actually sent).
  - Closing the widget (`USER_CLOSED`) is NOT `USER_DECLINED`. If the server already accepted an email delivery request, closing the widget must not cancel delivery; log the outcome regardless of UI state.
  - No human handoff in PoC.
- **Analytics Events:**
  `WIDGET_OPENED`, `WIDGET_CLOSED`, `SESSION_RESUMED`, `SESSION_ENDED` (`TOPIC_COMPLETED`, `USER_DECLINED`, `USER_CLOSED`, `USER_INACTIVE`), `MESSAGE_SENT`, `BOT_RESPONSE`, `FOLLOWUP_ASKED`, `FOLLOWUP_ANSWERED`, `TOPIC_CHANGED`, `NO_CONTEXT`, `LOW_RELEVANCE`, `PAIN_DETECTED`, `NEED_DETECTED`, `SERVICE_RECOMMENDED`, `CASE_VIEWED`, `ARTICLE_VIEWED`, `LEAD_MAGNET_OFFERED`, `LEAD_MAGNET_REQUESTED`, `EMAIL_SUBMITTED`, `LEAD_CAPTURED`, `RESOURCE_DELIVERY_SUCCEEDED`, `RESOURCE_DELIVERY_FAILED`, `TECHNICAL_ERROR`.

---

## 5. Open Decisions Register

1. Final Gemini model selection.
2. Final local embedding model (`BAAI/bge-small-en-v1.5` vs alternatives).
3. Chunk size, overlap, and header-splitting rules.
4. Qdrant collection config, distance metric, payload schema, and document update/delete rules.
5. Calibrated similarity threshold (0.65 is just a starting reference).
6. Need for hybrid search or reranking in PoC.
7. Data Model & API Contracts (`sessions`, `messages`, `analytics_events`, `contacts`, endpoints, JSON schemas, idempotency).
8. Storage split between local DB / PostgreSQL and Langfuse.
9. Concrete lead magnet resource, email provider, link expiration, resend/dedup policy.
10. Data retention / deletion policy.

---

## 6. Current State & Files Created (Stages 1–9 Complete)

**Completed Stages:**
- **Stage 1 — FastAPI Skeleton:** `app/config.py`, `app/main.py`, `app/api/routes.py` (`GET /health`), `tests/test_health.py`.
- **Stage 2 — Knowledge Base & Ingestion:** `app/rag/ingest.py`, `knowledge/raw/*.md` -> `knowledge/prepared/chunks.jsonl`, `tests/test_ingest.py`.
- **Stage 3 — Embeddings & Qdrant:** `app/rag/embeddings.py` (`BAAI/bge-small-en-v1.5`, cached in `./.hf_cache`), `app/rag/vectorstore.py` (local Qdrant `./qdrant_data`), `tests/test_vectorstore.py`.
- **Stage 4 — Retrieval Evaluation & Threshold Calibration:** `app/rag/retriever.py` (`SUFFICIENT`, `LOW_RELEVANCE`, `NO_CONTEXT`, `TECHNICAL_ERROR`), `app/rag/evaluate.py`, `eval/retrieval_eval_set.json`, `eval/calibration_report.json` (`RETRIEVAL_TOP_K=5`, `SIMILARITY_THRESHOLD=0.74`), `tests/test_retriever.py`.
- **Stage 5 — RAG API & Gemini Guardrails:** `app/rag/prompts.py`, `app/rag/generator.py`, `app/rag/catalog.py`, `resources/lead_magnets/pain_to_solution_guide.md`, `app/api/schemas.py`, `POST /chat` in `app/api/routes.py`, `tests/test_generator.py`, `tests/test_chat_api.py`.
- **Stage 6 — Sessions & State Machine:** `app/sessions/state_machine.py` (14-state machine + transition validation), `app/sessions/repository.py` (SQLite persistence `./data/rag_assistant.db` with verbatim message storage separate from analytics), `app/sessions/service.py` (10-min inactivity timeout, 30-min recovery window, topic-change detection, max 3 qualification turns), `GET /sessions/{session_id}` & `POST /sessions/{session_id}/close`, `tests/test_sessions.py`.
- **Stage 7 — Web Widget:** `app/static/index.html`, `app/static/widget.css`, `app/static/widget.js` (thin floating chat UI storing only `visitor_id` & `session_id` in `localStorage`), static serving at `/` and `/static/*` + CORS in `app/main.py` & `app/config.py`, `tests/test_widget.py`.
- **Stage 8 — Lead Magnet & Email Delivery:** `app/leads/repository.py` (separate `contacts` table in SQLite), `app/leads/email_sender.py` (email validation + `mock` / `smtp` / `resend` providers), `app/leads/service.py` (explicit consent, `CAPTURING_EMAIL` validation loop, `LEAD_CAPTURED` vs `RESOURCE_DELIVERY_SUCCEEDED`/`FAILED`), `POST /leads/deliver` in `app/api/routes.py`, conversational consent/email flow in `app/sessions/service.py`, interactive consent & email UI in `app/static/widget.js` & `app/static/widget.css`, `tests/test_leads.py`.
- **Stage 8.5 — KB Refresh, UX & Relevance Optimization:** Archived 4 closed-industry docs (Finance/E-commerce) to `knowledge/archived_closed_industries/` and added 7 new docs (`40 documents -> 563 chunks` in Qdrant); added two-tier fallback (`OFF_TOPIC` Bot-Radar 📡 `< 0.55` vs `LOW_RELEVANCE` Calendly CTA `0.55–0.74`) in `app/config.py`, `app/rag/retriever.py`, `app/rag/generator.py`; added pure-relevance top-3 recommendations (`recommend_by_relevance` in `app/rag/catalog.py`); added soft-funnel turn-3 magnet trigger in `app/sessions/service.py`; upgraded `app/static/widget.js`, `app/static/widget.css`, and `app/static/dataforest-logo.png` (4 client-language starter buttons, interactive `Explore next:` chips, radar `Explore next:` topics, clean URL punctuation, scroll-to-question, mobile responsiveness, and inline Lead Magnet form with logo); added `tests/test_stage85_ux_relevance.py`.
- **Stage 9 — Analytics & Tracing:** Added `app/analytics/` (`events.py`, `repository.py`, `tracer.py`, `service.py`) with SQLite `analytics_events` & `traces` tables, PII sanitization (contacts stay isolated from analytics), structured JSON logging, and optional `LangfuseHook`; wired all lifecycle, RAG, and lead-funnel events into `SessionService`, `LeadService`, and `app/static/widget.js`; added `POST /analytics/events`, `GET /analytics/events`, `GET /analytics/traces`, and `GET /analytics/summary`; added `tests/test_analytics.py`.

**Verified Checks:**
- `D:\rag-assistant\.venv\Scripts\python.exe -m pytest -v` -> `63 passed`.

---

## 7. Roadmap & Immediate Next Steps

**Immediate Next Step:**
- **Stage 10 — E2E Evaluation:** 25-question test set (5 categories × 5) + session/error/delivery scenarios.

**Upcoming Stages (follow sequentially):**
- **Stage 11 — Demo / Deployment prep:** Packaging and safe demo setup.
