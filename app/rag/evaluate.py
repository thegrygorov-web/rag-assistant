"""Stage 4: Retrieval evaluation & similarity threshold calibration.

Evaluates top-K retrieval quality (Hit Rate@K, MRR@K, Precision@K) on in-scope
queries, verifies NO_CONTEXT vs LOW_RELEVANCE separation, and sweeps cosine
similarity thresholds to recommend a calibrated ``SIMILARITY_THRESHOLD``.

Run from project root:
    python -m app.rag.evaluate
    python -m app.rag.evaluate --output eval/calibration_report.json
"""

from __future__ import annotations  # Дозволяє сучасно описувати типи даних у Python

import argparse  # Дозволяє запускати цей файл із командного рядка з прапорцями (напр., --output)
import json  # Для читання тестового набору та збереження фінального звіту у форматі JSON
from dataclasses import asdict, dataclass  # Прості контейнери для даних та швидке перетворення їх у словники (dict)
from pathlib import Path  # Зручна робота зі шляхами до файлів і папок (працює однаково на Windows і Linux)
from statistics import median  # Готова функція для підрахунку медіани (середини розподілу оцінок)
from typing import Any  # Підказка типу «будь-яке значення» для гнучких структур на кшталт JSON-звіту

from langchain_qdrant import QdrantVectorStore  # Інструмент для пошуку у векторній базі Qdrant

# Наші власні модулі з цього ж проєкту:
from app.config import get_settings  # Налаштування проєкту з .env
from app.rag.embeddings import get_embeddings  # Завантаження локальної моделі, яка перетворює текст на вектори
from app.rag.retriever import RetrievalStatus, retrieve_context  # Наша функція пошуку зі статусами з Stage 4
from app.rag.vectorstore import SearchResult, get_qdrant_client, get_vector_store  # Підключення до Qdrant і формат результату

DEFAULT_EVAL_PATH = Path("eval/retrieval_eval_set.json")
DEFAULT_THRESHOLDS = [round(0.50 + 0.01 * i, 2) for i in range(31)]  # 0.50 .. 0.80


@dataclass
class EvalCase:
    """Single evaluation query with expected retrieval status and sources."""

    id: str
    category: str
    expected_status: str
    query: str
    expected_source_ids: list[str]
    content_type: str | None = None
    service_category: str | None = None


@dataclass
class CaseRun:
    """Raw retrieval output for one evaluation case at ``max_k``."""

    case: EvalCase
    raw_hits: list[SearchResult]
    best_score: float | None
    status_at_zero: RetrievalStatus


@dataclass
class TopKMetrics:
    """Ranking quality metrics over in-scope queries for a given ``k``."""

    k: int
    total_in_scope: int
    hit_rate: float
    mrr: float
    precision_at_k: float


@dataclass
class ThresholdMetrics:
    """Classification metrics for a candidate ``similarity_threshold`` at ``top_k``."""

    threshold: float
    in_scope_total: int
    in_scope_accepted: int
    in_scope_relevant_accepted: int
    in_scope_tpr: float
    relevant_hit_tpr: float
    out_of_scope_total: int
    out_of_scope_false_positives: int
    out_of_scope_fpr: float
    out_of_scope_tnr: float
    balanced_accuracy: float
    f1_score: float


def load_eval_cases(eval_path: Path = DEFAULT_EVAL_PATH) -> list[EvalCase]:
    """Load evaluation cases from JSON file."""
    data = json.loads(eval_path.read_text(encoding="utf-8"))
    cases: list[EvalCase] = []
    for item in data.get("cases", []):
        cases.append(
            EvalCase(
                id=str(item["id"]),
                category=str(item["category"]),
                expected_status=str(item["expected_status"]),
                query=str(item["query"]),
                expected_source_ids=list(item.get("expected_source_ids", [])),
                content_type=item.get("content_type"),
                service_category=item.get("service_category"),
            )
        )
    return cases


def execute_eval_runs(
    cases: list[EvalCase],
    *,
    vector_store: QdrantVectorStore,
    max_k: int = 10,
) -> list[CaseRun]:
    """Проганяє кожен тестовий запит через базу один раз із порогом 0.0.

    Чому так: пошук у векторній базі — найповільніша операція. Ми забираємо
    одразу до max_k результатів без відсікання, щоб потім миттєво в пам'яті
    порахувати метрики для різних K (3, 5, 8) та різних порогів (0.50..0.80).
    """
    runs: list[CaseRun] = []
    for case in cases:
        outcome = retrieve_context(
            case.query,
            vector_store=vector_store,
            top_k=max_k,
            similarity_threshold=0.0,
            content_type=case.content_type,
            service_category=case.service_category,
        )
        runs.append(
            CaseRun(
                case=case,
                raw_hits=outcome.hits,
                best_score=outcome.best_score,
                status_at_zero=outcome.status,
            )
        )
    return runs


def compute_topk_metrics(
    runs: list[CaseRun],
    k_values: tuple[int, ...] = (3, 5, 8),
) -> list[TopKMetrics]:
    """Рахує три головні метрики якості пошуку для різних K (кількості фрагментів):

    - HitRate@K: у якій частці питань потрібний документ взагалі знайшовся в топ-K.
    - MRR@K: наскільки високо стоїть перший правильний документ (1.0 = завжди на 1-му місці).
    - Precision@K: яка частка з повернутих K фрагментів справді стосується правильної теми.
    """
    in_scope = [
        r for r in runs if r.case.expected_status == RetrievalStatus.SUFFICIENT.value
    ]
    total = len(in_scope)
    if total == 0:
        return []

    results: list[TopKMetrics] = []
    for k in k_values:
        hits_count = 0
        rr_sum = 0.0
        precision_sum = 0.0

        for run in in_scope:
            expected = set(run.case.expected_source_ids)
            top_hits = run.raw_hits[:k]
            # Для кожного знайденого фрагмента позначаємо True, якщо він із потрібного документа.
            relevant_flags = [h.source_id in expected for h in top_hits]

            if any(relevant_flags):
                hits_count += 1
                # Позиція першого правильного фрагмента (1, 2, 3...): 1/1 = 1.0, 1/2 = 0.5 і т.д.
                first_rank = relevant_flags.index(True) + 1
                rr_sum += 1.0 / first_rank

            denom = min(k, len(top_hits)) if top_hits else k
            precision_sum += sum(relevant_flags) / denom

        results.append(
            TopKMetrics(
                k=k,
                total_in_scope=total,
                hit_rate=round(hits_count / total, 4),
                mrr=round(rr_sum / total, 4),
                precision_at_k=round(precision_sum / total, 4),
            )
        )
    return results


def sweep_thresholds(
    runs: list[CaseRun],
    *,
    top_k: int = 5,
    thresholds: list[float] | None = None,
) -> list[ThresholdMetrics]:
    """Evaluate candidate similarity thresholds for ``top_k``."""
    candidate_thresholds = thresholds or DEFAULT_THRESHOLDS
    in_scope = [
        r for r in runs if r.case.expected_status == RetrievalStatus.SUFFICIENT.value
    ]
    out_of_scope = [
        r for r in runs if r.case.expected_status == RetrievalStatus.LOW_RELEVANCE.value
    ]

    in_total = len(in_scope)
    oos_total = len(out_of_scope)
    metrics_list: list[ThresholdMetrics] = []

    for thr in candidate_thresholds:
        tp_any = 0
        tp_relevant = 0
        for run in in_scope:
            top_hits = run.raw_hits[:top_k]
            accepted = [h for h in top_hits if h.score >= thr]
            if accepted:
                tp_any += 1
                expected = set(run.case.expected_source_ids)
                if any(h.source_id in expected for h in accepted):
                    tp_relevant += 1

        fp_oos = 0
        for run in out_of_scope:
            top_hits = run.raw_hits[:top_k]
            if any(h.score >= thr for h in top_hits):
                fp_oos += 1

        tpr = tp_any / in_total if in_total else 0.0
        rel_tpr = tp_relevant / in_total if in_total else 0.0
        fpr = fp_oos / oos_total if oos_total else 0.0
        tnr = 1.0 - fpr
        balanced_acc = 0.5 * (rel_tpr + tnr)

        fn_rel = in_total - tp_relevant
        denom = 2 * tp_relevant + fp_oos + fn_rel
        f1 = (2 * tp_relevant / denom) if denom > 0 else 0.0

        metrics_list.append(
            ThresholdMetrics(
                threshold=thr,
                in_scope_total=in_total,
                in_scope_accepted=tp_any,
                in_scope_relevant_accepted=tp_relevant,
                in_scope_tpr=round(tpr, 4),
                relevant_hit_tpr=round(rel_tpr, 4),
                out_of_scope_total=oos_total,
                out_of_scope_false_positives=fp_oos,
                out_of_scope_fpr=round(fpr, 4),
                out_of_scope_tnr=round(tnr, 4),
                balanced_accuracy=round(balanced_acc, 4),
                f1_score=round(f1, 4),
            )
        )
    return metrics_list


def recommend_threshold(sweep: list[ThresholdMetrics]) -> ThresholdMetrics | None:
    """Обирає найкращий поріг схожості.

    Шукає поріг із максимальним балансом між двома цілями:
    1) пропускати правильні питання по темі (relevant_hit_tpr),
    2) відсіювати сторонні питання (out_of_scope_tnr).
    Якщо кілька порогів дають однаковий максимум (плато), беремо середину,
    щоб мати запас надійності з обох боків.
    """
    if not sweep:
        return None
    best_bal = max(m.balanced_accuracy for m in sweep)
    best_candidates = [m for m in sweep if m.balanced_accuracy == best_bal]
    best_f1 = max(m.f1_score for m in best_candidates)
    best_candidates = [m for m in best_candidates if m.f1_score == best_f1]
    return best_candidates[len(best_candidates) // 2]


def _score_summary(scores: list[float]) -> dict[str, float | None]:
    if not scores:
        return {"count": 0, "min": None, "median": None, "max": None}
    return {
        "count": len(scores),
        "min": round(min(scores), 4),
        "median": round(median(scores), 4),
        "max": round(max(scores), 4),
    }


def build_report(
    runs: list[CaseRun],
    *,
    top_k: int = 5,
    k_values: tuple[int, ...] = (3, 5, 8),
) -> dict[str, Any]:
    """Assemble full evaluation & calibration report."""
    topk_metrics = compute_topk_metrics(runs, k_values=k_values)
    sweep = sweep_thresholds(runs, top_k=top_k)
    recommended = recommend_threshold(sweep)

    in_scope_best_scores: list[float] = []
    in_scope_relevant_scores: list[float] = []
    oos_best_scores: list[float] = []
    no_context_checks: list[dict[str, Any]] = []
    per_case_details: list[dict[str, Any]] = []

    for run in runs:
        top_hits = run.raw_hits[:top_k]
        expected = set(run.case.expected_source_ids)
        rel_scores = [h.score for h in top_hits if h.source_id in expected]

        if run.case.expected_status == RetrievalStatus.SUFFICIENT.value:
            if run.best_score is not None:
                in_scope_best_scores.append(run.best_score)
            if rel_scores:
                in_scope_relevant_scores.append(max(rel_scores))
        elif run.case.expected_status == RetrievalStatus.LOW_RELEVANCE.value:
            if run.best_score is not None:
                oos_best_scores.append(run.best_score)
        elif run.case.expected_status == RetrievalStatus.NO_CONTEXT.value:
            no_context_checks.append(
                {
                    "id": run.case.id,
                    "query": run.case.query,
                    "actual_status": run.status_at_zero.value,
                    "passed": run.status_at_zero == RetrievalStatus.NO_CONTEXT,
                }
            )

        per_case_details.append(
            {
                "id": run.case.id,
                "category": run.case.category,
                "expected_status": run.case.expected_status,
                "query": run.case.query,
                "best_score": round(run.best_score, 4)
                if run.best_score is not None
                else None,
                "top1_source_id": top_hits[0].source_id if top_hits else None,
                "top1_relevant": (top_hits[0].source_id in expected)
                if top_hits and expected
                else None,
                "any_relevant_in_topk": any(h.source_id in expected for h in top_hits)
                if expected
                else None,
                "best_relevant_score": round(max(rel_scores), 4)
                if rel_scores
                else None,
            }
        )

    return {
        "eval_top_k": top_k,
        "topk_metrics": [asdict(m) for m in topk_metrics],
        "score_distributions": {
            "in_scope_best_score": _score_summary(in_scope_best_scores),
            "in_scope_best_relevant_score": _score_summary(in_scope_relevant_scores),
            "out_of_scope_best_score": _score_summary(oos_best_scores),
        },
        "no_context_checks": no_context_checks,
        "recommended_threshold": asdict(recommended) if recommended else None,
        "threshold_sweep": [asdict(m) for m in sweep],
        "cases": per_case_details,
    }


def _print_report(report: dict[str, Any]) -> None:
    print("=== Stage 4: Retrieval Evaluation & Threshold Calibration ===\n")
    print("1) Top-K Ranking Quality (In-Scope Queries):")
    for m in report["topk_metrics"]:
        print(
            f"   K={m['k']}: HitRate={m['hit_rate']:.2%} | "
            f"MRR={m['mrr']:.4f} | Precision@K={m['precision_at_k']:.2%}"
        )

    print("\n2) Score Distributions:")
    dist = report["score_distributions"]
    for label, stats in dist.items():
        print(
            f"   {label}: count={stats['count']}, min={stats['min']}, "
            f"median={stats['median']}, max={stats['max']}"
        )

    print("\n3) NO_CONTEXT Filter Checks:")
    for chk in report["no_context_checks"]:
        print(
            f"   {chk['id']}: status={chk['actual_status']} | passed={chk['passed']}"
        )

    print(f"\n4) Threshold Sweep (at top_k={report['eval_top_k']}):")
    print(
        "   thr   | rel_TPR | oos_FPR | oos_TNR | bal_acc | f1_score"
    )
    print("   ------+---------+---------+---------+---------+---------")
    for row in report["threshold_sweep"]:
        print(
            f"   {row['threshold']:.2f}  | {row['relevant_hit_tpr']:.2%}  | "
            f"{row['out_of_scope_fpr']:.2%}  | {row['out_of_scope_tnr']:.2%}  | "
            f"{row['balanced_accuracy']:.4f}  | {row['f1_score']:.4f}"
        )

    rec = report.get("recommended_threshold")
    if rec:
        print(
            f"\nRecommended similarity_threshold: {rec['threshold']:.2f} "
            f"(relevant_TPR={rec['relevant_hit_tpr']:.2%}, "
            f"OOS_TNR={rec['out_of_scope_tnr']:.2%}, "
            f"balanced_acc={rec['balanced_accuracy']:.4f}, "
            f"F1={rec['f1_score']:.4f})"
        )

    print("\n5) Per-Case Summary:")
    for c in report["cases"]:
        print(
            f"   [{c['id']}] ({c['expected_status']}) score={c['best_score']} "
            f"| top1={c['top1_source_id']} | in_topK={c['any_relevant_in_topk']}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Stage 4: Evaluate retrieval quality and calibrate similarity threshold."
    )
    parser.add_argument(
        "--eval-path",
        type=Path,
        default=DEFAULT_EVAL_PATH,
        help="Path to retrieval evaluation JSON dataset.",
    )
    parser.add_argument(
        "--top-k",
        type=int,
        default=None,
        help="Target top_k for threshold sweep (defaults to settings.retrieval_top_k).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional path to write full JSON calibration report.",
    )
    args = parser.parse_args()

    settings = get_settings()
    target_top_k = args.top_k or settings.retrieval_top_k
    cases = load_eval_cases(args.eval_path)

    embeddings = get_embeddings(settings)
    client = get_qdrant_client(settings)
    try:
        store = get_vector_store(client, settings.qdrant_collection, embeddings)
        runs = execute_eval_runs(cases, vector_store=store, max_k=max(10, target_top_k))
    finally:
        client.close()

    report = build_report(runs, top_k=target_top_k)
    _print_report(report)

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"\nSaved report to {args.output}")


if __name__ == "__main__":
    main()
