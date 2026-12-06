# Dataforest.ai RAG Assistant (PoC)

Step-by-step implementation of the Dataforest.ai website RAG assistant.

## Quick Start (Stage 1)

1. Activate the virtual environment (PowerShell):
   ```powershell
   .\.venv\Scripts\Activate.ps1
   ```
2. Copy `.env.example` to `.env` if you need custom local settings:
   ```powershell
   Copy-Item .env.example .env
   ```
3. Run tests:
   ```powershell
   pytest
   ```
4. Start the development server:
   ```powershell
   uvicorn app.main:app --reload
   ```
5. Open `http://127.0.0.1:8000/health` in your browser.
