#!/usr/bin/env python3
"""Independent client-side encrypted Neon PG18 backup runner (V1_033 DataOps).

Connects to Neon PostgreSQL 18 via read-only role `wikime_backup` using direct
TLS (`sslmode=verify-full`) and OCI Vault secret `alpha-home-01-wikime-neon-backup-password`.
Security guarantees:
- Enforces verified `tmpfs` (RAM-backed) storage for ephemeral `pgpass` and `gpg` homedir
  by inspecting `/proc/mounts` (fails closed if no `tmpfs` mount is available).
- Streams `pg_dump` stdout directly into `gpg --encrypt` stdin (zero plaintext dump
  bytes touch disk). Computes `plaintext_sha256` and `plaintext_size_bytes` in memory.
- Verifies uploaded `.dump.gpg` by streaming it back via `get_object` and checking
  downloaded byte count and SHA-256 against the local encrypted archive (never trusts
  self-supplied `HEAD` metadata alone).
- Paginates `list_objects` across all pages and enforces `--retain >= 1` before any
  retention pruning. Failed runs never delete prior generations.
- In versioned buckets, pruning writes delete markers while OCI Object Lifecycle
  expires non-current versions after 30 days.

Never logs passwords, connection strings, or private database content.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_STREAM_CHUNK_BYTES = 65536


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")  # noqa: UP017 (OL9 Python 3.9)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _parse_kv_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def _unescape_mount_path(raw: str) -> str:
    return (
        raw.replace("\\040", " ")
        .replace("\\011", "\t")
        .replace("\\012", "\n")
        .replace("\\134", "\\")
    )


def _mount_fstype_for_path(target: Path, mounts_text: str) -> str | None:
    resolved = os.path.realpath(str(target))
    best_mount = ""
    best_fs: str | None = None
    for line in mounts_text.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        mount_point = _unescape_mount_path(parts[1])
        fstype = parts[2]
        if mount_point == "/":
            matched = resolved.startswith("/")
        else:
            matched = resolved == mount_point or resolved.startswith(mount_point + "/")
        if matched and len(mount_point) > len(best_mount):
            best_mount = mount_point
            best_fs = fstype
    return best_fs


def _pick_verified_tmpfs_dir(
    candidates: Iterable[str] | None = None,
    *,
    mounts_path: Path = Path("/proc/mounts"),
) -> Path:
    """Return the first writable candidate directory backed by verified `tmpfs`."""
    if candidates is None:
        uid = os.getuid()
        raw_candidates = [
            os.environ.get("XDG_RUNTIME_DIR", ""),
            f"/run/user/{uid}",
            "/dev/shm",
        ]
    else:
        raw_candidates = list(candidates)

    mounts_text = mounts_path.read_text(encoding="utf-8")
    for raw in raw_candidates:
        if not raw or not raw.strip():
            continue
        p = Path(raw.strip())
        if not p.is_dir():
            continue
        if _mount_fstype_for_path(p, mounts_text) != "tmpfs":
            continue
        if os.access(str(p), os.W_OK | os.X_OK):
            return p
    raise RuntimeError(
        "No writable verified tmpfs directory available (checked XDG_RUNTIME_DIR, /run/user/<uid>, /dev/shm). "
        "Refusing to write credentials to disk-backed storage."
    )


def _stream_dump_to_gpg(
    dump_cmd: list[str],
    gpg_cmd: list[str],
    *,
    chunk_bytes: int = _STREAM_CHUNK_BYTES,
) -> tuple[int, str]:
    """Pipe pg_dump stdout directly into gpg stdin; return (plaintext_bytes, plaintext_sha256)."""
    dump_proc = subprocess.Popen(
        dump_cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    gpg_proc = subprocess.Popen(
        gpg_cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    raw_hasher = hashlib.sha256()
    raw_size = 0
    broken_pipe = False
    try:
        assert dump_proc.stdout is not None
        assert gpg_proc.stdin is not None
        while True:
            chunk = dump_proc.stdout.read(chunk_bytes)
            if not chunk:
                break
            raw_hasher.update(chunk)
            raw_size += len(chunk)
            try:
                gpg_proc.stdin.write(chunk)
            except BrokenPipeError:
                broken_pipe = True
                break
    finally:
        if dump_proc.stdout is not None:
            dump_proc.stdout.close()
        if gpg_proc.stdin is not None:
            try:
                gpg_proc.stdin.close()
            except BrokenPipeError:
                broken_pipe = True

    dump_err = dump_proc.stderr.read() if dump_proc.stderr is not None else b""
    gpg_err = gpg_proc.stderr.read() if gpg_proc.stderr is not None else b""
    if dump_proc.stderr is not None:
        dump_proc.stderr.close()
    if gpg_proc.stderr is not None:
        gpg_proc.stderr.close()

    dump_rc = dump_proc.wait()
    gpg_rc = gpg_proc.wait()
    if dump_rc != 0:
        raise RuntimeError(
            f"pg_dump failed rc={dump_rc}: {dump_err.decode('utf-8', errors='replace')[-300:]}"
        )
    if broken_pipe or gpg_rc != 0:
        raise RuntimeError(
            f"gpg encrypt failed rc={gpg_rc}: {gpg_err.decode('utf-8', errors='replace')[-300:]}"
        )
    return raw_size, raw_hasher.hexdigest()


def _verify_remote_download_sha256(
    os_client: Any,
    namespace: str,
    bucket: str,
    object_name: str,
    *,
    expected_size: int,
    expected_sha256: str,
) -> None:
    """Stream-download uploaded object bytes and assert exact size and SHA-256."""
    resp = os_client.get_object(namespace, bucket, object_name)
    data = resp.data
    hasher = hashlib.sha256()
    total = 0
    if hasattr(data, "raw") and hasattr(data.raw, "stream"):
        for chunk in data.raw.stream(1024 * 1024, decode_content=False):
            if not chunk:
                continue
            hasher.update(chunk)
            total += len(chunk)
    elif hasattr(data, "iter_content"):
        for chunk in data.iter_content(chunk_size=1024 * 1024):
            if not chunk:
                continue
            hasher.update(chunk)
            total += len(chunk)
    else:
        raw_bytes = bytes(data.content if hasattr(data, "content") else data)
        hasher.update(raw_bytes)
        total = len(raw_bytes)
    actual_sha = hasher.hexdigest()
    if total != expected_size or actual_sha != expected_sha256:
        raise RuntimeError(
            f"Downloaded backup verification failed: size={total}/{expected_size}, "
            f"sha_match={actual_sha == expected_sha256}"
        )


def _list_all_objects(
    os_client: Any,
    namespace: str,
    bucket: str,
    *,
    prefix: str,
) -> list[str]:
    """Paginate through all OCI Object Storage objects under `prefix`."""
    names: list[str] = []
    start: str | None = None
    while True:
        kwargs: dict[str, Any] = {"prefix": prefix}
        if start is not None:
            kwargs["start"] = start
        resp = os_client.list_objects(namespace, bucket, **kwargs)
        data = resp.data
        for obj in data.objects or []:
            names.append(str(obj.name))
        next_start = getattr(data, "next_start_with", None)
        if not next_start:
            break
        start = str(next_start)
    return names


def _fetch_vault_secret(
    *,
    signer: Any,
    region: str,
    vault_id: str,
    secret_name: str,
) -> str:
    import oci

    client = oci.secrets.SecretsClient({"region": region}, signer=signer)
    bundle = client.get_secret_bundle_by_name(
        secret_name=secret_name,
        vault_id=vault_id,
    )
    content = bundle.data.secret_bundle_content.content
    return base64.b64decode(content).decode("utf-8")


def _write_status(status_path: Path, payload: dict[str, Any]) -> None:
    status_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = status_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o644)
    tmp.replace(status_path)


def run_backup(args: argparse.Namespace) -> dict[str, Any]:
    if args.retain < 1:
        raise ValueError(f"--retain must be >= 1, got {args.retain}")

    import oci

    vault_env = _parse_kv_file(args.vault_env)
    prod_env = _parse_kv_file(args.base_env)
    vault_id = vault_env["OCI_VAULT_OCID"]
    region = vault_env["OCI_REGION"]
    pg_host = args.postgres_host or prod_env["POSTGRES_HOST"]
    pg_port = str(args.postgres_port or prod_env.get("POSTGRES_PORT", "5432"))
    pg_db = args.postgres_db or prod_env.get("POSTGRES_DB", "wikime")
    pg_user = args.backup_role

    if not args.gpg_pubkey.is_file():
        raise FileNotFoundError(f"Missing GPG public key: {args.gpg_pubkey}")

    tmpfs_base = _pick_verified_tmpfs_dir()
    stamp = _utc_stamp()
    dump_name = f"wikime-neon-{stamp}.dump.gpg"
    manifest_name = f"wikime-neon-{stamp}.manifest.json"
    dump_obj = f"{args.prefix.rstrip('/')}/{dump_name}"
    manifest_obj = f"{args.prefix.rstrip('/')}/{manifest_name}"

    signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()
    os_client = oci.object_storage.ObjectStorageClient({}, signer=signer)
    namespace = os_client.get_namespace().data
    backup_password = _fetch_vault_secret(
        signer=signer,
        region=region,
        vault_id=vault_id,
        secret_name=args.backup_secret_name,
    )

    tmp_root = Path(tempfile.mkdtemp(prefix="wikime-neon-backup-", dir=str(tmpfs_base)))
    os.chmod(tmp_root, 0o700)
    try:
        pgpass_path = tmp_root / "pgpass"
        pgpass_path.write_text(
            f"{pg_host}:{pg_port}:{pg_db}:{pg_user}:{backup_password}\n",
            encoding="utf-8",
        )
        os.chmod(pgpass_path, 0o600)

        enc_dump = tmp_root / dump_name
        gpg_home = tmp_root / "gnupg"
        gpg_home.mkdir(mode=0o700)
        subprocess.run(
            ["gpg", "--homedir", str(gpg_home), "--batch", "--quiet", "--import", str(args.gpg_pubkey)],
            check=True,
        )

        # Stream pg_dump directly into gpg --encrypt (zero plaintext dump on disk)
        dump_cmd = [
            "podman",
            "run",
            "--rm",
            "-e",
            "PGPASSFILE=/run/pgpass/pgpass",
            "-e",
            "PGSSLMODE=verify-full",
            "-e",
            "PGSSLROOTCERT=system",
            "-v",
            f"{pgpass_path}:/run/pgpass/pgpass:ro,Z",
            args.pg_image,
            "pg_dump",
            "-h",
            pg_host,
            "-p",
            pg_port,
            "-U",
            pg_user,
            "-d",
            pg_db,
            "--format=custom",
            "--no-owner",
            "--no-acl",
        ]
        gpg_cmd = [
            "gpg",
            "--homedir",
            str(gpg_home),
            "--batch",
            "--yes",
            "--trust-model",
            "always",
            "--encrypt",
            "--recipient",
            args.gpg_recipient,
            "--output",
            str(enc_dump),
        ]
        raw_size, raw_sha256 = _stream_dump_to_gpg(dump_cmd, gpg_cmd)
        pgpass_path.unlink(missing_ok=True)
        if raw_size < 1024:
            raise RuntimeError(f"pg_dump output suspiciously small ({raw_size} bytes)")

        enc_size = enc_dump.stat().st_size
        enc_sha256 = _sha256_file(enc_dump)
        manifest = {
            "schema_version": "1.0",
            "task_id": "V1_033",
            "created_utc": stamp,
            "source_host": pg_host,
            "database": pg_db,
            "backup_role": pg_user,
            "pg_client_image": args.pg_image,
            "encryption": "gpg-rsa4096-public-key-only-streamed",
            "tmpfs_verified": True,
            "gpg_recipient": args.gpg_recipient,
            "gpg_fingerprint": args.gpg_fingerprint,
            "object_name": dump_obj,
            "encrypted_size_bytes": enc_size,
            "encrypted_sha256": enc_sha256,
            "plaintext_size_bytes": raw_size,
            "plaintext_sha256": raw_sha256,
            "verification_mode": "download_and_sha256",
            "retention_policy": "delete_marker_with_30d_noncurrent_lifecycle",
        }
        manifest_bytes = (json.dumps(manifest, indent=2) + "\n").encode("utf-8")

        with enc_dump.open("rb") as f:
            os_client.put_object(
                namespace,
                args.bucket,
                dump_obj,
                f,
                content_type="application/octet-stream",
                opc_meta={"sha256": enc_sha256},
            )
        os_client.put_object(
            namespace,
            args.bucket,
            manifest_obj,
            manifest_bytes,
            content_type="application/json",
        )

        # Download back and verify actual stored bytes before ANY pruning
        _verify_remote_download_sha256(
            os_client,
            namespace,
            args.bucket,
            dump_obj,
            expected_size=enc_size,
            expected_sha256=enc_sha256,
        )

        # Paginated retention pruning (delete markers; lifecycle expires non-current versions)
        all_names = _list_all_objects(
            os_client,
            namespace,
            args.bucket,
            prefix=f"{args.prefix.rstrip('/')}/",
        )
        dumps = sorted(
            [name for name in all_names if name.endswith(".dump.gpg")],
            reverse=True,
        )
        pruned: list[str] = []
        for old_dump in dumps[args.retain :]:
            old_manifest = old_dump.replace(".dump.gpg", ".manifest.json")
            os_client.delete_object(namespace, args.bucket, old_dump)
            try:
                os_client.delete_object(namespace, args.bucket, old_manifest)
            except oci.exceptions.ServiceError:
                pass
            pruned.append(old_dump)

        status = {
            "ok": True,
            "last_success_utc": stamp,
            "bucket": args.bucket,
            "namespace": namespace,
            "latest_object": dump_obj,
            "encrypted_size_bytes": enc_size,
            "encrypted_sha256": enc_sha256,
            "plaintext_disk_write": False,
            "tmpfs_verified": True,
            "download_sha256_verified": True,
            "retained_generations": min(len(dumps), args.retain),
            "pruned_count": len(pruned),
        }
        _write_status(args.status_file, status)
        print(json.dumps(status, indent=2))
        return status
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Independent encrypted Neon PG18 backup (V1_033)")
    p.add_argument("--bucket", default="alpha-database-backups")
    p.add_argument("--prefix", default="wikime/neon")
    p.add_argument("--base-env", type=Path, default=Path("/opt/wikime/env/prod.env"))
    p.add_argument("--vault-env", type=Path, default=Path("/opt/wikime/env/oci-vault.env"))
    p.add_argument("--postgres-host", default="")
    p.add_argument("--postgres-port", default="5432")
    p.add_argument("--postgres-db", default="wikime")
    p.add_argument("--backup-role", default="wikime_backup")
    p.add_argument("--backup-secret-name", default="alpha-home-01-wikime-neon-backup-password")
    p.add_argument("--pg-image", default="docker.io/library/postgres:18-alpine")
    p.add_argument("--gpg-pubkey", type=Path, default=Path("/opt/wikime-backup/wikime-backup-public.asc"))
    p.add_argument("--gpg-recipient", default="wikime-backup-recovery@local.invalid")
    p.add_argument("--gpg-fingerprint", default="F5173D3D314EBBC4E68A5A5B7D5F21303476C573")
    p.add_argument("--retain", type=int, default=5)
    p.add_argument("--status-file", type=Path, default=Path("/opt/wikime-backup/status.json"))
    return p


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.retain < 1:
        parser.error("--retain must be >= 1")
    try:
        run_backup(args)
    except Exception as exc:
        err_status = {
            "ok": False,
            "last_failure_utc": _utc_stamp(),
            "error_type": exc.__class__.__name__,
            "error_message": str(exc)[:300],
        }
        try:
            _write_status(args.status_file, err_status)
        except OSError:
            pass
        print(json.dumps(err_status, indent=2), file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
