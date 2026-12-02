"""Build, run non-root health checks, then scan an immutable image archive."""

import argparse
import hashlib
import json
import os
import re
import secrets
import subprocess
import tempfile
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

if __package__:
    from . import image_archive
else:
    import image_archive

SCANNER = image_archive.SCANNER
CACHE_HELPER = (
    "python:3.13-slim@sha256:09a17cad02668ae61ece136b4fd36ac3849e14f670ebedb637ea3e15580525bc"
)

MONGODB_RUNTIME_PROBE = """
import json, os
from importlib import metadata
from pathlib import Path
import bson, pymongo
from bson.int64 import Int64
from app.persistence.mongo_model import collection_schemas, collection_indexes
assert os.getuid() == 10001
assert pymongo.version == '4.19.0'
assert metadata.version('dnspython') == '2.9.2'
assert not bson.has_c() and not pymongo.has_c()
decoded = bson.decode(bson.encode({'integer': Int64(2**53 + 1), 'flag': True, 'text': 'Échos'}))
assert type(decoded['integer']) is Int64 and decoded['integer'] == 2**53 + 1
assert type(decoded['flag']) is bool and decoded['text'] == 'Échos'
assert len(collection_schemas()) == 10
assert sum(map(len, collection_indexes().values())) == 29
installed = {d.metadata['Name'].lower().replace('_', '-') for d in metadata.distributions()}
assert not installed.intersection({'hatchling', 'hatch-requirements-txt', 'setuptools',
    'tomlkit', 'pathspec', 'pluggy', 'trove-classifiers'})
assert all((Path('/usr/share/licenses/cinevault-mongodb') / name).is_file()
    for name in ('pymongo-LICENSE', 'pymongo-THIRD-PARTY-NOTICES', 'dnspython-LICENSE'))
print(json.dumps({'pymongo': pymongo.version, 'dnspython': metadata.version('dnspython'),
    'c_extensions': False, 'bson_int64_exact': True, 'schemas': 10, 'indexes': 29,
    'build_tools_absent': True, 'notices_present': True}))
"""


def cleanup_volume(name, attempt):
    item = {"volume": name, "success": False}
    try:
        inspected = subprocess.run(
            ["docker", "volume", "inspect", name], text=True, capture_output=True, timeout=30
        )
        if inspected.returncode:
            item["success"] = "no such volume" in inspected.stderr.lower()
            item["exit_code"] = inspected.returncode
            return item
        values = json.loads(inspected.stdout)
        if not isinstance(values, list) or len(values) != 1 or not isinstance(values[0], dict):
            item["error"] = "Malformed volume inspection; removal refused"
            return item
        info = values[0]
        labels = info.get("Labels") or {}
        if (
            info["Name"] != name
            or labels.get("cinevault.qa") != "image-audit"
            or labels.get("cinevault.attempt") != attempt
        ):
            item["error"] = "Ownership mismatch; volume removal refused"
            return item
        result = subprocess.run(
            ["docker", "volume", "rm", name], text=True, capture_output=True, timeout=30
        )
        item["exit_code"] = result.returncode
        item["success"] = result.returncode == 0
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        item["error"] = type(exc).__name__
    return item


def command(args, *, log=None, env=None, stdin=None, timeout=600):
    result = subprocess.run(
        args,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        env=env,
        stdin=stdin,
        timeout=timeout,
    )
    if log:
        log.write_text(result.stdout + result.stderr, encoding="utf-8")
    if result.returncode:
        raise RuntimeError(
            f"{args[0]} {args[1]} failed with exit {result.returncode}; inspect reports"
        )
    return result.stdout


def build_image(root, reports, image, iidfile, builder, source_commit):
    options = [
        "--pull",
        "--platform",
        "linux/amd64",
        "--build-arg",
        "SOURCE_DATE_EPOCH=1760000000",
        "--provenance=false",
        "--sbom=false",
        "--iidfile",
        str(iidfile),
        "--tag",
        image,
    ]
    log = reports / "docker-build.log"
    exporter = "type=docker,oci-mediatypes=true,rewrite-timestamp=true"
    if builder is None:
        command(["docker", "build", *options, "--output", exporter, str(root)], log=log)
        return iidfile.read_text(encoding="utf-8").strip(), None

    metadata = reports / "build-metadata.json"
    with tempfile.TemporaryDirectory(prefix="cinevault-export-") as directory:
        archive = Path(directory) / "image.tar"
        with tempfile.TemporaryFile() as source:
            git_archive = subprocess.run(
                [
                    "git",
                    "-C",
                    str(root),
                    "-c",
                    "core.autocrlf=false",
                    "-c",
                    "core.eol=lf",
                    "archive",
                    "--format=tar",
                    source_commit,
                ],
                stdout=source,
                stderr=subprocess.PIPE,
                timeout=60,
            )
            if git_archive.returncode:
                raise RuntimeError("Could not archive the requested Git commit for Docker")
            source.seek(0)
            source_digest = "sha256:" + hashlib.file_digest(source, "sha256").hexdigest()
            source.seek(0)
            command(
                [
                    "docker",
                    "buildx",
                    "build",
                    "--builder",
                    builder,
                    "--no-cache",
                    "--metadata-file",
                    str(metadata),
                    *options,
                    "--output",
                    f"{exporter},dest={archive}",
                    "-",
                ],
                log=log,
                stdin=source,
            )

        manifest = json.loads(metadata.read_text(encoding="utf-8"))["containerimage.digest"]
        exported = image_archive.inspect_image_archive(archive, manifest)
        config = exported["archive_config_digest"]
        if exported["archive_oci_manifest_digest"] != manifest:
            raise ValueError("BuildKit did not export the expected single OCI image")
        if iidfile.read_text(encoding="utf-8").strip() not in (config, manifest):
            raise RuntimeError("Build receipt differs from the BuildKit export")
        command(
            ["docker", "image", "load", "--input", str(archive)],
            log=reports / "docker-load.log",
        )
        identity = json.loads(command(["docker", "image", "inspect", image]))[0]["Id"]
        if identity not in (config, manifest):
            raise RuntimeError("Loaded image identity differs from the BuildKit export")

    return identity, {
        "source_commit": source_commit,
        "source_tar_digest": source_digest,
        "config_digest": config,
        "manifest_digest": manifest,
    }


def export_image_archive(identity, archive):
    command(["docker", "image", "save", "--output", str(archive), identity])
    # Linux bind mounts preserve the host mode. The parent stays private;
    # only this exported file is readable by the unprivileged scanner.
    archive.chmod(0o444)


def catalog_image(reports, archive, archive_evidence, name, cache_volume):
    result = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--name",
            name,
            "--network",
            "none",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--read-only",
            "--user",
            "65532:65532",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=67108864,mode=1777",
            "-e",
            "TMPDIR=/cache/tmp",
            "-e",
            "SYFT_CHECK_FOR_APP_UPDATE=false",
            "--mount",
            f"type=bind,source={archive},target=/image.tar,readonly",
            "--mount",
            f"type=volume,source={cache_volume},target=/cache",
            image_archive.CATALOGER,
            "scan",
            "docker-archive:/image.tar",
            "-o",
            "syft-json",
        ],
        capture_output=True,
        timeout=600,
    )
    (reports / "image-catalog.log").write_bytes(result.stderr)
    if result.returncode:
        raise RuntimeError("Syft inventory failed; inspect the cataloger log")
    evidence = image_archive.inspect_sbom(result.stdout, archive_evidence["archive_config_digest"])
    inventory = reports / image_archive.SBOM_NAME
    inventory.write_bytes(result.stdout)
    return evidence


def record_scan(receipt, reports, archive, archive_evidence, scan, sbom_evidence):
    (reports / image_archive.REPORT_NAME).write_bytes(scan.stdout)
    (reports / "image-scan.log").write_bytes(scan.stderr)
    receipt["scanner_exit_code"] = scan.returncode
    if image_archive.archive_sha256(archive) != archive_evidence["archive_sha256"]:
        raise ValueError("Docker archive changed during the vulnerability scan")
    report, scan_evidence = image_archive.inspect_scan_report(
        scan.stdout, archive_evidence["archive_config_digest"]
    )
    if (
        image_archive.inspect_sbom(
            image_archive.read_report(reports / image_archive.SBOM_NAME),
            archive_evidence["archive_config_digest"],
        )
        != sbom_evidence
    ):
        raise ValueError("Syft inventory changed during vulnerability scanning")
    receipt.update(
        image_archive.scan_result(report),
        scan_provenance={**archive_evidence, **scan_evidence, **sbom_evidence},
    )
    counts = receipt["severity_counts"]
    if (
        receipt["scanner_version"] != image_archive.SCANNER_VERSION
        or scan.returncode
        or counts.get("High", 0)
        or counts.get("Critical", 0)
    ):
        raise RuntimeError("Image scan blocked; inspect the complete vulnerability report")
    receipt["scan_passed"] = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True, help="Local application image tag to build")
    parser.add_argument("--builder", help="Buildx builder for a canonical Git context")
    parser.add_argument("--source-commit", help="Full Git commit to archive for the build")
    args = parser.parse_args()
    if bool(args.builder) != bool(args.source_commit):
        parser.error("--builder and --source-commit must be supplied together")
    if args.source_commit and not re.fullmatch(r"[a-f0-9]{40}", args.source_commit):
        parser.error("Source commit must be a full SHA-1 Git identity")
    if not re.fullmatch(r"[a-z0-9][a-z0-9._/:@-]+", args.image):
        parser.error("Invalid image reference")
    root = Path(__file__).resolve().parents[1]
    reports_root = root / "reports"
    reports_root.mkdir(exist_ok=True)
    attempt = uuid.uuid4().hex
    reports = reports_root / ("image-" + attempt)
    reports.mkdir()
    receipt = {
        "image": args.image,
        "scanner": SCANNER,
        "scan_passed": False,
        "health_passed": False,
        "attempt_directory": reports.name,
        "started_at": datetime.now(UTC).isoformat(),
    }
    container = "cinevault-ci-" + attempt
    scanner_container = container + "-scanner"
    cataloger_container = container + "-cataloger"
    helper_container = container + "-init"
    cache_volume = container + "-cache"
    volume_attempted = False

    def save_receipt():
        value = json.dumps(receipt, indent=2)
        (reports / "image-check.json").write_text(value, encoding="utf-8")
        (reports_root / "image-check.json").write_text(value, encoding="utf-8")

    save_receipt()
    created = False
    try:
        iidfile = reports / "build.iid"
        identity, build = build_image(
            root, reports, args.image, iidfile, args.builder, args.source_commit
        )
        if build is not None:
            receipt["build_provenance"] = build
        if not image_archive.is_digest(identity):
            raise RuntimeError("Build did not produce a valid immutable image identity")
        info = json.loads(command(["docker", "image", "inspect", identity]))[0]
        if info["Id"] != identity:
            raise RuntimeError("Inspected image differs from the build receipt")
        receipt["image_id"] = info["Id"]
        receipt["configured_user"] = info["Config"]["User"]
        if not receipt["configured_user"] or receipt["configured_user"].split(":")[0] in (
            "root",
            "0",
        ):
            raise RuntimeError("Application image must use a non-root user")
        environment = {**os.environ, "SECRET_KEY": secrets.token_urlsafe(48)}
        created = True
        command(
            [
                "docker",
                "run",
                "--detach",
                "--name",
                container,
                "--network",
                "none",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges:true",
                "--read-only",
                "--tmpfs",
                "/tmp:rw,noexec,nosuid,size=67108864",
                "--health-interval",
                "1s",
                "--health-start-period",
                "1s",
                "--health-retries",
                "5",
                "-e",
                "SECRET_KEY",
                "-e",
                "ENTERPRISE_ENABLED=false",
                "-e",
                "DATA_FILE=/tmp/cinevault-smoke.json",
                receipt["image_id"],
            ],
            env=environment,
        )
        receipt["runtime_uid"] = int(
            command(
                ["docker", "exec", container, "python", "-c", "import os; print(os.getuid())"]
            ).strip()
        )
        if receipt["runtime_uid"] == 0:
            raise RuntimeError("Application process must not run as root")
        receipt["mongodb_runtime"] = json.loads(
            command(
                ["docker", "exec", container, "python", "-c", MONGODB_RUNTIME_PROBE],
                log=reports / "mongodb-runtime-probe.log",
            )
        )
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            health = json.loads(
                command(["docker", "inspect", "--format", "{{json .State.Health}}", container])
            )
            (reports / "container-health.json").write_text(
                json.dumps(health, indent=2), encoding="utf-8"
            )
            if health and health["Status"] == "healthy":
                receipt["health_passed"] = True
                break
            if health and health["Status"] == "unhealthy":
                break
            time.sleep(1)
        if not receipt["health_passed"]:
            raise RuntimeError("Container health check did not become healthy")
        command(["docker", "rm", "--force", container])
        created = False
        volume_attempted = True
        receipt["cache_volume"] = cache_volume
        command(
            [
                "docker",
                "volume",
                "create",
                "--label",
                "cinevault.qa=image-audit",
                "--label",
                "cinevault.attempt=" + attempt,
                cache_volume,
            ]
        )
        command(
            [
                "docker",
                "run",
                "--rm",
                "--name",
                helper_container,
                "--network",
                "none",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--cap-add",
                "CHOWN",
                "--security-opt",
                "no-new-privileges:true",
                "--user",
                "0:0",
                "--mount",
                f"type=volume,source={cache_volume},target=/cache",
                "--entrypoint",
                "python",
                CACHE_HELPER,
                "-c",
                "import os; os.mkdir('/cache/tmp',0o700); os.chmod('/cache',0o700); os.chown('/cache/tmp',65532,65532); os.chown('/cache',65532,65532)",
            ],
            log=reports / "cache-init.log",
        )
        # Both tools independently receive the same immutable archive.
        with tempfile.TemporaryDirectory(prefix="cinevault-image-") as directory:
            archive = Path(directory) / "image.tar"
            export_image_archive(receipt["image_id"], archive)
            archive_evidence = image_archive.inspect_image_archive(archive, receipt["image_id"])
            if (
                build is not None
                and archive_evidence["archive_config_digest"] != build["config_digest"]
            ):
                raise RuntimeError("Image archive config differs from the BuildKit export")
            sbom_evidence = catalog_image(
                reports, archive, archive_evidence, cataloger_container, cache_volume
            )
            scan = subprocess.run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--name",
                    scanner_container,
                    "--cap-drop",
                    "ALL",
                    "--security-opt",
                    "no-new-privileges:true",
                    "--read-only",
                    "--user",
                    "65532:65532",
                    "--tmpfs",
                    "/tmp:rw,noexec,nosuid,size=67108864,mode=1777",
                    "-e",
                    "TMPDIR=/cache/tmp",
                    "-e",
                    "GRYPE_DB_CACHE_DIR=/cache/grype",
                    "-e",
                    "GRYPE_CHECK_FOR_APP_UPDATE=false",
                    "--mount",
                    f"type=bind,source={archive},target=/image.tar,readonly",
                    "--mount",
                    f"type=volume,source={cache_volume},target=/cache",
                    SCANNER,
                    "docker-archive:/image.tar",
                    "--output",
                    "json",
                    "--fail-on",
                    "high",
                ],
                capture_output=True,
                timeout=600,
            )
            record_scan(receipt, reports, archive, archive_evidence, scan, sbom_evidence)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        RuntimeError,
        subprocess.TimeoutExpired,
    ) as exc:
        receipt["error"] = str(exc)
        print(str(exc))
        raise SystemExit(1) from exc
    finally:
        if created:
            try:
                logs = subprocess.run(
                    ["docker", "logs", container], text=True, capture_output=True, timeout=30
                )
                (reports / "smoke-container.log").write_text(
                    logs.stdout + logs.stderr, encoding="utf-8"
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                receipt["log_error"] = type(exc).__name__
        receipt["cleanup"] = []
        for name in (scanner_container, cataloger_container, helper_container, container):
            item = {"container": name, "success": False}
            try:
                result = subprocess.run(
                    ["docker", "rm", "--force", name], text=True, capture_output=True, timeout=30
                )
                item["exit_code"] = result.returncode
                item["success"] = result.returncode == 0 or any(
                    message in result.stderr for message in ("No such container", "No such object")
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                item["error"] = type(exc).__name__
            receipt["cleanup"].append(item)
        receipt["cleanup_passed"] = all(item["success"] for item in receipt["cleanup"])
        if volume_attempted:
            receipt["volume_cleanup"] = cleanup_volume(cache_volume, attempt)
            receipt["cleanup_passed"] = (
                receipt["cleanup_passed"] and receipt["volume_cleanup"]["success"]
            )
        receipt["finished_at"] = datetime.now(UTC).isoformat()
        save_receipt()
        if not receipt["cleanup_passed"]:
            print("Container cleanup could not be confirmed; inspect the current receipt.")
            raise SystemExit(1)
    print("Image build, non-root health, vulnerability gate and cleanup passed.")


if __name__ == "__main__":
    main()
