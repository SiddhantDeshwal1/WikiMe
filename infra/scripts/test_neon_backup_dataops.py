"""Unit tests for hardened DataOps Neon backup runner (V1_033)."""

from __future__ import annotations

import hashlib
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

_SCRIPT_PATH = Path(__file__).resolve().parent / "neon-backup-dataops.py"
_SPEC = importlib.util.spec_from_file_location("neon_backup_dataops", _SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_MOD = importlib.util.module_from_spec(_SPEC)
sys.modules["neon_backup_dataops"] = _MOD
_SPEC.loader.exec_module(_MOD)


class _FakeRawStream:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def stream(self, _chunk_size: int, decode_content: bool = False):
        half = max(1, len(self._payload) // 2)
        yield self._payload[:half]
        yield self._payload[half:]


class _FakeObjectStorage:
    def __init__(self, *, pages: list[tuple[list[str], str | None]], body: bytes = b"") -> None:
        self._pages = list(pages)
        self._calls = 0
        self._body = body

    def get_object(self, _ns: str, _bucket: str, _name: str):
        return SimpleNamespace(data=SimpleNamespace(raw=_FakeRawStream(self._body)))

    def list_objects(self, _ns: str, _bucket: str, prefix: str = "", start: str | None = None):
        objs, nxt = self._pages[self._calls]
        self._calls += 1
        return SimpleNamespace(
            data=SimpleNamespace(
                objects=[SimpleNamespace(name=n) for n in objs],
                next_start_with=nxt,
            )
        )


class NeonBackupDataopsTests(unittest.TestCase):
    def test_retain_rejects_zero_and_negative(self) -> None:
        for bad in ("0", "-3"):
            with self.assertRaises(SystemExit) as ctx:
                _MOD.main(["--retain", bad])
            self.assertEqual(ctx.exception.code, 2)

    def test_mount_fstype_longest_prefix_and_tmpfs_fail_closed(self) -> None:
        fake_mounts = (
            "/dev/sda1 / ext4 rw 0 0\n"
            "tmpfs /dev/shm tmpfs rw,nosuid,nodev 0 0\n"
            "tmpfs /run/user/1001 tmpfs rw,nosuid,nodev 0 0\n"
        )
        self.assertEqual(_MOD._mount_fstype_for_path(Path("/tmp"), fake_mounts), "ext4")
        self.assertEqual(_MOD._mount_fstype_for_path(Path("/dev/shm"), fake_mounts), "tmpfs")
        self.assertEqual(_MOD._mount_fstype_for_path(Path("/run/user/1001/x"), fake_mounts), "tmpfs")

        with tempfile.TemporaryDirectory() as tmp:
            mounts_file = Path(tmp) / "mounts"
            mounts_file.write_text("/dev/sda1 / ext4 rw 0 0\n", encoding="utf-8")
            with self.assertRaises(RuntimeError) as ctx:
                _MOD._pick_verified_tmpfs_dir([tmp], mounts_path=mounts_file)
            self.assertIn("tmpfs", str(ctx.exception))

            mounts_file.write_text(f"tmpfs {tmp} tmpfs rw 0 0\n", encoding="utf-8")
            self.assertEqual(_MOD._pick_verified_tmpfs_dir([tmp], mounts_path=mounts_file), Path(tmp))

    def test_stream_dump_to_gpg_hashes_without_plaintext_file(self) -> None:
        payload = b"PGDMP-synthetic-test-payload-" * 80
        with tempfile.TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "out.enc"
            dump_cmd = [sys.executable, "-c", f"import sys; sys.stdout.buffer.write({payload!r})"]
            # Reverse bytes as deterministic mock encryptor
            enc_cmd = [
                sys.executable,
                "-c",
                f"import sys; open({str(out_file)!r},'wb').write(sys.stdin.buffer.read()[::-1])",
            ]
            size, sha = _MOD._stream_dump_to_gpg(dump_cmd, enc_cmd, chunk_bytes=128)
            self.assertEqual(size, len(payload))
            self.assertEqual(sha, hashlib.sha256(payload).hexdigest())
            self.assertEqual(out_file.read_bytes(), payload[::-1])
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["out.enc"])

    def test_verify_remote_download_detects_corrupt_bytes(self) -> None:
        good = b"encrypted-archive-bytes"
        good_sha = hashlib.sha256(good).hexdigest()
        client_ok = _FakeObjectStorage(pages=[], body=good)
        _MOD._verify_remote_download_sha256(
            client_ok,
            "ns",
            "bucket",
            "obj",
            expected_size=len(good),
            expected_sha256=good_sha,
        )

        client_bad = _FakeObjectStorage(pages=[], body=b"CORRUPTED-archive-bytes")
        with self.assertRaises(RuntimeError) as ctx:
            _MOD._verify_remote_download_sha256(
                client_bad,
                "ns",
                "bucket",
                "obj",
                expected_size=len(good),
                expected_sha256=good_sha,
            )
        self.assertIn("sha_match=False", str(ctx.exception))

    def test_list_all_objects_paginates(self) -> None:
        client = _FakeObjectStorage(
            pages=[
                (["wikime/neon/a.dump.gpg", "wikime/neon/b.dump.gpg"], "tok1"),
                (["wikime/neon/c.dump.gpg"], None),
            ]
        )
        names = _MOD._list_all_objects(client, "ns", "bucket", prefix="wikime/neon/")
        self.assertEqual(
            names,
            [
                "wikime/neon/a.dump.gpg",
                "wikime/neon/b.dump.gpg",
                "wikime/neon/c.dump.gpg",
            ],
        )

    def test_run_backup_aborts_before_pruning_on_bad_download(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pub = Path(tmp) / "pub.asc"
            pub.write_text("dummy", encoding="utf-8")
            args = _MOD.build_parser().parse_args(
                [
                    "--retain",
                    "0",
                    "--gpg-pubkey",
                    str(pub),
                    "--status-file",
                    str(Path(tmp) / "status.json"),
                ]
            )
            with self.assertRaises(ValueError):
                _MOD.run_backup(args)


if __name__ == "__main__":
    unittest.main()
