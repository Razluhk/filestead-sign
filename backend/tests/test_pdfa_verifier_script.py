from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path
from types import ModuleType

import pytest


@pytest.fixture(scope="module")
def verifier() -> ModuleType:
    script_path = Path(__file__).parents[2] / "scripts" / "verify_pdfa_conformance.py"
    spec = importlib.util.spec_from_file_location("verify_pdfa_conformance", script_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def sample_pdf(tmp_path: Path) -> Path:
    pdf = tmp_path / "sample.pdf"
    pdf.write_bytes(b"%PDF-1.7\n%%EOF\n")
    return pdf


def _report(*, compliant: bool) -> str:
    value = str(compliant).lower()
    failed = "0" if compliant else "2"
    return f"""<?xml version="1.0" encoding="utf-8"?>
<report xmlns="http://www.verapdf.org/MachineReadableReport">
  <jobs>
    <job>
      <validationReport
          profileName="PDF/A-2b validation profile"
          statement="Synthetic test report."
          isCompliant="{value}">
        <details passedRules="100" failedRules="{failed}"
                 passedChecks="500" failedChecks="{failed}" />
      </validationReport>
    </job>
  </jobs>
</report>
"""


def _json_output(capsys: pytest.CaptureFixture[str]) -> dict[str, object]:
    captured = capsys.readouterr()
    assert captured.err == ""
    return json.loads(captured.out)


def test_compliant_report_returns_success_and_uses_safe_argument_list(
    verifier: ModuleType,
    sample_pdf: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    calls: list[tuple[list[str], dict[str, object]]] = []

    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, _report(compliant=True), "")

    monkeypatch.setattr(verifier.subprocess, "run", fake_run)

    exit_code = verifier.main(
        [str(sample_pdf), "--profile", "2b", "--verapdf", "C:\\Tools\\verapdf.exe"]
    )

    result = _json_output(capsys)
    assert exit_code == verifier.EXIT_COMPLIANT
    assert result["ok"] is True
    assert result["status"] == "compliant"
    assert result["profile"] == "2b"
    assert calls[0][0] == [
        "C:\\Tools\\verapdf.exe",
        "-f",
        "2b",
        "--maxfailures",
        "1000",
        "--maxfailuresdisplayed",
        "20",
        str(sample_pdf.resolve()),
    ]
    assert calls[0][1]["shell"] is False
    assert calls[0][1]["check"] is False
    assert calls[0][1]["timeout"] == 120


def test_non_compliant_report_returns_distinct_exit_code_and_uses_environment_command(
    verifier: ModuleType,
    sample_pdf: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    observed_command: list[str] = []

    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        del kwargs
        observed_command.extend(command)
        return subprocess.CompletedProcess(command, 1, _report(compliant=False), "")

    monkeypatch.setenv("VERAPDF_CMD", "verapdf-from-environment")
    monkeypatch.setattr(verifier.subprocess, "run", fake_run)

    exit_code = verifier.main([str(sample_pdf)])

    result = _json_output(capsys)
    assert exit_code == verifier.EXIT_NON_COMPLIANT
    assert result["ok"] is False
    assert result["status"] == "non_compliant"
    assert result["failed_rules"] == 2
    assert result["failed_checks"] == 2
    assert observed_command[:3] == ["verapdf-from-environment", "-f", "2b"]


def test_missing_verapdf_is_reported_without_traceback(
    verifier: ModuleType,
    sample_pdf: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        del command, kwargs
        raise FileNotFoundError

    monkeypatch.setattr(verifier.subprocess, "run", fake_run)

    exit_code = verifier.main([str(sample_pdf), "--verapdf", "missing-verapdf"])

    result = _json_output(capsys)
    assert exit_code == verifier.EXIT_ERROR
    assert result["ok"] is False
    assert result["status"] == "tool_missing"
    assert "missing-verapdf" in result["message"]


def test_malformed_verapdf_output_fails_closed(
    verifier: ModuleType,
    sample_pdf: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        del kwargs
        return subprocess.CompletedProcess(command, 0, "not an XML report", "warning")

    monkeypatch.setattr(verifier.subprocess, "run", fake_run)

    exit_code = verifier.main([str(sample_pdf), "--verapdf", "verapdf"])

    result = _json_output(capsys)
    assert exit_code == verifier.EXIT_ERROR
    assert result["ok"] is False
    assert result["status"] == "invalid_report"
    assert result["tool_stderr"] == "warning"


def test_nonzero_verapdf_exit_is_a_tool_error(
    verifier: ModuleType,
    sample_pdf: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        del kwargs
        return subprocess.CompletedProcess(command, 3, "", "Java runtime failed")

    monkeypatch.setattr(verifier.subprocess, "run", fake_run)

    exit_code = verifier.main([str(sample_pdf), "--verapdf", "verapdf"])

    result = _json_output(capsys)
    assert exit_code == verifier.EXIT_ERROR
    assert result["status"] == "tool_error"
    assert result["tool_returncode"] == 3
    assert result["tool_stderr"] == "Java runtime failed"


def test_exit_code_and_xml_disagreement_fails_closed(
    verifier: ModuleType,
    sample_pdf: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        del kwargs
        return subprocess.CompletedProcess(command, 1, _report(compliant=True), "")

    monkeypatch.setattr(verifier.subprocess, "run", fake_run)

    exit_code = verifier.main([str(sample_pdf), "--verapdf", "verapdf"])

    result = _json_output(capsys)
    assert exit_code == verifier.EXIT_ERROR
    assert result["status"] == "invalid_report"
    assert result["tool_returncode"] == 1


def test_windows_batch_launcher_is_replaced_with_direct_java_jar_command(
    verifier: ModuleType,
    sample_pdf: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    install = tmp_path / "veraPDF"
    launcher = install / "verapdf.bat"
    cli_jar = install / "bin" / "cli-1.30.2.jar"
    cli_jar.parent.mkdir(parents=True)
    launcher.write_text("@echo off", encoding="utf-8")
    cli_jar.write_bytes(b"synthetic test jar")
    calls: list[list[str]] = []

    def fake_which(command: str) -> str | None:
        return "C:\\Java\\bin\\java.exe" if command == "java" else None

    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        del kwargs
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, _report(compliant=True), "")

    monkeypatch.setattr(verifier.shutil, "which", fake_which)
    monkeypatch.setattr(verifier.subprocess, "run", fake_run)

    exit_code = verifier.main([str(sample_pdf), "--verapdf", str(launcher)])

    result = _json_output(capsys)
    assert exit_code == verifier.EXIT_COMPLIANT
    assert result["status"] == "compliant"
    assert calls[0][:3] == ["C:\\Java\\bin\\java.exe", "-jar", str(cli_jar)]
    assert str(launcher) not in calls[0]


def test_timeout_is_reported_as_tool_error(
    verifier: ModuleType,
    sample_pdf: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        del kwargs
        raise subprocess.TimeoutExpired(command, verifier.VERAPDF_TIMEOUT_SECONDS)

    monkeypatch.setattr(verifier.subprocess, "run", fake_run)

    exit_code = verifier.main([str(sample_pdf), "--verapdf", "verapdf"])

    result = _json_output(capsys)
    assert exit_code == verifier.EXIT_ERROR
    assert result["status"] == "tool_error"
    assert "timeout" in result["message"]


def test_oversized_report_fails_closed(
    verifier: ModuleType,
    sample_pdf: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        del kwargs
        output = "x" * (verifier.MAX_REPORT_CHARACTERS + 1)
        return subprocess.CompletedProcess(command, 0, output, "")

    monkeypatch.setattr(verifier.subprocess, "run", fake_run)

    exit_code = verifier.main([str(sample_pdf), "--verapdf", "verapdf"])

    result = _json_output(capsys)
    assert exit_code == verifier.EXIT_ERROR
    assert result["status"] == "invalid_report"
    assert "size limit" in result["message"]
