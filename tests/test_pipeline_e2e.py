"""End-to-end tests for run.py: publishing, certificate, leak scanner, and failure cleanup."""

from __future__ import annotations

import csv
import json
import tempfile
from pathlib import Path

import pytest

from pipeline.verify import format_patient_count
from run import PipelineFailureError, run_pipeline
from run import main as run_cli_main
from tests.fixtures import write_csv_folder


def test_full_run_publishes_certificate_and_clean_log(fake_data_dir: Path, tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    state_dir = tmp_path / "state"
    key_file = state_dir / "hmac.key"

    summary = run_pipeline(
        fake_data_dir, out_dir=out_dir, key_file=key_file, history_dir=state_dir
    )
    assert summary["status"] == "published"
    assert summary["verification"] == "MATCH"
    assert summary["leak_scan"] == "PASS"
    assert summary["research_count"] == "23"
    assert summary["research_query_recorded"] is True

    # Guard history exists inside state_dir (outside out/) with the dataset hash recorded.
    hist_files = list(state_dir.glob("history_*.json"))
    assert len(hist_files) == 1
    hist_data = json.loads(hist_files[0].read_text(encoding="utf-8"))
    assert len(hist_data["queries"]) == 1

    # Rejection log has strictly 3 columns: file, row_number, rule
    with (out_dir / "rejection_log.csv").open("r", encoding="utf-8", newline="") as fh:
        header = next(csv.reader(fh))
    assert header == ["file", "row_number", "rule"]

    # Certificate exists and records expected sections
    cert = json.loads((out_dir / "certificate.json").read_text(encoding="utf-8"))
    assert cert["all_reconciled"] is True
    assert cert["verification"]["status"] == "MATCH"
    assert cert["leak_scan"]["status"] == "PASS"
    assert cert["input_file_hashes"]
    assert cert["output_file_hashes"]
    assert cert["certificate_hmac_sha256"]
    assert any(a["name"] == "three_query_pairwise_bypass" for a in cert["attack_results"])
    assert (out_dir / "certificate.md").is_file()

    # Tamper-evident certificate signature verification passes, then detects tampering.
    from pipeline.certificate import verify_certificate_signature

    cert_json = out_dir / "certificate.json"
    assert verify_certificate_signature(cert_json, key_file) is True
    tampered = json.loads(cert_json.read_text(encoding="utf-8"))
    tampered["verification"]["sql_count"] = "999"
    cert_json.write_text(json.dumps(tampered), encoding="utf-8")
    assert verify_certificate_signature(cert_json, key_file) is False


def test_run_records_research_query_blocking_diff_attack(
    fake_data_dir: Path, tmp_path: Path
) -> None:
    from config import REFUSAL_MESSAGE
    from pipeline.guard import QueryGuard, QueryRefusedError, validate_cohort_query

    out_dir = tmp_path / "out"
    state_dir = tmp_path / "state"
    run_pipeline(
        fake_data_dir,
        out_dir=out_dir,
        key_file=state_dir / "hmac.key",
        history_dir=state_dir,
    )

    # Tightening threshold from > 5.7 to > 5.8 drops 1 patient (23 -> 22): must be refused!
    guard = QueryGuard(history_dir=state_dir)
    followup = validate_cohort_query(
        diagnosis_code="44054006",
        drug="metformin",
        min_age_at_first_start=18,
        lab_code="4548-4",
        comparison=">",
        threshold=5.8,
        later_than_first_drug_start=True,
    )
    with pytest.raises(QueryRefusedError, match=REFUSAL_MESSAGE):
        guard.run_guarded_query(out_dir / "clinical.duckdb", followup)


def test_utf8_bom_csv_files_and_copy_quoting(tmp_path: Path) -> None:
    from pipeline.profile import profile_dataset

    bom_dir = tmp_path / "bom_data"
    write_csv_folder(
        bom_dir,
        patients=[["P1", "1980-01-01", "", "", "", "", "Jane", "BomSurnameQ", "12 Main St", "F"]],
        conditions=[["2020-01-01", "", "P1", "44054006", "Diabetes"]],
        medications=[["2020-02-01", "", "P1", "1", "metformin 500 mg"]],
        observations=[
            ["2020-03-01", "P1", "4548-4", "HbA1c", "6.8", "%", "numeric"],
            ["2020-03-02", "P1", "5792-7", "Note", 'Pos, "high"', "", "text"],
        ],
    )
    # Re-encode all 4 CSVs with UTF-8 BOM.
    for csv_path in bom_dir.glob("*.csv"):
        text = csv_path.read_text(encoding="utf-8")
        csv_path.write_text(text, encoding="utf-8-sig")

    prof = profile_dataset(bom_dir)
    assert "Id" in prof["files"]["patients.csv"]["columns"]

    out_dir = tmp_path / "out_bom"
    state_dir = tmp_path / "state_bom"
    summary = run_pipeline(
        bom_dir, out_dir=out_dir, key_file=state_dir / "hmac.key", history_dir=state_dir
    )
    assert summary["status"] == "published"
    assert summary["verification"] == "MATCH"
    assert summary["research_count"] == "suppressed"
    assert summary["research_query_recorded"] is False


def test_no_shift_cli_option_removed(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as exc:
        run_cli_main(["--data", str(tmp_path), "--no-shift"])
    assert exc.value.code != 0


def test_planted_fullname_and_surname_fail_and_do_not_publish(
    fake_data_dir: Path, tmp_path: Path
) -> None:
    for mode in ("full_names", "surnames"):
        out_dir = tmp_path / f"out_{mode}"
        state_dir = tmp_path / f"state_{mode}"

        def _inject(stage_dir: Path, pii_values: dict[str, set[str]], _m: str = mode) -> None:
            leaked = sorted(pii_values[_m])[0]
            cert_md = stage_dir / "certificate.md"
            cert_md.write_text(cert_md.read_text(encoding="utf-8") + f"\nNote: {leaked}\n", "utf-8")

        before_tmp = set(Path(tempfile.gettempdir()).glob("clinical_stage_*"))
        with pytest.raises(PipelineFailureError, match="Leak scan failed"):
            run_pipeline(
                fake_data_dir,
                out_dir=out_dir,
                key_file=state_dir / "hmac.key",
                history_dir=state_dir,
                extra_leak_injector=_inject,
            )
        after_tmp = set(Path(tempfile.gettempdir()).glob("clinical_stage_*"))
        assert not out_dir.exists()
        assert after_tmp == before_tmp  # No leftover staged data!


def test_missing_file_exits_nonzero_with_no_new_dataset(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad_dir = tmp_path / "bad_data"
    write_csv_folder(bad_dir, [], [], [], [])
    (bad_dir / "medications.csv").unlink()
    out_dir = tmp_path / "out_bad"

    rc = run_cli_main(["--data", str(bad_dir), "--out", str(out_dir)])
    assert rc != 0
    assert "medications.csv" in capsys.readouterr().err
    assert not out_dir.exists()


def test_small_research_count_is_suppressed(tmp_path: Path) -> None:
    assert format_patient_count(0) == "suppressed"
    assert format_patient_count(9) == "suppressed"
    assert format_patient_count(10) == "10"

    small_dir = tmp_path / "small_ds"
    write_csv_folder(
        small_dir,
        patients=[["P1", "1980-01-01", "", "", "", "", "Jane", "UniqueSurnameZ", "12 Main", "F"]],
        conditions=[["2020-01-01", "", "P1", "44054006", "Diabetes"]],
        medications=[["2020-02-01", "", "P1", "1", "metformin 500 mg"]],
        observations=[["2020-03-01", "P1", "4548-4", "HbA1c", "6.8", "%", "numeric"]],
    )
    out_dir = tmp_path / "out_small"
    state_dir = tmp_path / "state_small"
    summary = run_pipeline(
        small_dir, out_dir=out_dir, key_file=state_dir / "hmac.key", history_dir=state_dir
    )
    assert summary["research_count"] == "suppressed"
    cert_md = (out_dir / "certificate.md").read_text(encoding="utf-8")
    assert "SQL: `suppressed`" in cert_md
    assert "CSV: `suppressed`" in cert_md


def test_second_distinct_fake_folder_runs_cleanly(alt_fake_data_dir: Path, tmp_path: Path) -> None:
    out_dir = tmp_path / "out_alt"
    state_dir = tmp_path / "state_alt"
    summary = run_pipeline(
        alt_fake_data_dir,
        out_dir=out_dir,
        key_file=state_dir / "k.key",
        history_dir=state_dir,
    )
    assert summary["status"] == "published"
    assert summary["verification"] == "MATCH"
    assert summary["research_count"] == "33"  # 23 + 10 extra patients
