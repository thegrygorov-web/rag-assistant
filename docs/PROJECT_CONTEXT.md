# Dataforest.ai RAG Assistant (PoC) — Project Context & Handoff

**Last updated:** 2026-12-06  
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
- **Frontend:** Floating web chat widget in HTML / CSS / JavaScript
- **Auxiliary / Future Components:** PostgreSQL (sessions/history), Langfuse (tracing), Docker (containerization), Cloudflare Tunnel (temporary demo access only, not production), LangGraph (optional; start with explicit Python state machine)

**Historical / Deprecated Stack (DO NOT USE):**
- ChromaDB, FAISS, Ollama, Llama 3 8B, Mistral 7B, SQLite/CSV as final production analytics stack.

---

## 4. Conversation Flow & Business Rules (v2.1 — Scenarios S01–S39)

- **Language:** English-only knowledge base and assistant dialogue.
- **Session Lifecycle (v2.1):**
  - **Inactivity timeout:** **5 minutes** while in `WAITING_FOR_INPUT` -> transitions to `ABANDONED` (do **not** send inactivity reminder messages).
  - **Recovery window:** **15 minutes** after entering `ABANDONED` (replaces older 30-min rule from v2.0). Returning within 15 min restores context (`SESSION_RESUMED`); returning after 15 min starts a new session.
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

## 6. Current State & Files Created (Stage 1 Complete)

**Files in `D:\rag-assistant`:**
- `.gitignore` — ignores `.venv/`, `.env`, `qdrant_data/`, `.hf_cache/`, `data/`, `logs/`, `*.db`, etc.
- `.env.example` & `.env` — configuration template and local config (includes `HF_HOME=./.hf_cache`).
- `requirements.txt` — Stage 1 dependencies (`fastapi==0.115.6`, `uvicorn[standard]==0.34.0`, `pydantic==2.10.4`, `pydantic-settings==2.7.1`, `python-dotenv==1.0.1`, `httpx==0.28.1`, `pytest==8.3.4`).
- `app/config.py` — `Settings` (`pydantic-settings`) and `get_settings()`.
- `app/api/routes.py` — `APIRouter` with `GET /health`.
- `app/main.py` — `create_app()` and `app`.
- `tests/test_health.py` — `test_health_returns_ok()` passing (`pytest -v` -> `1 passed`).
- `knowledge/README.md` — Markdown + YAML frontmatter guide for Stage 2 source documents.
- `knowledge/raw/.gitkeep`, `knowledge/prepared/.gitkeep`.
- `README.md` — Quick start commands.

**Verified Checks:**
- `D:\rag-assistant\.venv\Scripts\python.exe -m pytest -v` -> `1 passed`.
- `uvicorn app.main:app --host 127.0.0.1 --port 8000` -> `GET /health` returned `200 OK` with `{"status":"ok","app":"Dataforest RAG Assistant","env":"local"}`.
- `git init -b main` initialized in `D:\rag-assistant` (no commits yet; `user.name` and `user.email` still need to be configured).

---

## 7. Roadmap & Immediate Next Steps

**Immediate Next Step (Finish Git Setup):**
1. Ask the user for Git `user.name` and `user.email`, set `git config`, make the first commit, and help push to `https://github.com/thegrygorov-web`.

**Upcoming Stages (follow sequentially):**
- **Stage 2 — Knowledge Base & Ingestion:** Collect/create English `.md` files in `knowledge/raw/`, build `app/rag/ingest.py` (clean text, preserve headers/lists, chunk with metadata), output inspectable chunks to `knowledge/prepared/`.
- **Stage 3 — Embeddings & Qdrant:** Set up `BAAI/bge-small-en-v1.5` (cached in `./.hf_cache`) and local Qdrant (`./qdrant_data`), define payload schema and idempotent re-indexing, verify top-K vector search.
- **Stage 4 — Retrieval Evaluation:** Test queries, calibrate `top_k` and `similarity_threshold`, verify `NO_CONTEXT` vs `LOW_RELEVANCE`.
- **Stage 5 — RAG API & Gemini Guardrails:** Define Data Model & API Contracts, integrate Gemini API (once user provides `GEMINI_API_KEY`), grounded prompts, fallback catalog (services/cases/articles).
- **Stage 6 — Sessions & State Machine:** Implement v2.1 14-state machine, 5-min inactivity timeout, 15-min recovery window, verbatim message storage.
- **Stage 7 — Web Widget:** HTML/CSS/JS floating chat widget on a standalone test HTML page.
- **Stage 8 — Lead Magnet & Email Delivery:** Consent flow, email validation, separate contact storage, email sender + mock mode.
- **Stage 9 — Analytics & Tracing:** Full event logging + trace inspection (local / Langfuse).
- **Stage 10 — E2E Evaluation:** 25-question test set (5 categories × 5) + session/error/delivery scenarios.
- **Stage 11 — Demo / Deployment prep:** Packaging and safe demo setup.
