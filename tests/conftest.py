"""Shared pytest fixtures for the Mini Clinical Data Platform test suite."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.fixtures import generate_fake_dataset


@pytest.fixture()
def fake_data_dir(tmp_path: Path) -> Path:
    """Create a fresh synthetic clinical dataset with 55 patients and edge cases."""
    data_dir = tmp_path / "synthetic_data"
    generate_fake_dataset(data_dir, seed=42)
    return data_dir


@pytest.fixture()
def alt_fake_data_dir(tmp_path: Path) -> Path:
    """Create a second distinct synthetic dataset for cross-folder verification."""
    data_dir = tmp_path / "alt_synthetic_data"
    generate_fake_dataset(data_dir, seed=99, extra_patients=10)
    return data_dir
