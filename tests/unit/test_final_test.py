"""Unit tests cho src/services/final_test.py — không cần DB, chạy độc lập."""
from __future__ import annotations

from src.services.final_test import compute_comparison


def _names(*cids):
    return {cid: f"Concept {cid}" for cid in cids}


class TestComputeComparison:
    def test_improvement_positive(self):
        diagnostic = {1: (1, 4)}  # 25%
        final = {1: (3, 4)}       # 75%
        out = compute_comparison(diagnostic, final, _names(1))
        c = out["per_concept"][0]
        assert c["diagnostic"]["score_percent"] == 0.25
        assert c["final"]["score_percent"] == 0.75
        assert c["delta_percent"] == 0.5
        assert out["overall"]["delta_percent"] == 0.5

    def test_regression_negative_delta(self):
        diagnostic = {1: (3, 4)}  # 75%
        final = {1: (1, 4)}       # 25%
        out = compute_comparison(diagnostic, final, _names(1))
        assert out["per_concept"][0]["delta_percent"] == -0.5
        assert out["overall"]["delta_percent"] == -0.5

    def test_division_by_zero_safe(self):
        diagnostic = {1: (0, 0)}
        final = {1: (0, 0)}
        out = compute_comparison(diagnostic, final, _names(1))
        c = out["per_concept"][0]
        assert c["diagnostic"]["score_percent"] == 0.0
        assert c["final"]["score_percent"] == 0.0
        assert c["delta_percent"] == 0.0

    def test_overall_aggregates_across_concepts(self):
        diagnostic = {1: (1, 2), 2: (0, 2)}   # tổng 1/4 = 25%
        final = {1: (2, 2), 2: (2, 2)}        # tổng 4/4 = 100%
        out = compute_comparison(diagnostic, final, _names(1, 2))
        ov = out["overall"]
        assert ov["diagnostic_correct"] == 1
        assert ov["diagnostic_total"] == 4
        assert ov["final_correct"] == 4
        assert ov["final_total"] == 4
        assert ov["diagnostic_percent"] == 0.25
        assert ov["final_percent"] == 1.0
        assert ov["delta_percent"] == 0.75

    def test_concept_missing_in_diagnostic(self):
        diagnostic = {1: (1, 2)}
        final = {1: (2, 2), 2: (1, 2)}  # concept 2 chỉ có ở final
        out = compute_comparison(diagnostic, final, _names(1, 2))
        c2 = next(c for c in out["per_concept"] if c["concept_id"] == 2)
        assert c2["diagnostic"]["total"] == 0
        assert c2["diagnostic"]["score_percent"] == 0.0
        assert c2["final"]["score_percent"] == 0.5

    def test_concept_missing_in_final(self):
        diagnostic = {1: (1, 2), 2: (1, 2)}
        final = {1: (2, 2)}  # concept 2 chỉ có ở diagnostic
        out = compute_comparison(diagnostic, final, _names(1, 2))
        c2 = next(c for c in out["per_concept"] if c["concept_id"] == 2)
        assert c2["final"]["total"] == 0
        assert c2["final"]["score_percent"] == 0.0

    def test_per_concept_sorted_by_id(self):
        diagnostic = {3: (1, 1), 1: (1, 1), 2: (1, 1)}
        final = {3: (1, 1), 1: (1, 1), 2: (1, 1)}
        out = compute_comparison(diagnostic, final, _names(1, 2, 3))
        ids = [c["concept_id"] for c in out["per_concept"]]
        assert ids == [1, 2, 3]

    def test_concept_name_filled(self):
        out = compute_comparison({1: (1, 1)}, {1: (1, 1)}, {1: "Vòng lặp"})
        assert out["per_concept"][0]["concept_name"] == "Vòng lặp"

    def test_empty_inputs(self):
        out = compute_comparison({}, {}, {})
        assert out["per_concept"] == []
        assert out["overall"]["diagnostic_percent"] == 0.0
        assert out["overall"]["final_percent"] == 0.0
        assert out["overall"]["delta_percent"] == 0.0
