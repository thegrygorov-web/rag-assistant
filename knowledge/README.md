# Knowledge Base Format Guide (for Stage 2: Ingestion)

Place raw English source documents in `knowledge/raw/`.

## Recommended Format: Markdown (`.md`)

Markdown keeps headings (`#`, `##`, `###`) and lists intact, which helps split documents into clean, meaningful chunks.

### Recommended File Template

```markdown
---
source_id: case_logistics_pipeline_optimization
document_title: Data Pipeline Cost Optimization for Logistics Client
content_type: case_study
url: https://dataforest.ai/cases/logistics-pipeline-optimization
updated_at: 2026-12-01
language: en
service_category: data_engineering
---

# Data Pipeline Cost Optimization for Logistics Client

## Client Challenge
...

## Solution
...

## Results
...
```

### Allowed `content_type` values
- `service_page`
- `solution_page`
- `case_study`
- `article`
- `transcript`
- `documentation`
