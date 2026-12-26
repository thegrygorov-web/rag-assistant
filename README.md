# Dataforest.ai RAG Assistant (PoC)

Step-by-step implementation of the Dataforest.ai website RAG assistant.

## Current Progress

- **Stage 1 — FastAPI Skeleton:** App config (`app/config.py`), `GET /health` endpoint, basic tests.
- **Stage 2 — Knowledge Base & Ingestion:** Markdown documents in `knowledge/raw/` cleaned and chunked with metadata into `knowledge/prepared/` (`app/rag/ingest.py`).
- **Stage 3 — Embeddings & Qdrant:** Local `BAAI/bge-small-en-v1.5` embeddings (cached in `./.hf_cache`) and local Qdrant storage (`./qdrant_data`) with idempotent indexing (`app/rag/embeddings.py`, `app/rag/vectorstore.py`).
- **Stage 4 — Retrieval Evaluation & Threshold Calibration:** Explicit retrieval status separation (`SUFFICIENT`, `LOW_RELEVANCE`, `NO_CONTEXT`, `TECHNICAL_ERROR`) in `app/rag/retriever.py`, 30-query evaluation set (`eval/retrieval_eval_set.json`), and threshold calibration (`app/rag/evaluate.py`, calibrated `RETRIEVAL_TOP_K=5`, `SIMILARITY_THRESHOLD=0.74`).
- **Stage 5 — RAG API & Gemini Guardrails:** Grounded generation with Google Gemini (`app/rag/prompts.py`, `app/rag/generator.py`), verified fallback catalog and Lead Magnet offer (`app/rag/catalog.py`, `resources/lead_magnets/pain_to_solution_guide.md`), and `POST /chat` endpoint (`app/api/schemas.py`, `app/api/routes.py`).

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
   Open `http://127.0.0.1:8000/health` in your browser.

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
