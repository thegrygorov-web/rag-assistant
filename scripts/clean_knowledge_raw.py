"""
Скрипт очищення та нормалізації сирих Markdown-документів бази знань (knowledge/raw).

Призначення:
    Підготувати зібрані з сайту .md-файли до Stage 2 (ingestion & chunking):
    - уніфікувати YAML-метадані (frontmatter) під вимоги knowledge/README.md;
    - видалити невидимі символи, артефакти конвертації Pandoc/HTML і веб-шум;
    - склеїти жорстко перенесені абзаци та розірвані KPI-картки в кейсах;
    - синхронізувати застарілі метрики компанії з актуальним Tone of Voice.

Примітка:
    Скрипт ідемпотентний — його безпечно запускати повторно на вже очищених файлах.
"""

import glob
import os
import re
from pathlib import Path

import yaml

# --- 1. КОНФІГУРАЦІЯ ТА СЛОВНИКИ МАПІНГУ ---
# Визначаємо шлях до папки з файлами відносно кореня проєкту, щоб скрипт працював незалежно від CWD.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = PROJECT_ROOT / "knowledge" / "raw"

# Дата актуального оновлення бази знань (підставляється, якщо у файлі ще немає updated_at).
UPDATED_AT = "2026-12-19"

# Мапінг старих значень поля document_type у стандартизовані content_type (з knowledge/README.md).
CONTENT_TYPE_MAP = {
    "blog_article": "article",
    "case_study": "case_study",
    "service_page": "service_page",
    "solution_page": "solution_page",
    "company_overview": "documentation",
}


# --- 2. ДОПОМІЖНІ ФУНКЦІЇ ПАРСИНГУ ТА МЕТАДАНИХ ---
def make_slug(text: str) -> str:
    """Перетворює довільний рядок на безпечний ASCII-ідентифікатор (snake_case)."""
    s = text.lower()
    s = re.sub(r"[^a-z0-9]+", "_", s)  # Усе, що не латиниця/цифри, замінюємо на '_'
    return s.strip("_")  # Прибираємо зайві '_' на початку та в кінці


def parse_doc(raw_text: str) -> tuple[dict, str]:
    """
    Відокремлює YAML-шапку (frontmatter) від основного тексту документа.

    re.DOTALL дозволяє крапці '.' в regex захоплювати символи переносу рядка '\n'.
    Група 1 -> YAML-блок між '---', Група 2 -> усе тіло документа після шапки.
    """
    m = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n?(.*)$", raw_text, re.DOTALL)
    if not m:
        raise ValueError("Відсутній YAML frontmatter")
    # yaml.safe_load безпечно перетворює YAML-текст на Python-словник (dict)
    fm = yaml.safe_load(m.group(1))
    body = m.group(2)
    return fm, body


def normalize_frontmatter(fm: dict, filename: str) -> dict:
    """
    Приводить YAML-метадані до єдиної схеми (для фільтрації та payload у Qdrant).
    Зберігає також усі корисні додаткові поля (tags, industry, tech_stack тощо).
    """
    title = fm.get("title") or fm.get("document_title") or os.path.splitext(filename)[0]
    doc_type = fm.get("document_type", "")
    content_type = fm.get("content_type") or CONTENT_TYPE_MAP.get(doc_type, doc_type or "documentation")
    category = fm.get("category") or fm.get("service_category") or "general"

    # Формуємо унікальний і стабільний source_id (потрібен на Stage 3 для ідемпотентного оновлення Qdrant)
    slug_base = make_slug(os.path.splitext(filename)[0])
    for prefix in ("blog_", "service_", "case_", "solution_"):
        if slug_base.startswith(prefix):
            slug_base = slug_base[len(prefix):]
    slug_base = re.sub(r"_(case|solution|service)$", "", slug_base)
    source_id = fm.get("source_id") or f"{content_type}_{slug_base}"

    # Складаємо словник у фіксованому, зручному для читання порядку ключів
    out: dict = {
        "source_id": source_id,
        "document_title": title,
        "title": title,
        "content_type": content_type,
    }
    if doc_type:
        out["document_type"] = doc_type
    out["service_category"] = category
    out["category"] = category
    out["language"] = fm.get("language", "en")
    out["brand"] = fm.get("brand", "DATAFOREST")
    if "source_type" in fm:
        out["source_type"] = fm["source_type"]
    if "url" in fm:
        out["url"] = fm["url"]
    out["updated_at"] = fm.get("updated_at", UPDATED_AT)

    # Переносимо решту семантичних полів у передбачуваному порядку
    for k in (
        "content_stage",
        "primary_topic",
        "secondary_topics",
        "industry",
        "solution_areas",
        "tech_stack",
        "technologies_mentioned",
        "tags",
        "description",
    ):
        if k in fm:
            out[k] = fm[k]

    # Підхоплюємо будь-які інші кастомні поля, якщо вони були у файлі
    for k, v in fm.items():
        if k not in out:
            out[k] = v
    return out


# --- 3. ОЧИЩЕННЯ КОДУВАННЯ, НЕВИДИМИХ СИМВОЛІВ ТА PANDOC-АРТЕФАКТІВ ---
def clean_invisible_and_pandoc(text: str) -> str:
    """
    Видаляє невидимі символи та екранування Pandoc, не чіпаючи fenced-блоки коду ```...```.
    """
    # Прибираємо UTF-8 BOM на початку та зводимо переноси рядків до Unix '\n'
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    # Вирізаємо Zero-Width символи (напр. U+200D) та замінюємо нерозривний пробіл \xa0 на звичайний
    text = re.sub(r"[\u200b-\u200f\ufeff\u202a-\u202e]", "", text)
    text = text.replace("\xa0", " ")

    # Розбиваємо текст на частини: парні індекси (0, 2, 4...) — проза, непарні (1, 3...) — блоки коду
    parts = re.split(r"(```.*?```)", text, flags=re.DOTALL)
    for idx in range(0, len(parts), 2):
        seg = parts[idx]
        # Прибираємо зайве екранування символів після експорту через Pandoc
        seg = seg.replace(r"\$", "$").replace(r"\|", "|")
        # Конвертуємо '---' / '--' у тире лише в прозі (не чіпаємо розділювачі Markdown-таблиць)
        fixed_lines: list[str] = []
        for line in seg.split("\n"):
            if re.match(r"^\s*\|[\s:\-|—–]+\|\s*$", line):
                fixed_lines.append(line)
                continue
            line = re.sub(r"(?<=\S)---(?=\S)", "—", line)
            line = re.sub(r" --- ", " — ", line)
            line = re.sub(r"(?<=\d)--(?=\d)", "–", line)
            line = re.sub(r" -- ", " — ", line)
            fixed_lines.append(line)
        seg = "\n".join(fixed_lines)
        # Прибираємо пробіл після '$', який виникав через '\$ 50,000'
        seg = re.sub(r"\$\s+(\d)", r"$\1", seg)
        parts[idx] = seg
    return "".join(parts)


def strip_top_title_description(lines: list[str]) -> list[str]:
    """
    Видаляє SEO-рядки 'Title: ...' і 'Description: ...' на початку тіла документа
    (включно з випадками, коли Description розбитий переносами на кілька рядків).
    """
    i = 0
    n = len(lines)
    while i < n and not lines[i].strip():
        i += 1
    if i < n and lines[i].startswith("Title:"):
        while i < n and lines[i].strip():  # Пропускаємо весь абзац Title до порожнього рядка
            i += 1
        while i < n and not lines[i].strip():
            i += 1
    if i < n and lines[i].startswith("Description:"):
        while i < n and lines[i].strip():  # Пропускаємо весь абзац Description до порожнього рядка
            i += 1
        while i < n and not lines[i].strip():
            i += 1
    return lines[i:]


def unwrap_paragraphs(lines: list[str]) -> list[str]:
    """
    Склеює жорстко перенесені по ~72 символи рядки абзаців в один рядок (для service_page).
    Зберігає заголовки (#), списки (-, *, 1.), цитати (>), таблиці (|) і блоки коду (```).
    """
    out: list[str] = []
    buf: list[str] = []

    def flush():
        if buf:
            out.append(" ".join(buf))
            buf.clear()

    in_code = False
    for line in lines:
        s = line.strip()
        if s.startswith("```"):
            flush()
            in_code = not in_code
            out.append(line)
            continue
        if in_code:
            out.append(line)
            continue
        if not s:
            flush()
            out.append("")
            continue
        # Якщо рядок є структурним елементом Markdown — не склеюємо його з попереднім текстом
        if re.match(r"^(#{1,6}\s+|[-*+]\s+|\d+\.\s+|>\s+|\||---+$|\*\*)", s):
            flush()
            out.append(s)
            continue
        buf.append(s)
    flush()
    return out


# --- 4. РЕКОНСТРУКЦІЯ РОЗІРВАНИХ КАРТОК У КЕЙСАХ (*_case.md) ---
def reconstruct_case_study(body: str, title: str) -> str:
    """
    Збирає розбиті по окремих рядках теги, KPI-метрики, опис клієнта та стек
    у структуровані Markdown-секції (### Key Results, ### About the Client, ### Tech Stack).
    """
    # Захист ідемпотентності: якщо кейс вже реконструйовано раніше, нічого не змінюємо
    if "### Key Results" in body:
        return body

    lines = body.splitlines()
    # Шукаємо початок основної частини кейсу (після шапки з метриками)
    split_idx = None
    for idx, l in enumerate(lines):
        if re.match(r"^###\s+(THE CHALLENGE|The client's needs)", l.strip(), re.I):
            split_idx = idx
            break
    if split_idx is None:
        return body

    # Беремо всі непорожні блоки до першої секції як лінійний потік токенів
    header_blocks = [l.strip() for l in lines[:split_idx] if l.strip()]
    rest = "\n".join(lines[split_idx:])

    # 1. Заголовок H1 та короткий вступ
    if header_blocks and header_blocks[0].startswith("## "):
        h1 = "# " + header_blocks[0][3:].strip()
        idx = 1
    else:
        h1 = f"# {title}"
        idx = 0

    intro = header_blocks[idx] if idx < len(header_blocks) else ""
    idx += 1

    # 2. Наступні 3 рядки в шаблоні кейсів — категорії (Focus Areas)
    cats = header_blocks[idx : idx + 3]
    idx += 3
    rem = header_blocks[idx:]

    # 3. Відокремлюємо KPI-токени від біографії клієнта (вона або після 'About the client', або >90 символів)
    kpi_tokens: list[str] = []
    pos = 0
    while pos < len(rem):
        tok = rem[pos]
        if tok.lower() == "about the client" or len(tok) > 90:
            break
        kpi_tokens.append(tok)
        pos += 1

    # Склеюємо розірвані KPI у читабельні буліти (напр. ['9,600', '+', 'hours...'] -> '**9,600+** — hours...')
    kpis: list[str] = []
    k = 0
    while k < len(kpi_tokens):
        t = kpi_tokens[k]
        if t in ("<", ">") and k + 3 < len(kpi_tokens):
            # Патерн із префіксом: ['<', '450', 'ms', 'voice bot...']
            kpis.append(f"- **{t}{kpi_tokens[k+1]} {kpi_tokens[k+2]}** — {kpi_tokens[k+3]}")
            k += 4
        elif k + 2 < len(kpi_tokens) and kpi_tokens[k + 1] in ("+", "%", "x", "M+", "sec", "ms"):
            # Патерн з одиницею виміру: ['25', '%', 'reduction...']
            unit = kpi_tokens[k + 1]
            sep = " " if unit in ("sec", "ms") else ""
            kpis.append(f"- **{t}{sep}{unit}** — {kpi_tokens[k+2]}")
            k += 3
        elif k + 1 < len(kpi_tokens):
            # Патерн з 2 частин: ['3M+', 'total unique users']
            kpis.append(f"- **{t}** — {kpi_tokens[k+1]}")
            k += 2
        else:
            kpis.append(f"- {t}")
            k += 1

    # 4. Розділяємо опис клієнта та перелік технологій (Tech Stack)
    tail = rem[pos:]
    client_paras: list[str] = []
    tech_items: list[str] = []
    mode = "client"
    for tok in tail:
        low = tok.lower()
        if low == "about the client":
            mode = "client"
            continue
        if low == "tech stack":
            mode = "tech"
            continue
        if mode == "client":
            # Якщо опис клієнта вже є, а далі йдуть короткі назви без крапки — це почався Tech Stack
            if client_paras and len(tok) < 40 and "." not in tok:
                mode = "tech"
                tech_items.append(tok)
            else:
                client_paras.append(tok)
        else:
            tech_items.append(tok)

    # 5. Збираємо оновлену шапку кейсу
    new_parts = [h1, "", intro, ""]
    if cats:
        new_parts.extend([f"**Focus Areas:** {', '.join(cats)}", ""])
    if kpis:
        new_parts.extend(["### Key Results", "", *kpis, ""])
    if client_paras:
        new_parts.extend(["### About the Client", ""])
        for cp in client_paras:
            new_parts.extend([cp, ""])
    if tech_items:
        new_parts.extend(["### Tech Stack", "", ", ".join(tech_items), ""])
    new_parts.append(rest)
    return "\n".join(new_parts)


# --- 5. ОЧИЩЕННЯ UI-ШУМУ ТА ТОЧКОВІ ПРАВКИ КОНКРЕТНИХ ФАЙЛІВ ---
def apply_file_specific_fixes(filename: str, body: str) -> str:
    """
    Видаляє глобальний UI-шум (кнопки, порожні заглушки картинок, хвости Metadata)
    і виправляє відомі дефекти розмітки та застарілі цифри компанії.
    """
    # Видаляємо службовий блок '## Metadata' в кінці Warehouse Automation Solution.md
    body = re.sub(r"\n##\s+Metadata\b.*", "", body, flags=re.DOTALL)

    # Глобально прибираємо рядки-кнопки без посилань, биті картинки та рекламні CTA-рядки
    cleaned_lines: list[str] = []
    for line in body.splitlines():
        s = line.strip()
        if re.match(
            r"^\[(Book a 30-minute strategy call|Book your 30-minute strategy call|Get pricing|"
            r"How we found the solution.*|Book a free .*|If you need an individual approach.*|"
            r"Illustration \d+|Diagram|embedded content:.*)\]$",
            s,
            re.I,
        ):
            continue
        if re.match(r"^(Get Pricing|See more\.\.\.)$", s, re.I):
            continue
        if re.match(r"^CTA\s*:.*$", s, re.I):
            continue
        if re.match(r"^!\[.*?\]\(assets/.*?\)$", s):
            continue
        if s.startswith("CTA buttons:"):
            continue
        cleaned_lines.append(line)
    body = "\n".join(cleaned_lines)

    # Регулярка для зламаних Pandoc-таблиць (враховує і '-', і вже сконвертовані '—')
    broken_table_re = re.compile(
        r"(### Why [Cc]ompanies [Cc]hoose DATAFOREST)\s*\n\s*[-—]{10,}.*?[-—]{10,}\s*\n\s*[-—]{10,}",
        re.DOTALL,
    )

    # Точкові правки конкретних файлів (опечатки, зламані таблиці, синхронізація метрик із ToV)
    if filename == "Data Engineering Service.md":
        body = re.sub(r"\b(?:DDisconnected|isconnected) systems\b", "Disconnected systems", body)
        body = re.sub(
            r"With 20\+ years of expertise and 50\+ complex projects\s+delivered",
            "Backed by 18+ years of co-founder data engineering experience and 550+ data engineering projects delivered",
            body,
        )
        body = broken_table_re.sub(
            "### Why companies choose DATAFOREST\n\n"
            "- **Battle-tested team:** 150+ engineers specializing in data, AI, and ML solutions for US and EU growing businesses and mid-market companies.\n"
            "- **Proven delivery track record:** 550+ data solutions delivered across finance, utilities, healthcare, retail, and SaaS—giving us reusable patterns, benchmarks, and accelerators.\n"
            "- **Outcomes first:** KPIs defined upfront around measurable business impact (revenue lift, churn drop, cost per action, SLA).\n"
            "- **Fast validation:** 2-week PoC to prove signal before full rollout.\n"
            "- **Future-proof data architecture:** Cloud-native data solutions that are elastic and AI-ready.\n"
            "- **Governance built in:** PII handling, lineage, and compliance (GDPR, HIPAA, SOC2).",
            body,
        )
        body = body.replace("Data Engineering Metaverse", "### Data Pipelines for Analytics & GenAI")

    elif filename == "Data Science_Service.md":
        body = body.replace("## Data Science Service: Turning Data Into Decisions", "# Data Science Service: Turning Data Into Decisions")
        body = body.replace(
            "proven in 87+ projects over 18 years",
            "backed by 550+ data solutions (data engineering and data science), 18+ years of co-founder data engineering experience, and 9+ years in AI and machine learning",
        )
        body = broken_table_re.sub(
            "### Why Companies Choose DATAFOREST\n\n"
            "- **Battle-tested team:** 150+ engineers specializing in data, AI, and ML solutions for US and EU growing businesses and mid-market companies.\n"
            "- **Proven track record:** 550+ data solutions and 200+ AI solutions delivered across utilities, healthcare, retail, and SaaS—giving us proven patterns, benchmarks, and accelerators.\n"
            "- **Outcomes first:** KPIs defined upfront (revenue lift, churn drop, cost per action, SLA, performance optimization KPIs).\n"
            "- **Fast validation:** 2-week PoC to prove signal before full rollout.\n"
            "- **Trusted and secure:** Security, governance, and MLOps baked in.\n"
            "- **Agentic automation:** AI agents orchestrate multi-step analytics workflows across your stack.",
            body,
        )

    elif filename == "Service_Generative AI.md":
        body = re.sub(
            r"we have over 100 engineers, delivered more\s+than 50 advanced generative AI projects",
            "we have 150+ engineers, delivered 200+ AI solutions (including 70+ AI agent projects)",
            body,
        )
        body = re.sub(
            r"With over a decade of experience in enterprise-grade\s+generative AI and data science",
            "With 9+ years of experience in AI and machine learning",
            body,
        )
        body = body.replace("### Generative AI for Enterprise Growth\n\n", "")
        body = body.replace(
            "### DATAFOREST positions generative AI as a core business transformation tool",
            "DATAFOREST positions generative AI as a core business transformation tool",
        )
        body = body.replace(
            "Watch the video to recognize that successful Gen AI adoption",
            "Successful Gen AI adoption",
        )

    elif filename == "Service Data Scraping.md":
        body = re.sub(
            r"We bring 20\s+years of data experience\.",
            "Our co-founders bring 18+ years of data engineering experience.",
            body,
        )

    elif filename == "Advanced Planning Systems Solution.md":
        body = body.replace("how our custom solution that we create for client will close client issues\n\n", "")

    elif filename == "Agentic AI for Financial Advisory_Solution.md":
        body = body.replace(
            "## How Agentic AI Eliminates Advisory Inefficiencies\n\n"
            "Real-Life Example: How Agentic AI Cut Advisor Workload and Boosted Upsells\n\n"
            "## Agentic AI in Financial Advisory Schema\n\n",
            "",
        )

    elif filename == "Decision Support System_Solution.md":
        body = body.replace(
            "# Develop your custom AI-powered Decision Support System that integrates your data, delivers actionable insights, and drives smarter decisions to boost revenue.\n\n",
            "",
        )
        body = body.replace("## How Enterprise Decision Support System Works\n\n", "")

    elif filename == "CDP for retail_Solution.md":
        body = body.replace(
            "## From fragmented data and generic offers to manual operations that slow down marketing execution, our custom-built customer data platform solutions tackle the real barriers to retail growth – unifying your data, enabling real-time AI-powered personalization, and automating manual workflows.",
            "From fragmented data and generic offers to manual operations that slow down marketing execution, our custom-built customer data platform solutions tackle the real barriers to retail growth — unifying your data, enabling real-time AI-powered personalization, and automating manual workflows.",
        )
        body = body.replace("## CDP for Retail Tech Schema\n\n", "")

    elif filename == "Blog-Event-Driven Data Pipeline Architecture for High-Load Systems.md":
        body = body.replace("### Infographic: How pipeline bottlenecks become business losses\n\n", "")

    elif filename == "Blog-7 Signs Your Data Platform Is Analytics-Ready but Not AI-Ready.md":
        body = body.replace(
            "We have delivered 70+ data engineering projects with 100+ engineers across data, ML, and DevOps.",
            "We have delivered 550+ data engineering projects with 150+ engineers across data, ML, and DevOps.",
        )

    elif filename == "Blog-Data Engineering Platform.md":
        body = body.replace(
            "This capability draws on 18+ years of direct experience. More than 100 dedicated software engineers have completed over 250+ projects.",
            "This capability draws on 18+ years of co-founder data engineering experience. Our team of 150+ engineers has completed 750+ projects, including 550+ data solutions.",
        )

    elif filename == "Blog-Data Integration Architecture_ Patterns, Framework and Diagram.md":
        body = body.replace(
            "We are a Databricks partner with 70+ data engineering projects delivered.",
            "We are a Databricks partner with 550+ data engineering projects delivered.",
        )

    elif filename == "Blog-AI Copilot vs AI Agent.md":
        body = body.replace(
            "The team brings 18+ years of technical expertise across 250+ completed corporate projects.",
            "Our co-founders bring 18+ years of data engineering expertise, and the team has delivered 750+ projects including 200+ AI solutions.",
        )

    elif filename == "Blog-Agentic AI in data engineering.md":
        body = body.replace(
            "With 18+ years of experience and 250+ completed projects, our team focuses on production stability.",
            "With 18+ years of co-founder data engineering experience, 9+ years in AI and ML, and 750+ completed projects, our team focuses on production stability.",
        )

    elif filename == "Blog-Data Engineering Staff Augmentation vs Outsourcing vs In-House.md":
        body = body.replace(
            "Drawing on 18+ years of experience, 250+ completed projects, 100+ software engineers, and a 92% client retention rate, our team evaluates your current staff, technical debt, delivery goals, and security rules. We recommend a practical setup through our data engineering services. Depending on your gaps, we provide augmented data engineers, a full project team, managed pipeline operations, or a hybrid setup.",
            "Drawing on 18+ years of co-founder data engineering experience, 750+ completed projects, 150+ engineers, and a 92% client retention rate, our team evaluates your current capabilities, technical debt, delivery goals, and security rules. We do not outsource individual developers; instead, we deliver full-team solutions through project-based (Time & Material or Fixed Budget) or Retainer engagements backed by our internal competence centers.",
        )

    # Якщо перший рядок тіла на сторінках сервісів/рішень не має '#', піднімаємо його до H1
    lines = body.splitlines()
    for idx, l in enumerate(lines):
        if l.strip():
            if not l.strip().startswith("#"):
                lines[idx] = f"# {l.strip()}"
            break
    return "\n".join(lines)


# --- 6. ГОЛОВНИЙ КОНВЕЄР ОБРОБКИ ВСІХ ФАЙЛІВ ---
def process_all() -> None:
    """Послідовно проганяє всі .md-файли в knowledge/raw через конвеєр очищення."""
    files = sorted(glob.glob(str(RAW_DIR / "*.md")))
    processed = 0

    for path_str in files:
        path = Path(path_str)
        fn = path.name
        if fn == "About DATAFOREST & Engagement Models.md":
            continue  # Канонічний файл створено вручну, він уже у фінальному форматі

        # Крок 1: читання та парсинг YAML-шапки
        raw = path.read_text(encoding="utf-8")
        fm, body = parse_doc(raw)
        new_fm = normalize_frontmatter(fm, fn)

        # Крок 2: очищення невидимих символів, Pandoc-екранування та верхніх SEO-тегів
        body = clean_invisible_and_pandoc(body)
        body = "\n".join(strip_top_title_description(body.splitlines()))

        # Крок 3: видалення UI-шуму, точкові правки тексту й таблиць
        body = apply_file_specific_fixes(fn, body)

        # Крок 4: форматування структури залежно від типу контенту
        if new_fm["content_type"] == "case_study":
            body = reconstruct_case_study(body, new_fm["title"])
        elif new_fm["content_type"] == "service_page":
            body = "\n".join(unwrap_paragraphs(body.splitlines()))

        # Крок 5: прибираємо зайві порожні рядки (3+ -> 2) і збираємо файл назад з YAML
        body = re.sub(r"\n{3,}", "\n\n", body).strip() + "\n"
        fm_yaml = yaml.safe_dump(new_fm, sort_keys=False, allow_unicode=True, width=1000).strip()
        final_text = f"---\n{fm_yaml}\n---\n\n{body}"

        path.write_text(final_text, encoding="utf-8", newline="\n")
        processed += 1

    print(f"Successfully cleaned and normalized {processed} files.")


if __name__ == "__main__":
    process_all()
