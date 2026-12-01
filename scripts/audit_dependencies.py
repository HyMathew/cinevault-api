"""Audit each pinned dependency set; preserve failures and never ignore advisories."""

import hashlib
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

FILENAMES = (
    "requirements.txt",
    "requirements-dev.txt",
    "requirements-quality.txt",
    "requirements-mongodb.txt",
)
SUMMARY_FILENAME = "dependency-summary.json"
RECEIPT_FILENAME = "dependency-audit-receipt.json"
HEX_CHARS = set("0123456789abcdef")


def _is_git_sha(value):
    return isinstance(value, str) and len(value) == 40 and set(value) <= HEX_CHARS


def _sha256_file(path):
    try:
        with path.open("rb") as stream:
            return "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError:
        return None


def _run(command, root, timeout):
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    return subprocess.run(
        command,
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=timeout,
    )


def _probe(command, root, timeout):
    try:
        result = _run(command, root, timeout)
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        return None
    text = (result.stdout or result.stderr).strip() if result.returncode == 0 else ""
    return text.splitlines()[0].strip() if text else None


def _git_commit(root):
    sha = _probe(["git", "-C", str(root), "rev-parse", "--verify", "HEAD"], root, 15)
    return sha if _is_git_sha(sha) else None


def _report_error(raw_bytes):
    try:
        data = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        return "InvalidAuditReport"
    dependencies = data.get("dependencies") if isinstance(data, dict) else None
    if not isinstance(dependencies, list) or not dependencies:
        return "InvalidAuditReport"
    for dep in dependencies:
        if not isinstance(dep, dict) or dep.get("vulns") != [] or dep.get("skip_reason"):
            return "InconsistentAuditReport"
    return None


def _write_json(path, payload):
    with NamedTemporaryFile(
        mode="w", dir=path.parent, delete=False, encoding="utf-8", newline="\n"
    ) as stream:
        temporary = Path(stream.name)
        stream.write(json.dumps(payload, indent=2) + "\n")
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def run_audit(root):
    reports = root / "reports"
    reports.mkdir(exist_ok=True)
    summary_path, receipt_path = reports / SUMMARY_FILENAME, reports / RECEIPT_FILENAME
    results = [{"requirements": f, "exit_code": -1, "error": "Not executed"} for f in FILENAMES]
    version = _probe([sys.executable, "-m", "pip_audit", "--version"], root, 30)
    receipt = {
        "recorded_at": datetime.now(UTC).isoformat(),
        "git_commit": _git_commit(root),
        "pip_audit_version": version,
        "status": "pending",
        "profiles": [
            {
                "requirements": f,
                "input_sha256": None,
                "report_path": f"reports/{f.removesuffix('.txt')}-audit.json",
                "report_sha256": None,
                "exit_code": -1,
                "status": "pending",
                "error": "Not executed",
            }
            for f in FILENAMES
        ],
    }
    _write_json(receipt_path, receipt)
    _write_json(summary_path, results)

    for index, filename in enumerate(FILENAMES):
        name = filename.removesuffix(".txt")
        output, log = reports / f"{name}-audit.json", reports / f"{name}-audit.log"
        input_path = root / filename
        output.write_bytes(b"null\n")
        log.write_text("Attempt started\n", encoding="utf-8", newline="\n")
        before = _sha256_file(input_path)
        after = command_exit = exit_code = error = None
        cmd = [
            sys.executable,
            "-m",
            "pip_audit",
            "-r",
            filename,
            "--no-deps",
            "--disable-pip",
            "--strict",
            "-f",
            "json",
        ]
        try:
            result = _run(cmd, root, 600)
            after = _sha256_file(input_path)
            report_bytes = result.stdout.encode("utf-8")
            output.write_bytes(report_bytes)
            log.write_text(result.stderr, encoding="utf-8", newline="\n")
            if before is None or after is None:
                error = "MissingLockfile"
            elif before != after:
                error = "LockfileChanged"
            elif result.returncode == 0:
                error = _report_error(report_bytes)
            command_exit = result.returncode
            exit_code = command_exit if command_exit != 0 else (1 if error else 0)
        except (OSError, subprocess.TimeoutExpired, UnicodeError) as exc:
            after = _sha256_file(input_path)
            error, command_exit, exit_code = type(exc).__name__, -1, -1
            log.write_text(error + "\n", encoding="utf-8", newline="\n")
        finally:
            if exit_code is not None:
                results[index] = {"requirements": filename, "exit_code": exit_code}
                if error:
                    results[index]["error"] = error
                receipt["profiles"][index].update(
                    input_sha256=before if before and before == after else None,
                    report_sha256=_sha256_file(output),
                    exit_code=command_exit,
                    status="passed" if exit_code == 0 else "failed",
                    error=error,
                )
            _write_json(summary_path, results)
            _write_json(receipt_path, receipt)
        print(filename, "PASS" if results[index]["exit_code"] == 0 else "FAIL", flush=True)

    receipt["recorded_at"] = datetime.now(UTC).isoformat()
    all_passed = all(p["status"] == "passed" for p in receipt["profiles"])
    receipt["status"] = "passed" if all_passed else "failed"
    _write_json(receipt_path, receipt)
    return (1 if any(item["exit_code"] for item in results) else 0), results, receipt


def verify_receipt(receipt_path, root=None, expected_commit=None):
    """Return mismatch messages between a receipt, current lockfiles, reports, and Git HEAD."""
    root = Path(root) if root is not None else Path(__file__).resolve().parents[1]
    try:
        receipt = json.loads(Path(receipt_path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return ["Receipt unreadable or invalid JSON"]
    if not isinstance(receipt, dict):
        return ["Receipt must be a JSON object"]

    errors = []
    if receipt.get("status") != "passed":
        errors.append(f"Receipt status is {receipt.get('status')!r}")
    target = expected_commit if expected_commit is not None else _git_commit(root)
    if not _is_git_sha(receipt.get("git_commit")) or receipt.get("git_commit") != target:
        errors.append("Git commit mismatch")
    profiles = receipt.get("profiles")
    if not isinstance(profiles, list) or len(profiles) != len(FILENAMES):
        return [*errors, "Receipt must contain one entry per lockfile"]
    by_req = {
        p["requirements"]: p
        for p in profiles
        if isinstance(p, dict) and isinstance(p.get("requirements"), str)
    }
    for filename in FILENAMES:
        p = by_req.get(filename)
        if p is None:
            errors.append(f"{filename}: missing from receipt")
            continue
        if p.get("status") != "passed" or p.get("exit_code") != 0:
            errors.append(f"{filename}: status is {p.get('status')!r}")
        if not p.get("input_sha256") or _sha256_file(root / filename) != p["input_sha256"]:
            errors.append(f"{filename}: input SHA-256 mismatch")
        report_rel = f"reports/{filename.removesuffix('.txt')}-audit.json"
        rep_sha = p.get("report_sha256")
        if (
            p.get("report_path") != report_rel
            or not rep_sha
            or _sha256_file(root / report_rel) != rep_sha
        ):
            errors.append(f"{filename}: report SHA-256 mismatch")
    return errors


def main():
    exit_code, _, _ = run_audit(Path(__file__).resolve().parents[1])
    raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
