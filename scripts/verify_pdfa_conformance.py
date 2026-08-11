"""Verify one PDF against the PDF/A-2b profile with the veraPDF CLI.

The verifier never downloads or installs veraPDF. Configure the executable
with ``--verapdf`` or ``VERAPDF_CMD``, or make ``verapdf`` available on PATH.
Every result is emitted as one JSON object on stdout.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Sequence

EXIT_COMPLIANT = 0
EXIT_NON_COMPLIANT = 1
EXIT_ERROR = 2
SUPPORTED_PROFILE = "2b"
VERAPDF_ENV_VAR = "VERAPDF_CMD"
VERAPDF_TIMEOUT_SECONDS = 120
MAX_REPORT_CHARACTERS = 10_000_000


class ReportError(ValueError):
    """Raised when veraPDF output is not a usable single-document report."""


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Check a PDF for formal PDF/A-2b conformance with veraPDF."
    )
    parser.add_argument("pdf", type=Path, help="PDF file to validate")
    parser.add_argument(
        "--profile",
        choices=(SUPPORTED_PROFILE,),
        default=SUPPORTED_PROFILE,
        help="Expected PDF/A profile (default: 2b)",
    )
    parser.add_argument(
        "--verapdf",
        help=(
            "veraPDF executable path or command name. "
            f"Overrides {VERAPDF_ENV_VAR} and PATH discovery."
        ),
    )
    return parser


def _emit(
    *,
    ok: bool,
    status: str,
    profile: str,
    pdf: Path,
    message: str,
    **details: Any,
) -> None:
    payload = {
        "schema_version": 1,
        "ok": ok,
        "status": status,
        "profile": profile,
        "pdf": str(pdf),
        "message": message,
        **details,
    }
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))


def _find_verapdf(explicit: str | None) -> str | None:
    if explicit:
        return explicit

    configured = os.environ.get(VERAPDF_ENV_VAR)
    if configured:
        return configured

    return shutil.which("verapdf") or shutil.which("verapdf.bat")


def _command_prefix(verapdf: str) -> list[str]:
    path = Path(verapdf)
    if path.suffix.casefold() not in {".bat", ".cmd"}:
        return [verapdf]

    java = shutil.which("java")
    cli_jars = sorted((path.resolve().parent / "bin").glob("cli-*.jar"))
    if java is None:
        raise ReportError("Java was not found for the veraPDF Windows launcher.")
    if len(cli_jars) != 1:
        raise ReportError(
            "The veraPDF Windows launcher must have exactly one bin/cli-*.jar."
        )
    return [java, "-jar", str(cli_jars[0])]


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _optional_int(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _parse_report(output: str, expected_profile: str) -> dict[str, Any]:
    if not output.strip():
        raise ReportError("veraPDF produced an empty report")

    try:
        root = ET.fromstring(output)
    except ET.ParseError as exc:
        raise ReportError(f"veraPDF output is not valid XML: {exc}") from exc

    validation_reports = [
        element
        for element in root.iter()
        if _local_name(element.tag) == "validationReport"
    ]
    if len(validation_reports) != 1:
        raise ReportError(
            "veraPDF report must contain exactly one validationReport "
            f"(found {len(validation_reports)})"
        )

    report = validation_reports[0]
    profile_name = report.get("profileName")
    expected_name = f"PDF/A-{expected_profile}"
    if not profile_name or expected_name.casefold() not in profile_name.casefold():
        raise ReportError(
            f"veraPDF report does not identify the requested {expected_name} profile"
        )

    compliance_value = report.get("isCompliant")
    if compliance_value is None:
        raise ReportError("veraPDF validationReport has no isCompliant attribute")

    normalized = compliance_value.strip().casefold()
    if normalized not in {"true", "false"}:
        raise ReportError(
            "veraPDF validationReport has an invalid isCompliant value: "
            f"{compliance_value!r}"
        )

    details = next(
        (element for element in report if _local_name(element.tag) == "details"),
        None,
    )
    result: dict[str, Any] = {
        "compliant": normalized == "true",
        "report_profile": profile_name,
        "statement": report.get("statement"),
    }
    if details is not None:
        for source_name, output_name in (
            ("passedRules", "passed_rules"),
            ("failedRules", "failed_rules"),
            ("passedChecks", "passed_checks"),
            ("failedChecks", "failed_checks"),
        ):
            value = _optional_int(details.get(source_name))
            if value is not None:
                result[output_name] = value
    return result


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    pdf = args.pdf.resolve()

    if not pdf.is_file():
        _emit(
            ok=False,
            status="input_error",
            profile=args.profile,
            pdf=pdf,
            message="Input PDF does not exist or is not a file.",
        )
        return EXIT_ERROR
    if pdf.suffix.casefold() != ".pdf":
        _emit(
            ok=False,
            status="input_error",
            profile=args.profile,
            pdf=pdf,
            message="Input file must have a .pdf extension.",
        )
        return EXIT_ERROR

    verapdf = _find_verapdf(args.verapdf)
    if verapdf is None:
        _emit(
            ok=False,
            status="tool_missing",
            profile=args.profile,
            pdf=pdf,
            message=(
                "veraPDF was not found. Use --verapdf, set "
                f"{VERAPDF_ENV_VAR}, or add it to PATH."
            ),
        )
        return EXIT_ERROR

    try:
        command = [
            *_command_prefix(verapdf),
            "-f",
            args.profile,
            "--maxfailures",
            "1000",
            "--maxfailuresdisplayed",
            "20",
            str(pdf),
        ]
    except ReportError as exc:
        _emit(
            ok=False,
            status="tool_error",
            profile=args.profile,
            pdf=pdf,
            message=str(exc),
        )
        return EXIT_ERROR
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            shell=False,
            timeout=VERAPDF_TIMEOUT_SECONDS,
        )
    except FileNotFoundError:
        _emit(
            ok=False,
            status="tool_missing",
            profile=args.profile,
            pdf=pdf,
            message=f"veraPDF executable was not found: {verapdf}",
        )
        return EXIT_ERROR
    except OSError as exc:
        _emit(
            ok=False,
            status="tool_error",
            profile=args.profile,
            pdf=pdf,
            message=f"veraPDF could not be started: {exc}",
        )
        return EXIT_ERROR
    except subprocess.TimeoutExpired:
        _emit(
            ok=False,
            status="tool_error",
            profile=args.profile,
            pdf=pdf,
            message=f"veraPDF exceeded the {VERAPDF_TIMEOUT_SECONDS}-second timeout.",
        )
        return EXIT_ERROR

    if len(completed.stdout) > MAX_REPORT_CHARACTERS:
        _emit(
            ok=False,
            status="invalid_report",
            profile=args.profile,
            pdf=pdf,
            message="veraPDF report exceeded the configured size limit.",
        )
        return EXIT_ERROR

    if completed.returncode not in {EXIT_COMPLIANT, EXIT_NON_COMPLIANT}:
        _emit(
            ok=False,
            status="tool_error",
            profile=args.profile,
            pdf=pdf,
            message="veraPDF exited unsuccessfully.",
            tool_returncode=completed.returncode,
            tool_stderr=completed.stderr.strip() or None,
        )
        return EXIT_ERROR

    try:
        report = _parse_report(completed.stdout, args.profile)
    except ReportError as exc:
        _emit(
            ok=False,
            status="invalid_report",
            profile=args.profile,
            pdf=pdf,
            message=str(exc),
            tool_stderr=completed.stderr.strip() or None,
        )
        return EXIT_ERROR

    compliant = report.pop("compliant")
    if compliant != (completed.returncode == EXIT_COMPLIANT):
        _emit(
            ok=False,
            status="invalid_report",
            profile=args.profile,
            pdf=pdf,
            message="veraPDF exit code and XML compliance result disagree.",
            tool_returncode=completed.returncode,
        )
        return EXIT_ERROR
    if compliant:
        _emit(
            ok=True,
            status="compliant",
            profile=args.profile,
            pdf=pdf,
            message="PDF conforms to PDF/A-2b.",
            **report,
        )
        return EXIT_COMPLIANT

    _emit(
        ok=False,
        status="non_compliant",
        profile=args.profile,
        pdf=pdf,
        message="PDF does not conform to PDF/A-2b.",
        **report,
    )
    return EXIT_NON_COMPLIANT


if __name__ == "__main__":
    sys.exit(main())
