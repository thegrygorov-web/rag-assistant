"""Generate a branded PDF from resources/lead_magnets/pain_to_solution_guide.md.

Uses `markdown-it-py` for Markdown-to-HTML conversion and headless Microsoft Edge
(or Chrome) to render a crisp, executive-ready PDF with embedded DATAFOREST logo.
"""

from __future__ import annotations

import base64
import subprocess
import tempfile
from pathlib import Path

from markdown_it import MarkdownIt

ROOT = Path(__file__).resolve().parent.parent
MD_PATH = ROOT / "resources" / "lead_magnets" / "pain_to_solution_guide.md"
PDF_PATH = ROOT / "resources" / "lead_magnets" / "pain_to_solution_guide.pdf"
LOGO_PATH = ROOT / "app" / "static" / "dataforest-logo.png"

EDGE_PATHS = (
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
)


def _find_browser() -> Path:
    for path in EDGE_PATHS:
        if path.exists():
            return path
    raise FileNotFoundError("Neither Microsoft Edge nor Google Chrome was found for PDF rendering.")


def build_html(md_text: str, logo_b64: str) -> str:
    md = MarkdownIt("commonmark", {"html": False, "linkify": True}).enable("table")
    body_html = md.render(md_text)

    # Strip the top H1/H3 from markdown body since we render a dedicated branded hero header.
    lines = body_html.splitlines()
    filtered_lines: list[str] = []
    skipped_h1 = False
    skipped_h3 = False
    for line in lines:
        if not skipped_h1 and line.startswith("<h1>"):
            skipped_h1 = True
            continue
        if not skipped_h3 and line.startswith("<h3>"):
            skipped_h3 = True
            continue
        filtered_lines.append(line)
    content_html = "\n".join(filtered_lines)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <title>DATAFOREST Need-to-Solution Phrasebook</title>
  <style>
    @page {{
      size: A4;
      margin: 14mm 14mm 16mm 14mm;
    }}
    * {{
      box-sizing: border-box;
    }}
    body {{
      font-family: "Segoe UI", -apple-system, BlinkMacSystemFont, Roboto, Helvetica, Arial, sans-serif;
      color: #1e293b;
      font-size: 9.5pt;
      line-height: 1.45;
      margin: 0;
      padding: 0;
    }}
    .hero {{
      background: linear-gradient(135deg, #0e0a2e 0%, #1e1b4b 60%, #1d4ed8 100%);
      color: #ffffff;
      border-radius: 12px;
      padding: 18px 22px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 18px;
      margin-bottom: 14px;
    }}
    .hero-text {{
      flex: 1;
    }}
    .hero-eyebrow {{
      font-size: 8pt;
      text-transform: uppercase;
      letter-spacing: 0.08em;
      color: #93c5fd;
      font-weight: 700;
      margin-bottom: 4px;
    }}
    .hero-title {{
      font-size: 17pt;
      font-weight: 800;
      margin: 0 0 6px 0;
      line-height: 1.2;
      color: #ffffff;
    }}
    .hero-subtitle {{
      font-size: 9.5pt;
      color: #e2e8f0;
      margin: 0;
      line-height: 1.35;
    }}
    .hero-logo {{
      width: 68px;
      height: 68px;
      border-radius: 12px;
      object-fit: cover;
      flex-shrink: 0;
      border: 1px solid rgba(255, 255, 255, 0.2);
    }}
    p {{
      margin: 0 0 8px 0;
    }}
    hr {{
      border: none;
      border-top: 1px solid #e2e8f0;
      margin: 12px 0;
    }}
    h2 {{
      font-size: 11.5pt;
      font-weight: 700;
      color: #0e0a2e;
      margin: 14px 0 4px 0;
      padding-left: 8px;
      border-left: 3.5px solid #2563eb;
      page-break-after: avoid;
    }}
    h2 + p em {{
      color: #475569;
      font-size: 9pt;
    }}
    table {{
      width: 100%;
      border-collapse: collapse;
      margin: 6px 0 12px 0;
      font-size: 8.4pt;
      table-layout: fixed;
    }}
    thead {{
      display: table-header-group;
    }}
    tr {{
      page-break-inside: avoid;
    }}
    th {{
      background: #eff6ff;
      color: #1e3a8a;
      font-weight: 700;
      text-align: left;
      padding: 6px 7px;
      border-top: 1.5px solid #93c5fd;
      border-bottom: 1.5px solid #93c5fd;
    }}
    td {{
      padding: 6px 7px;
      border-bottom: 1px solid #e2e8f0;
      vertical-align: top;
      word-wrap: break-word;
    }}
    tbody tr:nth-child(even) {{
      background: #f8fafc;
    }}
    th:nth-child(1), td:nth-child(1) {{
      width: 5%;
      text-align: center;
      font-weight: 700;
      color: #2563eb;
    }}
    th:nth-child(2), td:nth-child(2) {{
      width: 31%;
    }}
    th:nth-child(3), td:nth-child(3) {{
      width: 26%;
    }}
    th:nth-child(4), td:nth-child(4) {{
      width: 24%;
    }}
    th:nth-child(5), td:nth-child(5) {{
      width: 14%;
    }}
    a {{
      color: #2563eb;
      text-decoration: none;
      font-weight: 600;
    }}
    ul {{
      margin: 6px 0 10px 0;
      padding-left: 18px;
    }}
    li {{
      margin-bottom: 4px;
    }}
    .footer-cta {{
      margin-top: 12px;
      background: #f1f5f9;
      border: 1px solid #cbd5e1;
      border-radius: 8px;
      padding: 10px 14px;
      font-size: 8.8pt;
      color: #334155;
      page-break-inside: avoid;
    }}
  </style>
</head>
<body>
  <div class="hero">
    <div class="hero-text">
      <div class="hero-eyebrow">DATAFOREST Client Guide</div>
      <h1 class="hero-title">Need-to-Solution Phrasebook</h1>
      <p class="hero-subtitle">Top 20 Business, Data &amp; AI Challenges — From Plain English to the Right Service &amp; Solution</p>
    </div>
    <img class="hero-logo" src="data:image/png;base64,{logo_b64}" alt="DATAFOREST" />
  </div>
  {content_html}
  <div class="footer-cta">
    <strong>Ready to discuss your challenge?</strong> Book a discovery call or explore our services at
    <a href="https://dataforest.ai">https://dataforest.ai</a>.
  </div>
</body>
</html>
"""


def main() -> None:
    md_text = MD_PATH.read_text(encoding="utf-8")
    logo_b64 = base64.b64encode(LOGO_PATH.read_bytes()).decode("ascii")
    html = build_html(md_text, logo_b64)

    browser = _find_browser()
    with tempfile.NamedTemporaryFile("w", suffix=".html", encoding="utf-8", delete=False) as tmp:
        tmp.write(html)
        tmp_html = Path(tmp.name)

    with tempfile.TemporaryDirectory() as user_data_dir:
        try:
            subprocess.run(
                [
                    str(browser),
                    "--headless=new",
                    "--disable-gpu",
                    "--no-sandbox",
                    f"--user-data-dir={user_data_dir}",
                    "--no-pdf-header-footer",
                    f"--print-to-pdf={PDF_PATH}",
                    tmp_html.as_uri(),
                ],
                check=True,
                timeout=30,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        finally:
            tmp_html.unlink(missing_ok=True)

    print(f"Generated {PDF_PATH} ({PDF_PATH.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
