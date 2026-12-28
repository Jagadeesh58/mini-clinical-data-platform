"""Tests for shared query guard, CLI, localhost API, attack defenses, and 3-query attack."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api import create_app
from config import REFUSAL_MESSAGE
from pipeline.guard import (
    QueryGuard,
    QueryRefusedError,
    QueryValidationError,
    validate_cohort_query,
)
from query import main as query_cli_main
from run import run_pipeline


def _publish_fake(fake_data_dir: Path, tmp_path: Path) -> Path:
    out_dir = tmp_path / "out"
    state_dir = tmp_path / "state"
    run_pipeline(
        fake_data_dir,
        out_dir=out_dir,
        key_file=state_dir / "hmac.key",
        history_dir=state_dir,
    )
    return out_dir / "clinical.duckdb"


def test_validation_rejects_bad_inputs_without_echoing() -> None:
    secret_input = "DROP_TABLE_SECRET_TOKEN"
    with pytest.raises(QueryValidationError) as exc:
        validate_cohort_query(diagnosis_code=secret_input + ";--")
    assert secret_input not in str(exc.value)

    with pytest.raises(QueryValidationError, match="decimal"):
        validate_cohort_query(lab_code="4548-4", comparison=">", threshold="5.75")

    q = validate_cohort_query(lab_code="4548-4", comparison=">", threshold="5.7")
    assert q.threshold == 5.7


def test_guard_blocks_small_complement_pairwise_swap_and_restart(tmp_path: Path) -> None:
    hist = tmp_path / "history"
    guard = QueryGuard(hist)

    # Count 0 and 1..9 produce identical refusal message
    msgs: set[str] = set()
    for size in (0, 1, 5, 9):
        with pytest.raises(QueryRefusedError) as exc:
            guard.evaluate_and_record("ds1", 50, {f"p{i}" for i in range(size)})
        msgs.add(str(exc.value))
    assert msgs == {REFUSAL_MESSAGE}

    # Complement 1..9 refused with identical message
    with pytest.raises(QueryRefusedError) as exc:
        guard.evaluate_and_record("ds1", 50, {f"p{i}" for i in range(45)})
    assert str(exc.value) == REFUSAL_MESSAGE

    # Valid base query (20 out of 60)
    base = {f"p{i}" for i in range(20)}
    assert guard.evaluate_and_record("ds1", 60, base) == 20

    # Restart simulation: new QueryGuard reading same history dir
    restarted = QueryGuard(hist)
    # Differ by 1 (add 1)
    with pytest.raises(QueryRefusedError) as exc:
        restarted.evaluate_and_record("ds1", 60, base | {"p20"})
    assert str(exc.value) == REFUSAL_MESSAGE

    # Swapped patient (same count 20, 1 removed + 1 added)
    with pytest.raises(QueryRefusedError) as exc:
        restarted.evaluate_and_record("ds1", 60, (base - {"p0"}) | {"p30"})
    assert str(exc.value) == REFUSAL_MESSAGE

    # Identical query repeated is allowed (A - B == 0 and B - A == 0)
    assert restarted.evaluate_and_record("ds1", 60, base) == 20


def test_three_query_attack_bypasses_pairwise_guard_honestly(tmp_path: Path) -> None:
    guard = QueryGuard(tmp_path / "hist_3q")
    p = {f"P{i}" for i in range(10)}
    q = {f"Q{i}" for i in range(10)}
    m = {f"M{i}" for i in range(10)}
    t = {"TARGET"}
    n_total = 31

    c1 = guard.evaluate_and_record("ds3q", n_total, p | m)
    c2 = guard.evaluate_and_record("ds3q", n_total, q | m)
    c3 = guard.evaluate_and_record("ds3q", n_total, p | q | t)

    assert (c1, c2, c3) == (20, 20, 21)
    # 2*N - (c1 + c2 + c3) == 1 recovers the single target patient.
    assert 2 * n_total - (c1 + c2 + c3) == 1


def test_api_endpoints_and_safe_errors(fake_data_dir: Path, tmp_path: Path) -> None:
    db = _publish_fake(fake_data_dir, tmp_path)
    hist = tmp_path / "api_hist"
    client = TestClient(create_app(db_path=db, history_dir=hist))

    r_health = client.get("/health")
    assert r_health.status_code == 200
    assert r_health.json() == {"status": "ok"}

    research = {
        "diagnosis_code": "44054006",
        "drug": "metformin",
        "min_age_at_first_start": 18,
        "lab_code": "4548-4",
        "comparison": ">",
        "threshold": 5.7,
        "later_than_first_drug_start": True,
    }
    r_count = client.post("/count", json=research)
    assert r_count.status_code == 200
    assert r_count.json() == {"count": 23}

    r_cohort = client.post("/cohort", json=research)
    assert r_cohort.status_code == 200
    assert r_cohort.json()["count"] == 23
    assert "patient_id" not in r_cohort.text

    # Free SQL / extra field rejected without echoing input
    evil = "SELECT * FROM patients; --SECRET"
    r_extra = client.post("/count", json={"sql": evil})
    assert r_extra.status_code == 400
    assert evil not in r_extra.text
    assert "Traceback" not in r_extra.text

    # Threshold > 1 decimal rejected
    bad_thresh = dict(research, threshold=5.75)
    r_thresh = client.post("/count", json=bad_thresh)
    assert r_thresh.status_code == 400
    assert "5.75" not in r_thresh.text

    # Query differing by 1..9 (remove 1 patient via stricter threshold 6.3?)
    # Verify small-cohort query (threshold 99.0 -> 0 patients) is refused with identical message
    small_q = dict(research, threshold=99.0)
    r_small = client.post("/count", json=small_q)
    assert r_small.status_code == 403
    assert r_small.json() == {"error": REFUSAL_MESSAGE}


def test_cli_uses_same_guard_and_persists_history(
    fake_data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _publish_fake(fake_data_dir, tmp_path)
    hist = tmp_path / "cli_hist"

    rc1 = query_cli_main(
        [
            "--db",
            str(db),
            "--history-dir",
            str(hist),
            "--diagnosis",
            "44054006",
            "--drug",
            "metformin",
            "--min-age",
            "18",
            "--lab",
            "4548-4",
            "--op",
            ">",
            "--threshold",
            "5.7",
            "--later-than-start",
        ]
    )
    assert rc1 == 0
    assert '"count": 23' in capsys.readouterr().out

    rc2 = query_cli_main(
        [
            "--db",
            str(db),
            "--history-dir",
            str(hist),
            "--diagnosis",
            "44054006",
            "--drug",
            "metformin",
            "--min-age",
            "18",
            "--lab",
            "4548-4",
            "--op",
            ">",
            "--threshold",
            "99.0",
            "--later-than-start",
        ]
    )
    assert rc2 == 2
    assert REFUSAL_MESSAGE in capsys.readouterr().err
