"""Prepare and validate a staged real-Odoo dependency refresh."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import sys
from collections.abc import Mapping
from datetime import UTC, date, datetime
from pathlib import Path

from scripts.real_odoo_bootstrap import (
    _canonical_package,
    _parse_scanner_payload,
    _valid_advisory,
    _valid_exception_text,
    _valid_version,
)
from scripts.real_odoo_pins import E2E_PINS

SCHEMA = "odoo19-python-resolution-audit-v1"
SCANNER = "pip-audit 2.10.1"
PDF2_REQUIREMENT = (
    "PyPDF2==2.12.1 ; python_version > '3.10' and python_version < '3.13' # (Noble and below)"
)
PIN = re.compile(r"\A([A-Za-z0-9][A-Za-z0-9_.-]*)==([A-Za-z0-9][A-Za-z0-9.!+_-]*)\Z")
LOCK_PIN = re.compile(r"\A([A-Za-z0-9][A-Za-z0-9_.-]*)==([^\s\\]+)")


class AuditRefreshError(ValueError):
    """Raised when staged bytes or scanner evidence cannot be safely accepted."""


def _read_pins(content: bytes, *, source: str) -> dict[str, str]:
    pins: dict[str, str] = {}
    try:
        lines = content.decode("utf-8").splitlines()
    except UnicodeError as error:
        raise AuditRefreshError(f"{source} is not valid UTF-8") from error
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        match = PIN.fullmatch(stripped)
        if match is None:
            raise AuditRefreshError(f"{source} contains a malformed pin")
        package = _canonical_package(match.group(1))
        version = match.group(2)
        if package is None or package in pins or not _valid_version(version):
            raise AuditRefreshError(f"{source} contains a duplicate or invalid pin")
        pins[package] = version
    return pins


def derive_effective_requirements(source_bytes: bytes, overrides_bytes: bytes) -> bytes:
    """Return the exact Python 3.12 source input, applying only the approved PDF switch."""
    overrides = _read_pins(overrides_bytes, source="reviewed overrides")
    try:
        lines = source_bytes.decode("utf-8").splitlines(keepends=True)
    except UnicodeError as error:
        raise AuditRefreshError("pinned Odoo requirements are not valid UTF-8") from error

    exact_pdf2 = [
        index for index, line in enumerate(lines) if line.rstrip("\r\n") == PDF2_REQUIREMENT
    ]
    if len(exact_pdf2) != 1:
        raise AuditRefreshError(
            "pinned requirements do not contain the exact Python 3.12 PyPDF2 input"
        )
    replacement = overrides.get("pypdf")
    if replacement is None:
        return source_bytes

    competing: list[str] = []
    for line in lines:
        match = LOCK_PIN.match(line.strip())
        if match is None:
            continue
        package = _canonical_package(match.group(1))
        if package not in {"pypdf", "pypdf2"}:
            continue
        if package == "pypdf" and "python_version >= '3.13'" in line:
            continue
        if line.rstrip("\r\n") != PDF2_REQUIREMENT:
            competing.append(line.rstrip("\r\n"))
    if competing:
        raise AuditRefreshError("pinned requirements contain competing effective PDF requirements")

    index = exact_pdf2[0]
    newline = (
        "\r\n" if lines[index].endswith("\r\n") else ("\n" if lines[index].endswith("\n") else "")
    )
    lines[index] = f"pypdf=={replacement}{newline}"
    return "".join(lines).encode("utf-8")


def _exception_fields(entry: object) -> tuple[str, str, list[str]]:
    if not isinstance(entry, Mapping):
        raise AuditRefreshError("existing exception entry is malformed")
    package = _canonical_package(entry.get("package"))
    version = entry.get("version")
    advisories = entry.get("advisories")
    if (
        package is None
        or not isinstance(version, str)
        or not _valid_version(version)
        or not isinstance(advisories, list)
        or not advisories
        or not all(_valid_advisory(item) for item in advisories)
        or len(set(advisories)) != len(advisories)
    ):
        raise AuditRefreshError("existing exception identity or advisory list is malformed")
    return package, version, list(advisories)


def _manifest_findings(
    entries: object,
) -> tuple[set[tuple[str, str, str]], list[dict[str, object]]]:
    if not isinstance(entries, list):
        raise AuditRefreshError("existing exceptions are malformed")
    findings: set[tuple[str, str, str]] = set()
    normalized: list[dict[str, object]] = []
    seen_packages: set[str] = set()
    for entry in entries:
        package, version, advisories = _exception_fields(entry)
        if package in seen_packages:
            raise AuditRefreshError("existing exceptions contain a duplicate package")
        seen_packages.add(package)
        item = copy.deepcopy(dict(entry))
        if not all(_valid_exception_text(item.get(key)) for key in ("rationale", "scope", "owner")):
            raise AuditRefreshError("existing exception metadata is malformed")
        expires = item.get("expires")
        if not isinstance(expires, str):
            raise AuditRefreshError("existing exception expiry is malformed")
        try:
            date.fromisoformat(expires)
        except ValueError as error:
            raise AuditRefreshError("existing exception expiry is malformed") from error
        normalized.append(item)
        findings.update((package, version, advisory) for advisory in advisories)
    return findings, normalized


def _complete_scan(
    scanner_payload: object, lock_bytes: bytes, scanner_exit_code: int
) -> tuple[set[tuple[str, str, str]], dict[str, str]]:
    findings = _parse_scanner_payload(scanner_payload)
    if findings is None:
        raise AuditRefreshError("pinned scanner returned an invalid or incomplete report schema")
    lock_versions = _read_lock_versions(lock_bytes, label="generated lock")
    inventory = _scan_inventory(scanner_payload)
    if inventory != lock_versions:
        missing = sorted(set(lock_versions) - set(inventory))
        extra = sorted(set(inventory) - set(lock_versions))
        drift = sorted(
            package
            for package in set(inventory) & set(lock_versions)
            if inventory[package] != lock_versions[package]
        )
        raise AuditRefreshError(
            "scanner inventory differs from lock: "
            f"missing_count={len(missing)};extra_count={len(extra)};version_drift_count={len(drift)}"
        )
    if scanner_exit_code not in (0, 1) or (scanner_exit_code == 0) != (not findings):
        raise AuditRefreshError("pinned scanner exit code is inconsistent with its findings")
    return findings, lock_versions


def _read_lock_versions(content: bytes, *, label: str) -> dict[str, str]:
    versions: dict[str, str] = {}
    try:
        lines = content.decode("utf-8").splitlines()
    except UnicodeError as error:
        raise AuditRefreshError(f"{label} is not valid UTF-8") from error
    for line in lines:
        match = LOCK_PIN.match(line)
        if match is None:
            continue
        package = _canonical_package(match.group(1))
        if package is None or package in versions:
            raise AuditRefreshError(f"{label} contains an invalid or duplicate package pin")
        versions[package] = match.group(2)
    return versions


def _scan_inventory(scanner_payload: object) -> dict[str, str]:
    dependencies = (
        scanner_payload.get("dependencies") if isinstance(scanner_payload, dict) else None
    )
    if not isinstance(dependencies, list):
        raise AuditRefreshError("pinned scanner dependency inventory is malformed")
    inventory: dict[str, str] = {}
    for dependency in dependencies:
        if not isinstance(dependency, dict):
            raise AuditRefreshError("pinned scanner dependency inventory is malformed")
        package = _canonical_package(dependency.get("name"))
        version = dependency.get("version")
        if (
            package is None
            or not isinstance(version, str)
            or not _valid_version(version)
            or package in inventory
        ):
            raise AuditRefreshError(
                "pinned scanner dependency inventory has duplicate or invalid entries"
            )
        inventory[package] = version
    return inventory


def _validate_seed(current: Mapping[str, object], seed_lock_bytes: bytes) -> dict[str, str]:
    if current.get("schema") != SCHEMA or current.get("scanner") != SCANNER:
        raise AuditRefreshError("current audit schema or scanner pin is unexpected")
    if (
        current.get("source_commit") != E2E_PINS.odoo_source_commit
        or current.get("python") != E2E_PINS.cpython
        or current.get("platform") != "x86_64-manylinux_2_17"
    ):
        raise AuditRefreshError("source, Python or target platform differs from the immutable pin")
    if current.get("lock_sha256") != hashlib.sha256(seed_lock_bytes).hexdigest():
        raise AuditRefreshError("seed lock does not match the current audit manifest")
    return _read_lock_versions(seed_lock_bytes, label="seed lock")


def _validate_seed_overrides(
    current: Mapping[str, object], seed_versions: Mapping[str, str]
) -> None:
    seed_overrides = current.get("reviewed_overrides")
    if not isinstance(seed_overrides, dict):
        raise AuditRefreshError("current reviewed override map is malformed")
    observed: set[str] = set()
    for package, version in seed_overrides.items():
        canonical_package = _canonical_package(package)
        if (
            canonical_package is None
            or canonical_package in observed
            or not _valid_version(version)
            or seed_versions.get(canonical_package) != version
        ):
            raise AuditRefreshError("current reviewed overrides do not match the seed lock")
        observed.add(canonical_package)


def _retained_entries(
    entries: list[dict[str, object]],
    actual: set[tuple[str, str, str]],
    lock_versions: Mapping[str, str],
    override_pins: Mapping[str, str],
    current_day: date,
) -> list[dict[str, object]]:
    remaining: list[dict[str, object]] = []
    for entry in entries:
        package, version, advisories = _exception_fields(entry)
        entry_findings = {(package, version, advisory) for advisory in advisories}
        observed = entry_findings & actual
        if observed == entry_findings:
            if date.fromisoformat(str(entry["expires"])) < current_day:
                raise AuditRefreshError(f"retained exception is expired: package={package}")
            if lock_versions.get(package) != version:
                raise AuditRefreshError(f"retained exception version drift: package={package}")
            remaining.append(entry)
        elif observed:
            raise AuditRefreshError(f"partial exception finding disappearance: package={package}")
        elif not _retirement_is_proved(package, version, lock_versions, override_pins, actual):
            raise AuditRefreshError(
                f"exception retirement lacks fixed-version evidence: package={package}"
            )
    return remaining


def _retirement_is_proved(
    package: str,
    old_version: str,
    lock_versions: Mapping[str, str],
    override_pins: Mapping[str, str],
    findings: set[tuple[str, str, str]],
) -> bool:
    if any(item[0] == package and item[1] == old_version for item in findings):
        return False
    if package == "pypdf2":
        return (
            "pypdf2" not in lock_versions
            and lock_versions.get("pypdf") is not None
            and override_pins.get("pypdf") == lock_versions.get("pypdf")
        )
    new_version = lock_versions.get(package)
    return (
        new_version is not None
        and new_version != old_version
        and override_pins.get(package) == new_version
    )


def updated_manifest(
    current: Mapping[str, object],
    lock_bytes: bytes,
    scanner_payload: object,
    *,
    scanner_exit_code: int,
    overrides_bytes: bytes,
    seed_lock_bytes: bytes,
    today: date | None = None,
) -> tuple[dict[str, object], set[tuple[str, str, str]]]:
    """Validate complete staged evidence and update only proven fixed entries."""
    seed_versions = _validate_seed(current, seed_lock_bytes)
    actual, lock_versions = _complete_scan(scanner_payload, lock_bytes, scanner_exit_code)
    override_pins = _read_pins(overrides_bytes, source="reviewed overrides")
    if "pypdf" in override_pins and "pypdf2" in lock_versions:
        raise AuditRefreshError(
            "active pypdf substitution requires PyPDF2 to be absent from the generated lock"
        )
    if any(lock_versions.get(package) != version for package, version in override_pins.items()):
        raise AuditRefreshError("generated lock does not contain every reviewed override")
    expected, entries = _manifest_findings(current.get("exceptions"))
    _validate_seed_overrides(current, seed_versions)
    for entry in entries:
        package, version, _advisories = _exception_fields(entry)
        if seed_versions.get(package) != version:
            raise AuditRefreshError(f"seed exception does not match seed lock: package={package}")

    unexpected = sorted(actual - expected)
    if unexpected:
        raise AuditRefreshError(
            f"scanner has unapproved findings: count={len(unexpected)};sample={unexpected[:64]}"
        )
    current_day = today or datetime.now(UTC).date()
    remaining = _retained_entries(entries, actual, lock_versions, override_pins, current_day)

    retained_findings: set[tuple[str, str, str]] = set()
    for entry in remaining:
        package, version, advisories = _exception_fields(entry)
        retained_findings.update((package, version, advisory) for advisory in advisories)
    if actual != retained_findings:
        raise AuditRefreshError("scanner findings do not exactly match retained exceptions")

    result = copy.deepcopy(dict(current))
    existing_overrides = result.get("reviewed_overrides")
    if not isinstance(existing_overrides, dict):
        raise AuditRefreshError("current reviewed override map is malformed")
    merged_overrides = copy.deepcopy(existing_overrides)
    for package, version in override_pins.items():
        merged_overrides[package] = version
    result["reviewed_overrides"] = merged_overrides
    result["lock_sha256"] = hashlib.sha256(lock_bytes).hexdigest()
    result["exceptions"] = remaining
    return result, actual


def _execute(args: argparse.Namespace) -> int:
    if args.source_requirements is not None:
        if args.effective_requirements is None:
            raise AuditRefreshError("effective requirements output path is required")
        effective = derive_effective_requirements(
            args.source_requirements.read_bytes(), args.overrides.read_bytes()
        )
        args.effective_requirements.parent.mkdir(parents=True, exist_ok=True)
        args.effective_requirements.write_bytes(effective)
        print(f"effective_requirements_sha256={hashlib.sha256(effective).hexdigest()}")
        if args.prepare_only:
            return 0
    required = (args.seed_lock, args.lock, args.scanner_report, args.scanner_exit_code, args.output)
    if any(value is None for value in required):
        raise AuditRefreshError(
            "staged lock, scanner report, exit code, seed lock and output are required"
        )
    current = json.loads(args.manifest.read_text(encoding="utf-8"))
    if not isinstance(current, dict):
        raise AuditRefreshError("current audit manifest is malformed")
    lock_bytes = args.lock.read_bytes()
    payload = json.loads(args.scanner_report.read_text(encoding="utf-8"))
    manifest, findings = updated_manifest(
        current,
        lock_bytes,
        payload,
        scanner_exit_code=args.scanner_exit_code,
        overrides_bytes=args.overrides.read_bytes(),
        seed_lock_bytes=args.seed_lock.read_bytes(),
    )
    args.output.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"candidate_gate=passed;finding_count={len(findings)}")
    print(f"lock_sha256={manifest['lock_sha256']}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-requirements", type=Path)
    parser.add_argument("--overrides", required=True, type=Path)
    parser.add_argument("--effective-requirements", type=Path)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--seed-lock", type=Path)
    parser.add_argument("--lock", type=Path)
    parser.add_argument("--scanner-report", type=Path)
    parser.add_argument("--scanner-exit-code", type=int)
    parser.add_argument(
        "--manifest",
        type=Path,
        default=Path("tests/fixtures/real_odoo/odoo19-linux-amd64-py3.12.audit.json"),
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        result = _execute(args)
    except (AuditRefreshError, OSError, UnicodeError, json.JSONDecodeError) as error:
        print(f"candidate_gate=blocked;reason={error}", file=sys.stderr)
        return 1
    return result


if __name__ == "__main__":
    raise SystemExit(main())
