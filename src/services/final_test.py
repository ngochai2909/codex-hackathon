"""Pure logic cho test ĐẦU RA — so sánh điểm test đầu vào (diagnostic) vs đầu ra.

Không gọi DB/LLM — nhận dict {concept_id: (correct, total)} → trả cấu trúc so sánh.
Dễ unit test độc lập.
"""
from __future__ import annotations


def _percent(correct: int, total: int) -> float:
    """Tỷ lệ đúng 0..1, tránh chia 0 (total=0 → 0.0)."""
    return round(correct / total, 4) if total else 0.0


def compute_comparison(
    diagnostic: dict[int, tuple[int, int]],
    final: dict[int, tuple[int, int]],
    concept_names: dict[int, str],
) -> dict:
    """So sánh điểm theo từng chủ đề + tổng.

    diagnostic / final: {concept_id: (correct, total)}.
    Trả {per_concept: [...], overall: {...}}.
    delta_percent = final_percent - diagnostic_percent (dương = tiến bộ).
    """
    all_ids = sorted(set(diagnostic) | set(final))

    per_concept = []
    dg_correct_sum = dg_total_sum = fn_correct_sum = fn_total_sum = 0

    for cid in all_ids:
        dg_c, dg_t = diagnostic.get(cid, (0, 0))
        fn_c, fn_t = final.get(cid, (0, 0))
        dg_pct = _percent(dg_c, dg_t)
        fn_pct = _percent(fn_c, fn_t)

        dg_correct_sum += dg_c
        dg_total_sum += dg_t
        fn_correct_sum += fn_c
        fn_total_sum += fn_t

        per_concept.append({
            "concept_id": cid,
            "concept_name": concept_names.get(cid, ""),
            "diagnostic": {"correct": dg_c, "total": dg_t, "score_percent": dg_pct},
            "final": {"correct": fn_c, "total": fn_t, "score_percent": fn_pct},
            "delta_percent": round(fn_pct - dg_pct, 4),
        })

    overall_dg = _percent(dg_correct_sum, dg_total_sum)
    overall_fn = _percent(fn_correct_sum, fn_total_sum)
    overall = {
        "diagnostic_percent": overall_dg,
        "final_percent": overall_fn,
        "delta_percent": round(overall_fn - overall_dg, 4),
        "diagnostic_correct": dg_correct_sum,
        "diagnostic_total": dg_total_sum,
        "final_correct": fn_correct_sum,
        "final_total": fn_total_sum,
    }

    return {"per_concept": per_concept, "overall": overall}
