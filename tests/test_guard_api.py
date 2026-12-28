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
    guard = QueryGuard(tmp_path / "hist_3q", policy="pairwise")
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


def test_approved_templates_blocks_arbitrary_multi_filter(
    fake_data_dir: Path, tmp_path: Path
) -> None:
    db = _publish_fake(fake_data_dir, tmp_path)
    hist = tmp_path / "tmpl_hist"
    guard = QueryGuard(hist, policy="approved_templates")

    # Single-filter count is allowed.
    res_single = guard.run_guarded_query(db, validate_cohort_query(diagnosis_code="44054006"))
    assert res_single["count"] >= 10

    # Arbitrary multi-filter combination (not the official research template) is refused.
    arb = validate_cohort_query(
        diagnosis_code="44054006",
        drug="metformin",
        min_age_at_first_start=18,
        lab_code="4548-4",
        comparison=">",
        threshold=5.8,
        later_than_first_drug_start=True,
    )
    with pytest.raises(QueryRefusedError, match=REFUSAL_MESSAGE):
        guard.run_guarded_query(db, arb)


def test_concurrent_sqlite_guard_threads_and_processes(tmp_path: Path) -> None:
    """Two overlapping sets differing by 1 submitted concurrently: exactly one wins."""
    import concurrent.futures
    import subprocess
    import sys

    hist = tmp_path / "conc_threads"
    set_a = {f"p{i}" for i in range(20)}
    set_b = set_a | {"p20"}  # Diff = 1 from set_a!

    def _submit(members: set[str]) -> str:
        g = QueryGuard(hist, policy="pairwise", timeout=15.0)
        try:
            g.evaluate_and_record("conc_ds", 60, members)
            return "ok"
        except QueryRefusedError:
            return "refused"

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(_submit, set_a), pool.submit(_submit, set_b)]
        outcomes = sorted(f.result() for f in futs)
    assert outcomes == ["ok", "refused"]

    # Cross-process concurrency check using two real Python subprocesses.
    proc_hist = tmp_path / "conc_procs"
    script = (
        "import sys; from pathlib import Path; "
        "from pipeline.guard import QueryGuard, QueryRefusedError; "
        "g = QueryGuard(Path(sys.argv[1]), policy='pairwise', timeout=15.0); "
        "s = {f'p{i}' for i in range(20)} | ({'p20'} if sys.argv[2] == 'b' else set()); "
        "print('ok' if (g.evaluate_and_record('pd', 60, s) >= 10) else 'bad')"
    )
    p1 = subprocess.Popen(
        [sys.executable, "-c", script, str(proc_hist), "a"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    p2 = subprocess.Popen(
        [sys.executable, "-c", script, str(proc_hist), "b"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    o1, _ = p1.communicate(timeout=30)
    o2, _ = p2.communicate(timeout=30)
    codes = sorted([p1.returncode, p2.returncode])
    assert codes == [0, 1]
    assert ("ok" in o1) != ("ok" in o2)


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


def test_approved_lab_queries_validation_and_threshold_differencing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Approved lab thresholds work via API & CLI; invalid/walking/diff attacks are blocked."""
    from tests.fixtures import write_csv_folder

    # Build a synthetic dataset with:
    # - 12 patients HbA1c = 7.5 (> 7.0, > 6.5, > 5.7)
    # - 10 patients HbA1c = 6.8 (> 6.5, > 5.7, not > 7.0)  [diff 7.0 vs 6.5 is 10 -> allowed!]
    # - 3  patients HbA1c = 5.9 (> 5.7, not > 6.5)        [diff 6.5 vs 5.7 is 3  -> refused!]
    # - 20 control patients without HbA1c                 [total N = 45, complements >= 20]
    ds_dir = tmp_path / "lab_ds"
    patients = []
    observations = []
    for i in range(12):
        pid = f"LAB-HI-{i}"
        patients.append([pid, "1980-01-01", "", "", "", "", "Hi", f"LabHi{i}X", "1 Rd", "F"])
        observations.append(["2021-01-01", pid, "4548-4", "HbA1c", "7.5", "%", "numeric"])
    for i in range(10):
        pid = f"LAB-MID-{i}"
        patients.append([pid, "1981-01-01", "", "", "", "", "Mid", f"LabMid{i}X", "2 Rd", "M"])
        observations.append(["2021-01-01", pid, "4548-4", "HbA1c", "6.8", "%", "numeric"])
    for i in range(3):
        pid = f"LAB-LOW-{i}"
        patients.append([pid, "1982-01-01", "", "", "", "", "Low", f"LabLow{i}X", "3 Rd", "F"])
        observations.append(["2021-01-01", pid, "4548-4", "HbA1c", "5.9", "%", "numeric"])
    for i in range(20):
        pid = f"LAB-CTRL-{i}"
        patients.append([pid, "1975-01-01", "", "", "", "", "Ctrl", f"LabCtrl{i}X", "4 Rd", "M"])
    write_csv_folder(ds_dir, patients, [], [], observations)

    out_dir = tmp_path / "out"
    state_dir = tmp_path / "state"
    run_pipeline(ds_dir, out_dir=out_dir, key_file=state_dir / "hmac.key", history_dir=state_dir)
    db = out_dir / "clinical.duckdb"
    hist = tmp_path / "lab_hist"
    client = TestClient(create_app(db_path=db, history_dir=hist))

    # Approved HbA1c > 6.5 (%) via API
    r65 = client.post(
        "/count",
        json={"lab_code": "4548-4", "unit": "%", "comparison": ">", "threshold": 6.5},
    )
    assert r65.status_code == 200
    assert r65.json() == {"count": 22}

    # Approved HbA1c > 7.0 via CLI matches API (diff = 10 >= min_count)
    rc70 = query_cli_main(
        [
            "--db",
            str(db),
            "--history-dir",
            str(hist),
            "--lab",
            "4548-4",
            "--unit",
            "%",
            "--op",
            ">",
            "--threshold",
            "7.0",
        ]
    )
    assert rc70 == 0
    assert '"count": 12' in capsys.readouterr().out

    # Repeated identical query allowed
    r65_rep = client.post(
        "/count",
        json={"lab_code": "4548-4", "comparison": ">", "threshold": 6.5},
    )
    assert r65_rep.status_code == 200
    assert r65_rep.json() == {"count": 22}

    # Threshold differencing attack: > 5.7 (25) vs > 6.5 (22) differs by 3 -> refused!
    r57 = client.post(
        "/count",
        json={"lab_code": "4548-4", "comparison": ">", "threshold": 5.7},
    )
    assert r57.status_code == 403
    assert r57.json() == {"error": REFUSAL_MESSAGE}

    # Unapproved fine-grained threshold (6.3) & exact '=' refused under approved_templates
    for bad_payload in (
        {"lab_code": "4548-4", "comparison": ">", "threshold": 6.3},
        {"lab_code": "4548-4", "comparison": "=", "threshold": 6.5},
        {"lab_code": "99999-9", "comparison": ">", "threshold": 5.0},
    ):
        r = client.post("/count", json=bad_payload)
        assert r.status_code == 403
        assert r.json() == {"error": REFUSAL_MESSAGE}

    # Unsupported unit, invalid operator, non-finite & invalid numbers rejected cleanly (400)
    for invalid_kwargs in (
        {"lab_code": "4548-4", "unit": "mmol/mol", "comparison": ">", "threshold": 6.5},
        {"lab_code": "4548-4", "unit": "furlongs", "comparison": ">", "threshold": 6.5},
        {"lab_code": "4548-4", "comparison": "!=", "threshold": 6.5},
        {"lab_code": "4548-4", "comparison": ">", "threshold": "NaN"},
        {"lab_code": "4548-4", "comparison": ">", "threshold": "Infinity"},
        {"lab_code": "4548-4", "comparison": ">", "threshold": float("nan")},
        {"lab_code": "4548-4", "comparison": ">", "threshold": float("inf")},
        {"lab_code": "4548-4", "comparison": ">", "threshold": "not_a_number"},
        {"lab_code": "4548-4", "comparison": ">", "threshold": True},
    ):
        with pytest.raises(QueryValidationError):
            validate_cohort_query(**invalid_kwargs)
