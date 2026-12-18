"""Ensure clean installs include modules imported by the desktop entry point."""

from pathlib import Path


def test_gui_runtime_dependencies_are_declared():
    requirements = (Path(__file__).resolve().parents[1] / "requirements.txt").read_text(
        encoding="utf-8"
    ).lower()
    assert "matplotlib" in requirements
    assert "pillow" in requirements
    assert "qrcode" in requirements
