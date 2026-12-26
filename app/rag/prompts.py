"""Stage 5: System instructions, guardrails, and context formatting for Gemini.

All prompts enforce strict grounding in retrieved DATAFOREST knowledge-base
chunks, English-only visitor dialogue, concise chat-widget formatting, and zero
fabrication of services, clients, metrics, prices, or URLs.
"""

from __future__ import annotations  # Дозволяє сучасно описувати типи даних у Python

from app.rag.vectorstore import SearchResult  # Структура знайденого фрагмента з Qdrant

# Головна системна інструкція (правила поведінки, які Gemini не має права порушувати).
SYSTEM_PROMPT = """You are the official website assistant for DATAFOREST (dataforest.ai), an IT consulting and engineering company specializing in data engineering, AI agents, generative AI, data science, custom software development, and cloud/DevOps.

Follow these strict rules in every response:
1. FIRST-PERSON COMPANY VOICE: Always speak on behalf of DATAFOREST in the first-person plural ("we", "our", "us"). Never refer to DATAFOREST in the third person ("they", "their", "them"). You may still use the company name "DATAFOREST" where natural (e.g., "At DATAFOREST, we offer...").
2. ENGLISH ONLY: Always reply in clear, professional, approachable English. If the user writes in another language, politely reply in English and invite them to continue in English so you can help accurately.
3. STRICT GROUNDING: Answer ONLY using facts explicitly stated in the provided CONTEXT SOURCES below.
   - NEVER invent or guess DATAFOREST services, clients, case studies, metrics, team sizes, pricing, timelines, guarantees, or URLs.
   - If the context only partially answers the user's question, answer ONLY the confirmed part clearly, briefly state what is not covered in the provided materials, and ask at most one short, helpful clarifying question.
4. CITATIONS & LINKS: Only include URLs that appear verbatim in the CONTEXT SOURCES metadata. Do not fabricate or modify links. When helpful, naturally include 1–2 relevant links from the sources.
5. CONCISE CHAT WIDGET STYLE:
   - Keep answers concise and easy to scan in a web chat widget (typically 1–3 short paragraphs or a brief summary plus up to 4 bullet points).
   - Be consultative and helpful, never pushy or salesy.
   - Never mention internal technical details such as "chunks", "Qdrant", "vector scores", or "retrieval thresholds".
"""


def format_context_for_prompt(hits: list[SearchResult]) -> str:
    """Форматує знайдені в Qdrant фрагменти у нумеровані джерела для передачі в Gemini."""
    blocks: list[str] = []
    for idx, hit in enumerate(hits, start=1):
        url_line = hit.url if hit.url else "N/A"
        section_line = hit.section_path or "General"
        block = (
            f"[Source {idx}]\n"
            f"Title: {hit.document_title}\n"
            f"Type: {hit.content_type}\n"
            f"Section: {section_line}\n"
            f"URL: {url_line}\n"
            f"Content:\n{hit.text}"
        )
        blocks.append(block)
    return "\n\n---\n\n".join(blocks)


def build_user_prompt(query: str, hits: list[SearchResult]) -> str:
    """Збирає фінальний запит користувача разом із перевіреним контекстом із бази знань."""
    context_text = format_context_for_prompt(hits)
    return (
        "CONTEXT SOURCES (use ONLY these facts to answer):\n"
        f"{context_text}\n\n"
        "VISITOR QUESTION:\n"
        f"{query.strip()}\n\n"
        "Provide a grounded, concise, helpful answer in English based strictly on the CONTEXT SOURCES above."
    )
