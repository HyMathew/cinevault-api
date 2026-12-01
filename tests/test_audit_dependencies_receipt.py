import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import audit_dependencies

COMMIT_A = "f957ec67a9fa4b2afad6f708e89302afd81b9fce"
COMMIT_B = "1111111111111111111111111111111111111111"
CLEAN_REPORT = json.dumps({"dependencies": [{"name": "flask", "version": "3.1.2", "vulns": []}]})
VULN_REPORT = json.dumps(
    {
        "dependencies": [
            {"name": "example-pkg", "version": "1.0.0", "vulns": [{"id": "PYSEC-2026-42"}]}
        ]
    }
)


def _sha256(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _write_lockfiles(root: Path) -> dict[str, str]:
    digests = {}
    for index, filename in enumerate(audit_dependencies.FILENAMES, start=1):
        path = root / filename
        path.write_text(f"pkg-{index}==1.0.{index}\n", encoding="utf-8", newline="\n")
        digests[filename] = _sha256(path)
    return digests


def _fake_subprocess(git_commit=COMMIT_A, tool_version="pip-audit 2.10.0\n", handler=None):
    def runner(command, **kwargs):
        if command[0] == "git":
            if git_commit is None:
                return SimpleNamespace(returncode=128, stdout="", stderr="not a git repo\n")
            return SimpleNamespace(returncode=0, stdout=git_commit + "\n", stderr="")
        if "--version" in command:
            if tool_version is None:
                return SimpleNamespace(returncode=1, stdout="", stderr="missing\n")
            return SimpleNamespace(returncode=0, stdout=tool_version, stderr="")
        filename = command[command.index("-r") + 1]
        if handler is not None:
            return handler(filename, command, kwargs)
        return SimpleNamespace(returncode=0, stdout=CLEAN_REPORT + "\n", stderr="")

    return runner


def test_valid_audit_writes_summary_receipt_and_verifies(monkeypatch, tmp_path):
    monkeypatch.setattr(
        audit_dependencies, "__file__", str(tmp_path / "scripts" / "audit_dependencies.py")
    )
    monkeypatch.setattr(sys, "argv", ["pytest", "-q"])
    digests = _write_lockfiles(tmp_path)
    monkeypatch.setattr(audit_dependencies.subprocess, "run", _fake_subprocess())

    with pytest.raises(SystemExit) as exc:
        audit_dependencies.main()
    assert exc.value.code == 0

    summary = json.loads((tmp_path / "reports/dependency-summary.json").read_text(encoding="utf-8"))
    expected = [{"requirements": name, "exit_code": 0} for name in audit_dependencies.FILENAMES]
    assert summary == expected

    receipt_path = tmp_path / "reports/dependency-audit-receipt.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert receipt["recorded_at"]
    assert receipt["git_commit"] == COMMIT_A
    assert receipt["pip_audit_version"] == "pip-audit 2.10.0"
    assert receipt["status"] == "passed"
    assert [p["requirements"] for p in receipt["profiles"]] == list(audit_dependencies.FILENAMES)
    for profile in receipt["profiles"]:
        report_path = tmp_path / profile["report_path"]
        assert profile["status"] == "passed"
        assert profile["input_sha256"] == digests[profile["requirements"]]
        assert profile["report_sha256"] == _sha256(report_path)

    assert audit_dependencies.verify_receipt(receipt_path, root=tmp_path) == []
    assert audit_dependencies.verify_receipt(
        receipt_path, root=tmp_path, expected_commit=COMMIT_B
    ) == ["Git commit mismatch"]

    (tmp_path / "requirements.txt").write_text("changed==2.0.0\n", encoding="utf-8", newline="\n")
    (tmp_path / "reports/requirements-audit.json").write_text("{}\n", encoding="utf-8")
    errors = audit_dependencies.verify_receipt(receipt_path, root=tmp_path)
    assert "requirements.txt: input SHA-256 mismatch" in errors
    assert "requirements.txt: report SHA-256 mismatch" in errors


def test_advisory_failure_preserves_raw_report_and_exit_code(monkeypatch, tmp_path):
    _write_lockfiles(tmp_path)

    def handler(filename, _cmd, _kwargs):
        if filename == "requirements.txt":
            return SimpleNamespace(returncode=1, stdout=VULN_REPORT + "\n", stderr="Found 1 vuln\n")
        return SimpleNamespace(returncode=0, stdout=CLEAN_REPORT + "\n", stderr="")

    monkeypatch.setattr(audit_dependencies.subprocess, "run", _fake_subprocess(handler=handler))

    exit_code, results, receipt = audit_dependencies.run_audit(tmp_path)
    assert exit_code == 1
    assert results[0] == {"requirements": "requirements.txt", "exit_code": 1}
    assert receipt["status"] == "failed"
    assert receipt["profiles"][0]["status"] == "failed"

    raw_report = tmp_path / "reports/requirements-audit.json"
    raw_data = json.loads(raw_report.read_text(encoding="utf-8"))
    assert raw_data["dependencies"][0]["vulns"][0]["id"] == "PYSEC-2026-42"
    assert receipt["profiles"][0]["report_sha256"] == _sha256(raw_report)
    assert audit_dependencies.verify_receipt(
        tmp_path / "reports/dependency-audit-receipt.json", root=tmp_path
    )


@pytest.mark.parametrize(
    "bad_stdout", ["", "null\n", "{broken", '{"dependencies": []}', VULN_REPORT + "\n"]
)
def test_null_malformed_or_inconsistent_report_after_zero_exit_fails(
    monkeypatch, tmp_path, bad_stdout
):
    _write_lockfiles(tmp_path)

    def handler(filename, _cmd, _kwargs):
        if filename == "requirements-quality.txt":
            return SimpleNamespace(returncode=0, stdout=bad_stdout, stderr="")
        return SimpleNamespace(returncode=0, stdout=CLEAN_REPORT + "\n", stderr="")

    monkeypatch.setattr(audit_dependencies.subprocess, "run", _fake_subprocess(handler=handler))

    exit_code, results, receipt = audit_dependencies.run_audit(tmp_path)
    assert exit_code == 1
    assert receipt["status"] == "failed"
    quality = next(item for item in results if item["requirements"] == "requirements-quality.txt")
    assert quality["exit_code"] == 1
    assert quality["error"] in {"InvalidAuditReport", "InconsistentAuditReport"}


def test_lockfile_changed_during_audit_fails(monkeypatch, tmp_path):
    _write_lockfiles(tmp_path)

    def handler(filename, _cmd, _kwargs):
        if filename == "requirements-dev.txt":
            (tmp_path / filename).write_text("mutated==9.9.9\n", encoding="utf-8", newline="\n")
        return SimpleNamespace(returncode=0, stdout=CLEAN_REPORT + "\n", stderr="")

    monkeypatch.setattr(audit_dependencies.subprocess, "run", _fake_subprocess(handler=handler))

    exit_code, results, receipt = audit_dependencies.run_audit(tmp_path)
    assert exit_code == 1
    assert receipt["status"] == "failed"
    dev_result = next(item for item in results if item["requirements"] == "requirements-dev.txt")
    dev_profile = next(
        p for p in receipt["profiles"] if p["requirements"] == "requirements-dev.txt"
    )
    assert dev_result == {
        "requirements": "requirements-dev.txt",
        "exit_code": 1,
        "error": "LockfileChanged",
    }
    assert dev_profile["status"] == "failed"
    assert dev_profile["input_sha256"] is None


def test_unobservable_git_and_tool_version_are_recorded_as_null(monkeypatch, tmp_path):
    _write_lockfiles(tmp_path)
    monkeypatch.setattr(
        audit_dependencies.subprocess,
        "run",
        _fake_subprocess(git_commit=None, tool_version=None),
    )

    exit_code, _, receipt = audit_dependencies.run_audit(tmp_path)
    assert exit_code == 0
    assert receipt["git_commit"] is None
    assert receipt["pip_audit_version"] is None
    assert "Git commit mismatch" in audit_dependencies.verify_receipt(
        tmp_path / "reports/dependency-audit-receipt.json", root=tmp_path
    )
