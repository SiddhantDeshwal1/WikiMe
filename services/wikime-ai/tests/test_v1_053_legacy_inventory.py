"""Pure unit tests for V1_053 read-only legacy item inventory CLI."""

from __future__ import annotations

import importlib.util
import os
import pathlib
import re
import subprocess
import sys
import uuid
from typing import Any

import pytest

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
_SCRIPT_PATH = (
    _REPO_ROOT / "services" / "wikime-ai" / "scripts" / "inventory_legacy_items.py"
)

_FORBIDDEN_WRITE_KEYWORDS = re.compile(
    r"\b(INSERT|UPDATE|DELETE|ALTER|DROP|TRUNCATE|CREATE|GRANT|REVOKE|MERGE|COPY)\b",
    re.IGNORECASE,
)

_SENSITIVE_KEYS = frozenset(
    {
        "extracted_text",
        "title",
        "summary",
        "exact_text",
        "content",
        "raw_text_input",
    }
)


def _load_inventory_module() -> Any:
    spec = importlib.util.spec_from_file_location("inventory_legacy_items", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["inventory_legacy_items"] = module
    spec.loader.exec_module(module)
    return module


def test_sql_is_strictly_select_only() -> None:
    mod = _load_inventory_module()
    sql: str = mod.LEGACY_INVENTORY_SQL
    stripped = sql.strip()
    assert stripped.upper().startswith("SELECT")
    assert ";" not in stripped
    assert _FORBIDDEN_WRITE_KEYWORDS.search(stripped) is None


def test_report_redacts_sensitive_content_keys() -> None:
    mod = _load_inventory_module()
    mock_row = {
        "item_id": uuid.uuid4(),
        "workspace_id": uuid.uuid4(),
        "user_id": uuid.uuid4(),
        "current_version_id": uuid.uuid4(),
        "lifecycle_status": "INDEXED",
        "source_kind": "file",
        "extracted_text_chars": 42,
        "extracted_text_non_empty": True,
        "memory_chunks_count": 3,
        "has_source_revision": False,
        "source_revision_count": 0,
        # Sensitive fields that must never appear in output:
        "extracted_text": "SECRET NOTE BODY",
        "title": "SECRET TITLE",
        "summary": "SECRET SUMMARY",
        "exact_text": "SECRET EXACT",
        "content": "SECRET CONTENT",
        "raw_text_input": "SECRET RAW INPUT",
    }
    report = mod.build_inventory_report([mock_row], only_missing_revisions=True)
    assert len(report["items"]) == 1
    item = report["items"][0]
    assert set(item.keys()) == set(mod.ALLOWED_ITEM_FIELDS)
    assert _SENSITIVE_KEYS.isdisjoint(item.keys())
    serialized = repr(report)
    for secret_val in (
        "SECRET NOTE BODY",
        "SECRET TITLE",
        "SECRET SUMMARY",
        "SECRET EXACT",
        "SECRET CONTENT",
        "SECRET RAW INPUT",
    ):
        assert secret_val not in serialized


def test_empty_whitespace_and_non_empty_classification() -> None:
    mod = _load_inventory_module()
    rows = [
        # Empty text, missing revision -> blocked
        {
            "item_id": "item-empty",
            "workspace_id": "ws-1",
            "user_id": "user-1",
            "current_version_id": "ver-1",
            "lifecycle_status": "INDEXED",
            "source_kind": "pasted_text",
            "extracted_text_chars": 0,
            "extracted_text_non_empty": False,
            "memory_chunks_count": 0,
            "has_source_revision": False,
            "source_revision_count": 0,
            "extracted_text": "",
        },
        # Whitespace-only text (fallback derivation without precomputed flags) -> blocked
        {
            "item_id": "item-ws",
            "workspace_id": "ws-1",
            "user_id": "user-1",
            "current_version_id": "ver-2",
            "lifecycle_status": "INDEXED",
            "source_kind": "pasted_text",
            "memory_chunks_count": 0,
            "has_source_revision": False,
            "source_revision_count": 0,
            "extracted_text": "   \t\n  ",
        },
        # Non-empty text, missing revision -> eligible
        {
            "item_id": "item-ok",
            "workspace_id": "ws-1",
            "user_id": "user-1",
            "current_version_id": "ver-3",
            "lifecycle_status": "INDEXED",
            "source_kind": "file",
            "extracted_text_chars": 120,
            "extracted_text_non_empty": True,
            "memory_chunks_count": 4,
            "has_source_revision": False,
            "source_revision_count": 0,
        },
        # Non-empty text, HAS revision -> excluded when only_missing_revisions=True
        {
            "item_id": "item-has-rev",
            "workspace_id": "ws-1",
            "user_id": "user-1",
            "current_version_id": "ver-4",
            "lifecycle_status": "INDEXED",
            "source_kind": "file",
            "extracted_text_chars": 88,
            "extracted_text_non_empty": True,
            "memory_chunks_count": 2,
            "has_source_revision": True,
            "source_revision_count": 1,
        },
    ]

    missing_only = mod.build_inventory_report(rows, only_missing_revisions=True)
    assert missing_only["total_items_scanned"] == 4
    assert missing_only["missing_revision_count"] == 3
    assert missing_only["reconstruction_eligible_count"] == 1
    assert missing_only["blocked_empty_text_count"] == 2
    by_id = {item["item_id"]: item for item in missing_only["items"]}
    assert set(by_id.keys()) == {"item-empty", "item-ws", "item-ok"}
    assert by_id["item-empty"]["reconstruction_eligible"] is False
    assert by_id["item-empty"]["extracted_text_non_empty"] is False
    assert by_id["item-ws"]["reconstruction_eligible"] is False
    assert by_id["item-ws"]["extracted_text_non_empty"] is False
    assert by_id["item-ws"]["extracted_text_chars"] == 7
    assert by_id["item-ok"]["reconstruction_eligible"] is True
    assert by_id["item-ok"]["extracted_text_non_empty"] is True
    assert all(_SENSITIVE_KEYS.isdisjoint(item.keys()) for item in missing_only["items"])

    all_items = mod.build_inventory_report(rows, only_missing_revisions=False)
    assert all_items["total_items_scanned"] == 4
    assert all_items["missing_revision_count"] == 3
    assert all_items["reconstruction_eligible_count"] == 2
    assert all_items["blocked_empty_text_count"] == 2
    assert len(all_items["items"]) == 4


def test_argparse_flags() -> None:
    mod = _load_inventory_module()
    parser = mod.build_parser()

    ws = str(uuid.uuid4())
    default_args = parser.parse_args([])
    assert default_args.only_missing_revisions is True
    assert default_args.workspace_id is None

    explicit_true = parser.parse_args(
        ["--workspace-id", ws, "--only-missing-revisions"]
    )
    assert explicit_true.workspace_id == ws
    assert explicit_true.only_missing_revisions is True

    explicit_false = parser.parse_args(
        ["--workspace-id", ws, "--no-only-missing-revisions"]
    )
    assert explicit_false.workspace_id == ws
    assert explicit_false.only_missing_revisions is False


def test_missing_postgres_url_exits_2_without_leaking_env() -> None:
    env = {
        k: v
        for k, v in os.environ.items()
        if k != "POSTGRES_URL"
    }
    secret_sentinel = "SUPER_SECRET_SENTINEL_98765"
    env["UNRELATED_SECRET"] = secret_sentinel
    proc = subprocess.run(
        [sys.executable, str(_SCRIPT_PATH)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert "postgres-url" in proc.stderr.lower()
    assert secret_sentinel not in proc.stderr
    assert secret_sentinel not in proc.stdout


def test_invalid_workspace_id_exits_2() -> None:
    mod = _load_inventory_module()
    rc = mod.main(
        ["--postgres-url", "postgresql://user:pass@localhost/db", "--workspace-id", "not-a-uuid"]
    )
    assert rc == 2


def test_query_error_does_not_leak_dsn(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_inventory_module()
    secret_dsn = "postgresql://alice:s3cr3t_p4ss@db.example.com/wikime"

    async def _boom(postgres_url: str, *, workspace_id: uuid.UUID | None = None) -> list[dict[str, Any]]:
        raise RuntimeError(f"connection failed for {postgres_url}")

    monkeypatch.setattr(mod, "fetch_inventory_rows", _boom)
    rc = mod.main(["--postgres-url", secret_dsn])
    captured = capsys.readouterr()
    assert rc == 1
    assert captured.out == ""
    assert secret_dsn not in captured.err
    assert "s3cr3t_p4ss" not in captured.err
    assert "RuntimeError" in captured.err
