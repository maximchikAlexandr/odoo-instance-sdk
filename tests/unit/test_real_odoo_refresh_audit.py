from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from scripts import real_odoo_bootstrap as bootstrap
from scripts.real_odoo_bootstrap import _locked_package_versions
from scripts.real_odoo_pins import E2E_PINS
from scripts.real_odoo_refresh_audit import (
    AuditRefreshError,
    derive_effective_requirements,
    updated_manifest,
)

AUDIT_PATH = Path("tests/fixtures/real_odoo/odoo19-linux-amd64-py3.12.audit.json")
LOCK_PATH = Path("tests/fixtures/real_odoo/odoo19-linux-amd64-py3.12.lock")
OVERRIDES_PATH = Path("tests/fixtures/real_odoo/odoo19-linux-amd64-py3.12.overrides.txt")
PDF2_LINE = (
    b"PyPDF2==2.12.1 ; python_version > '3.10' and python_version < '3.13' # (Noble and below)\n"
)


def _current() -> dict[str, object]:
    return json.loads(AUDIT_PATH.read_text(encoding="utf-8"))


def _candidate() -> tuple[bytes, bytes]:
    lock = LOCK_PATH.read_bytes()
    replacements = {
        b"cryptography==46.0.7": b"cryptography==50.0.0",
        b"requests==2.32.5": b"requests==2.33.0",
        b"pypdf2==2.12.1": b"pypdf==6.5.0",
    }
    for old, new in replacements.items():
        assert lock.count(old) == 1
        lock = lock.replace(old, new)
    overrides = OVERRIDES_PATH.read_bytes() + b"pypdf==6.5.0\n"
    overrides = overrides.replace(b"cryptography==46.0.7", b"cryptography==50.0.0")
    overrides = overrides.replace(b"requests==2.32.5", b"requests==2.33.0")
    return lock, overrides


def _payload(lock: bytes, findings: set[tuple[str, str, str]]) -> dict[str, object]:
    versions = _locked_package_versions(lock)
    vulnerabilities: dict[str, list[dict[str, object]]] = {}
    for package, version, advisory in findings:
        assert versions[package] == version
        vulnerabilities.setdefault(package, []).append({"id": advisory, "fix_versions": []})
    return {
        "dependencies": [
            {
                "name": package,
                "version": version,
                "vulns": vulnerabilities.get(package, []),
            }
            for package, version in sorted(versions.items())
        ],
        "fixes": [],
    }


def _refresh(
    current: dict[str, object],
    lock: bytes,
    overrides: bytes,
    findings: set[tuple[str, str, str]],
    *,
    exit_code: int | None = None,
) -> dict[str, object]:
    manifest, _ = updated_manifest(
        current,
        lock,
        _payload(lock, findings),
        scanner_exit_code=(1 if findings else 0) if exit_code is None else exit_code,
        overrides_bytes=overrides,
        seed_lock_bytes=LOCK_PATH.read_bytes(),
    )
    return manifest


def test_effective_requirements_preserve_a1_and_derive_only_the_pdf_line() -> None:
    source = b"# exact pinned source\n" + PDF2_LINE + b"PyPDF==5.4.0 ; python_version >= '3.13'\n"
    original_overrides = OVERRIDES_PATH.read_bytes()
    assert derive_effective_requirements(source, original_overrides) == source

    derived = derive_effective_requirements(source, original_overrides + b"pypdf==6.5.0\n")
    assert derived == source.replace(PDF2_LINE, b"pypdf==6.5.0\n")
    assert b"PyPDF==5.4.0 ; python_version >= '3.13'\n" in derived


@pytest.mark.parametrize(
    ("source", "overrides", "message"),
    [
        (b"requests==2.33.0\n", b"pypdf==6.5.0\n", "exact Python 3.12 PyPDF2 input"),
        (
            PDF2_LINE + PDF2_LINE,
            b"pypdf==6.5.0\n",
            "exact Python 3.12 PyPDF2 input",
        ),
        (
            PDF2_LINE + b"pypdf==5.4.0\n",
            b"pypdf==6.5.0\n",
            "competing effective PDF requirements",
        ),
        (PDF2_LINE, b"pypdf==6.5.0\npypdf==6.5.1\n", "duplicate or invalid pin"),
    ],
)
def test_effective_requirements_reject_drift_and_competing_pdf_inputs(
    source: bytes, overrides: bytes, message: str
) -> None:
    with pytest.raises(AuditRefreshError, match=message):
        derive_effective_requirements(source, overrides)


def test_refresh_retires_only_fixed_entries_after_complete_clean_scan() -> None:
    lock, overrides = _candidate()
    current = _current()
    manifest = _refresh(current, lock, overrides, set())

    assert manifest["exceptions"] == []
    pins = manifest["reviewed_overrides"]
    assert pins["pypdf"] == "6.5.0"
    assert pins["cryptography"] == "50.0.0"
    assert pins["requests"] == "2.33.0"
    assert manifest["lock_sha256"] == hashlib.sha256(lock).hexdigest()


def test_refresh_rejects_py_pdf2_after_its_seed_exception_was_retired() -> None:
    lock, overrides = _candidate()
    lock += b"\nPyPDF2==2.12.1\n"
    current = _current()
    current["exceptions"] = []
    reviewed_overrides = copy.deepcopy(current["reviewed_overrides"])
    reviewed_overrides.update({"cryptography": "50.0.0", "requests": "2.33.0", "pypdf": "6.5.0"})
    current["reviewed_overrides"] = reviewed_overrides
    current["lock_sha256"] = hashlib.sha256(lock).hexdigest()

    with pytest.raises(
        AuditRefreshError, match="active pypdf substitution requires PyPDF2 to be absent"
    ):
        updated_manifest(
            current,
            lock,
            _payload(lock, set()),
            scanner_exit_code=0,
            overrides_bytes=overrides,
            seed_lock_bytes=lock,
        )


def test_refresh_preserves_retained_exception_metadata_exactly() -> None:
    lock = LOCK_PATH.read_bytes()
    overrides = OVERRIDES_PATH.read_bytes()
    current = _current()
    retained = copy.deepcopy(current["exceptions"][2])
    retained["expires"] = "2099-12-31"
    current["exceptions"] = [retained]
    finding = (retained["package"], retained["version"], retained["advisories"][0])

    manifest = _refresh(current, lock, overrides, {finding})

    assert manifest["exceptions"] == [retained]
    assert manifest["exceptions"][0] is not retained
    assert manifest["lock_sha256"] == hashlib.sha256(lock).hexdigest()


def test_refresh_rejects_expired_retained_exception_after_reaching_scan_gate() -> None:
    lock = LOCK_PATH.read_bytes()
    current = _current()
    entry = copy.deepcopy(current["exceptions"][2])
    current["exceptions"] = [entry]
    finding = (entry["package"], entry["version"], entry["advisories"][0])

    with pytest.raises(AuditRefreshError, match="retained exception is expired"):
        _refresh(current, lock, OVERRIDES_PATH.read_bytes(), {finding})


def test_refresh_rejects_unapproved_findings_and_incoherent_scanner_exit() -> None:
    lock = LOCK_PATH.read_bytes()
    current = _current()
    entry = current["exceptions"][2]
    finding = (entry["package"], entry["version"], entry["advisories"][0])
    unexpected = ("pillow", "13.0.0", "CVE-unapproved")

    with pytest.raises(AuditRefreshError, match="unapproved findings"):
        _refresh(current, lock, OVERRIDES_PATH.read_bytes(), {finding, unexpected})
    with pytest.raises(AuditRefreshError, match="exit code is inconsistent"):
        _refresh(current, lock, OVERRIDES_PATH.read_bytes(), set(), exit_code=1)


def test_refresh_rejects_unexplained_or_partial_disappearance() -> None:
    lock = LOCK_PATH.read_bytes()
    current = _current()
    entry = copy.deepcopy(current["exceptions"][2])
    current["exceptions"] = [entry]

    with pytest.raises(AuditRefreshError, match="retirement lacks fixed-version evidence"):
        _refresh(current, lock, OVERRIDES_PATH.read_bytes(), set())

    entry["advisories"] = ["PYSEC-2026-2275", "PYSEC-2026-OTHER"]
    with pytest.raises(AuditRefreshError, match="partial exception finding disappearance"):
        _refresh(
            current,
            lock,
            OVERRIDES_PATH.read_bytes(),
            {(entry["package"], entry["version"], "PYSEC-2026-2275")},
        )


def test_refresh_rejects_incomplete_or_version_drifted_scanner_inventory() -> None:
    lock = LOCK_PATH.read_bytes()
    overrides = OVERRIDES_PATH.read_bytes()
    current = _current()
    payload = _payload(lock, set())
    payload["dependencies"] = payload["dependencies"][:-1]
    with pytest.raises(AuditRefreshError, match="inventory differs from lock"):
        updated_manifest(
            current,
            lock,
            payload,
            scanner_exit_code=0,
            overrides_bytes=overrides,
            seed_lock_bytes=lock,
        )

    payload = _payload(lock, set())
    payload["dependencies"][0]["version"] = "0.0.0"
    with pytest.raises(AuditRefreshError, match="inventory differs from lock"):
        updated_manifest(
            current,
            lock,
            payload,
            scanner_exit_code=0,
            overrides_bytes=overrides,
            seed_lock_bytes=lock,
        )


@pytest.mark.parametrize("reduced", [False, True], ids=["empty", "reduced"])
def test_runtime_gate_accepts_exact_empty_or_reduced_reviewed_sets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reduced: bool
) -> None:
    audit = _current()
    audit["exceptions"] = []
    findings: set[tuple[str, str, str]] = set()
    if reduced:
        entry = copy.deepcopy(_current()["exceptions"][2])
        entry["expires"] = "2099-12-31"
        audit["exceptions"] = [entry]
        findings.add((entry["package"], entry["version"], entry["advisories"][0]))
    audit_path = tmp_path / "audit.json"
    audit_path.write_text(json.dumps(audit), encoding="utf-8")
    monkeypatch.setattr(
        bootstrap,
        "E2E_PINS",
        replace(
            E2E_PINS, odoo_python_audit_sha256=hashlib.sha256(audit_path.read_bytes()).hexdigest()
        ),
    )

    assert bootstrap.python_resolution_audit_is_valid(
        audit_path, lock_path=LOCK_PATH, scanner_result=findings
    )
