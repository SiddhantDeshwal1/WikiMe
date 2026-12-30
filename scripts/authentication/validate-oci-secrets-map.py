#!/usr/bin/env python3
"""Validate OCI secret naming conventions and active mapping consistency.

Python 3.9+ standard library only. Importable (`validate_secret_name`,
`validate_mapping`) and runnable as a CLI defaulting to repository paths.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

STRICT_CHARS_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
ALPHA_GLOBAL_RE = re.compile(r"^alpha-global-[a-z0-9]+(?:-[a-z0-9]+)*$")
VERSION_SUFFIX_RE = re.compile(r"-v[0-9]+$")
IDENT_RE = re.compile(r"^[a-z][a-z0-9]*$")
TWO_DIGIT_RE = re.compile(r"^[0-9]{2}$")
ENV_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
VALID_TARGETS = frozenset(
    {"migrate", "backend", "worker", "postgres", "web", "ai", "knowledge_worker", "qdrant"}
)
VALID_POSTGRES_PROVIDERS = frozenset({"local", "neon"})
VALID_QDRANT_PROVIDERS = frozenset({"local", "cloud"})
VALID_NEON_SSLMODES = frozenset({"require", "verify-ca", "verify-full"})

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_MAP_PATH = REPO_ROOT / "infra" / "config" / "oci-secrets.json"
DEFAULT_MAIN_YML_PATH = REPO_ROOT / "infra" / "ansible" / "group_vars" / "all" / "main.yml"


def validate_secret_name(name: str) -> None:
    """Validate an OCI Vault secret name against WikiMe/Alpha naming rules.

    Raises ValueError with a descriptive message if any rule is violated.
    """
    if not isinstance(name, str) or not name:
        raise ValueError("Secret name must be a non-empty string.")

    if not STRICT_CHARS_RE.fullmatch(name):
        raise ValueError(
            f"Secret name '{name}' must use strictly lowercase alphanumeric characters "
            "and single hyphens (no uppercase, underscores, spaces, or '--')."
        )

    if name == "global" or name.startswith("global-"):
        raise ValueError(
            f"Secret name '{name}' uses bare 'global-*' without a namespace; "
            "use 'alpha-global-<rest>'."
        )

    if VERSION_SUFFIX_RE.search(name):
        raise ValueError(
            f"Secret name '{name}' must not end with a version suffix ('-v1', '-v2', etc.)."
        )

    segments = name.split("-")
    if "pass" in segments:
        raise ValueError(
            f"Secret name '{name}' uses abbreviated '-pass'; use '-password'."
        )

    if ALPHA_GLOBAL_RE.fullmatch(name):
        return

    # Otherwise must match <ns>-<role>-<2-digit-index>-<app>-<rest>
    if len(segments) >= 3 and ("server" in (segments[1], segments[2])):
        raise ValueError(
            f"Secret name '{name}' must not include redundant 'server' in the compute host segment."
        )

    if len(segments) < 5:
        raise ValueError(
            f"Secret name '{name}' must match 'alpha-global-<rest>' or "
            "'<ns>-<role>-<2-digit-index>-<app>-<rest>'."
        )

    ns, role, index, app = segments[0], segments[1], segments[2], segments[3]
    if not IDENT_RE.fullmatch(ns) or not IDENT_RE.fullmatch(role) or not IDENT_RE.fullmatch(app):
        raise ValueError(
            f"Secret name '{name}' has invalid namespace/role/app segment; "
            "expected '<ns>-<role>-<2-digit-index>-<app>-<rest>'."
        )

    if not TWO_DIGIT_RE.fullmatch(index):
        raise ValueError(
            f"Secret name '{name}' must use a 2-digit host index (e.g. '01'), got '{index}'."
        )


def _strip_yaml_comment(raw: str) -> str:
    in_single = False
    in_double = False
    for idx, ch in enumerate(raw):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            return raw[:idx]
    return raw


def parse_ansible_main_yml(main_yml_path: Path) -> dict[str, str]:
    """Parse top-level scalar key-value pairs from Ansible group_vars/all/main.yml."""
    if not main_yml_path.is_file():
        raise ValueError(f"Ansible vars file not found: {main_yml_path}")

    values: dict[str, str] = {}
    with main_yml_path.open("r", encoding="utf-8") as fh:
        for raw_line in fh:
            line = _strip_yaml_comment(raw_line.rstrip("\r\n")).strip()
            if not line or line == "---" or line.startswith("- "):
                continue
            if ":" not in line:
                continue
            key, val = line.split(":", 1)
            key = key.strip()
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                continue
            val = val.strip()
            if len(val) >= 2 and (
                (val.startswith('"') and val.endswith('"'))
                or (val.startswith("'") and val.endswith("'"))
            ):
                val = val[1:-1]
            values[key] = val
    return values


def _validate_single_when_clause(
    env_key: str,
    rule: str,
    expr: str,
    main_vars: dict[str, str],
    main_yml_path: Path,
) -> tuple[bool, list[str]]:
    errors: list[str] = []
    if "=" not in expr:
        return False, [f"Secret '{env_key}' has invalid conditional rule '{rule}'."]
    flag_key, expected = expr.split("=", 1)
    flag_key = flag_key.strip()
    expected_norm = expected.strip().lower()
    if not ENV_KEY_RE.fullmatch(flag_key) or not expected_norm:
        return False, [f"Secret '{env_key}' has invalid conditional rule '{rule}'."]
    if flag_key == "POSTGRES_PROVIDER" and expected_norm not in VALID_POSTGRES_PROVIDERS:
        return False, [
            f"Secret '{env_key}' has invalid POSTGRES_PROVIDER value "
            f"'{expected.strip()}' in rule '{rule}'."
        ]
    if flag_key == "QDRANT_PROVIDER" and expected_norm not in VALID_QDRANT_PROVIDERS:
        return False, [
            (
                f"Secret '{env_key}' has invalid QDRANT_PROVIDER value "
                f"'{expected.strip()}' in rule '{rule}'."
            )
        ]

    ansible_var = f"wikime_{flag_key.lower()}"
    if ansible_var not in main_vars:
        if flag_key == "QDRANT_PROVIDER":
            actual_norm = "local"
            if actual_norm != expected_norm:
                errors.append(
                    f"Secret '{env_key}' is inactive: '{ansible_var}' defaults to "
                    f"'local' when omitted in {main_yml_path} (expected '{expected.strip()}')."
                )
                return False, errors
            return True, errors
        errors.append(
            f"Secret '{env_key}' requires '{flag_key}={expected.strip()}', "
            f"but '{ansible_var}' is not defined in {main_yml_path}."
        )
        return False, errors

    actual_norm = main_vars[ansible_var].strip().lower()
    if actual_norm != expected_norm:
        errors.append(
            f"Secret '{env_key}' is inactive: '{ansible_var}' is "
            f"'{main_vars[ansible_var]}' in {main_yml_path} (expected '{expected.strip()}')."
        )
        return False, errors
    return True, errors


def _validate_required_rule(
    env_key: str,
    rule: Any,
    main_vars: dict[str, str],
    main_yml_path: Path,
) -> list[str]:
    errors: list[str] = []
    if not isinstance(rule, str) or not rule.strip():
        return [f"Secret '{env_key}' has missing or invalid 'required' rule."]

    normalized = rule.strip()
    if normalized in ("always", "optional"):
        return errors

    if normalized.startswith("when_nonempty:"):
        target_key = normalized[len("when_nonempty:") :].strip()
        if not ENV_KEY_RE.fullmatch(target_key):
            errors.append(f"Secret '{env_key}' has invalid when_nonempty key '{target_key}'.")
        return errors

    if normalized.startswith("when:"):
        _matched, clause_errors = _validate_single_when_clause(
            env_key, rule, normalized[len("when:") :], main_vars, main_yml_path
        )
        return clause_errors

    if normalized.startswith("when_any:"):
        raw_exprs = normalized[len("when_any:") :]
        exprs = [part.strip() for part in raw_exprs.split(",") if part.strip()]
        if not exprs:
            return [f"Secret '{env_key}' has invalid conditional rule '{rule}'."]
        any_matched = False
        clause_errors_all: list[str] = []
        for expr in exprs:
            matched, clause_errors = _validate_single_when_clause(
                env_key, rule, expr, main_vars, main_yml_path
            )
            if any("invalid " in e or "is not defined" in e for e in clause_errors):
                return clause_errors
            if matched:
                any_matched = True
            else:
                clause_errors_all.extend(clause_errors)
        return [] if any_matched else clause_errors_all

    return [f"Secret '{env_key}' has unsupported 'required' rule '{rule}'."]


def validate_mapping(map_path: Path | str, main_yml_path: Path | str) -> None:
    """Validate oci-secrets.json structure, secret names, and active flags.

    Raises ValueError if any validation check fails.
    """
    map_file = Path(map_path)
    main_file = Path(main_yml_path)

    if not map_file.is_file():
        raise ValueError(f"Mapping file not found: {map_file}")

    try:
        with map_file.open("r", encoding="utf-8") as fh:
            mapping = json.load(fh)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in {map_file}: {exc}") from exc

    if not isinstance(mapping, dict):
        raise ValueError(f"Mapping root in {map_file} must be a JSON object.")

    main_vars = parse_ansible_main_yml(main_file)
    errors: list[str] = []

    raw_provider = main_vars.get("wikime_postgres_provider", "local")
    active_provider = raw_provider.strip().lower() or "local"
    if active_provider not in VALID_POSTGRES_PROVIDERS:
        errors.append(
            f"Invalid 'wikime_postgres_provider' value '{raw_provider}' in {main_file} "
            "(expected 'local' or 'neon')."
        )
        active_provider = "local"

    raw_qdrant_provider = main_vars.get("wikime_qdrant_provider", "local")
    active_qdrant_provider = raw_qdrant_provider.strip().lower() or "local"
    if active_qdrant_provider not in VALID_QDRANT_PROVIDERS:
        errors.append(
            f"Invalid 'wikime_qdrant_provider' value '{raw_qdrant_provider}' in {main_file} "
            "(expected 'local' or 'cloud')."
        )
        active_qdrant_provider = "local"

    qdrant_enabled = main_vars.get("wikime_qdrant_enabled", "false").strip().lower() == "true"
    qdrant_url = main_vars.get("wikime_qdrant_url", "").strip()
    if active_qdrant_provider == "cloud":
        parsed_qdrant = urlparse(qdrant_url)
        if not qdrant_url.startswith("https://") or not parsed_qdrant.netloc:
            errors.append(
                f"Invalid 'wikime_qdrant_url' '{qdrant_url}' in {main_file}: "
                "must start with 'https://' and include a host when wikime_qdrant_provider is 'cloud'."
            )

    if mapping.get("schema_version") != 1:
        errors.append("Top-level 'schema_version' must be integer 1.")

    for meta_key in ("vault_id_env", "region_env"):
        val = mapping.get(meta_key)
        if not isinstance(val, str) or not ENV_KEY_RE.fullmatch(val.strip()):
            errors.append(f"Top-level '{meta_key}' must be a valid env var name.")

    secrets = mapping.get("secrets")
    if not isinstance(secrets, dict) or not secrets:
        errors.append("Top-level 'secrets' must be a non-empty JSON object.")
        secrets = {}

    derived = mapping.get("derived")
    if not isinstance(derived, dict):
        errors.append("Top-level 'derived' must be a JSON object.")
        derived = {}

    seen_secret_names: dict[str, str] = {}
    for env_key, spec in secrets.items():
        if not isinstance(env_key, str) or not ENV_KEY_RE.fullmatch(env_key):
            errors.append(f"Invalid secret env key '{env_key}'.")
            continue
        if not isinstance(spec, dict):
            errors.append(f"Secret entry '{env_key}' must be a JSON object.")
            continue

        secret_name = spec.get("secret_name")
        if not isinstance(secret_name, str):
            errors.append(f"Secret '{env_key}' is missing string 'secret_name'.")
        else:
            try:
                validate_secret_name(secret_name)
            except ValueError as exc:
                errors.append(f"{env_key}: {exc}")
            if secret_name in seen_secret_names:
                errors.append(
                    f"Duplicate secret_name '{secret_name}' for '{env_key}' "
                    f"and '{seen_secret_names[secret_name]}'."
                )
            else:
                seen_secret_names[secret_name] = env_key

        targets = spec.get("targets")
        if not isinstance(targets, list) or not targets or not all(
            isinstance(t, str) and t in VALID_TARGETS for t in targets
        ):
            errors.append(
                f"Secret '{env_key}' must define non-empty 'targets' from {sorted(VALID_TARGETS)}."
            )
        else:
            if active_provider == "neon" and "postgres" in targets:
                errors.append(
                    f"Secret '{env_key}' must not target 'postgres' when "
                    "wikime_postgres_provider is 'neon'."
                )
            if active_qdrant_provider == "cloud" and "qdrant" in targets:
                errors.append(
                    f"Secret '{env_key}' must not target 'qdrant' when "
                    "wikime_qdrant_provider is 'cloud'."
                )

        errors.extend(
            _validate_required_rule(env_key, spec.get("required"), main_vars, main_file)
        )

    if active_qdrant_provider == "cloud" and qdrant_enabled:
        qdrant_spec = secrets.get("QDRANT_API_KEY")
        if not isinstance(qdrant_spec, dict):
            errors.append(
                f"Active secret 'QDRANT_API_KEY' is required in {map_file} "
                "when wikime_qdrant_enabled is 'true' and wikime_qdrant_provider is 'cloud'."
            )
        else:
            q_req = str(qdrant_spec.get("required") or "").strip().lower()
            if q_req == "optional":
                errors.append(
                    "Secret 'QDRANT_API_KEY' must be active (not 'optional') "
                    "when wikime_qdrant_enabled is 'true' and wikime_qdrant_provider is 'cloud'."
                )

    for derived_key, spec in derived.items():
        if not isinstance(derived_key, str) or not ENV_KEY_RE.fullmatch(derived_key):
            errors.append(f"Invalid derived env key '{derived_key}'.")
            continue
        if not isinstance(spec, dict) or not spec.get("type"):
            errors.append(f"Derived entry '{derived_key}' must define 'type'.")
            continue

        if spec.get("type") == "postgres_url":
            derived_targets = spec.get("targets")
            if not isinstance(derived_targets, list) or not derived_targets or not all(
                isinstance(t, str) and t in VALID_TARGETS for t in derived_targets
            ):
                errors.append(
                    f"Derived '{derived_key}' must define non-empty 'targets' from "
                    f"{sorted(VALID_TARGETS)}."
                )
                derived_targets = []

            if "host_default" in spec and (
                not isinstance(spec["host_default"], str) or not spec["host_default"].strip()
            ):
                errors.append(f"Derived '{derived_key}' has invalid 'host_default'.")

            if "port_default" in spec:
                port_val = spec["port_default"]
                if isinstance(port_val, bool) or not isinstance(port_val, int) or not (1 <= port_val <= 65535):
                    errors.append(f"Derived '{derived_key}' has invalid 'port_default'.")

            for ref_key in ("password_key", "app_password_key", "migrate_password_key"):
                if ref_key in spec:
                    ref_val = spec[ref_key]
                    if not isinstance(ref_val, str) or not ENV_KEY_RE.fullmatch(ref_val):
                        errors.append(f"Derived '{derived_key}' has invalid '{ref_key}'.")

            if "sslmode_default" in spec and not isinstance(spec["sslmode_default"], str):
                errors.append(f"Derived '{derived_key}' has invalid 'sslmode_default'.")

            if active_provider == "neon":
                if "postgres" in derived_targets:
                    errors.append(
                        f"Derived '{derived_key}' must not target 'postgres' when "
                        "wikime_postgres_provider is 'neon'."
                    )
                if "sslmode_default" in spec and isinstance(spec["sslmode_default"], str):
                    sslmode_norm = spec["sslmode_default"].strip().lower()
                    if sslmode_norm not in VALID_NEON_SSLMODES:
                        errors.append(
                            f"Derived '{derived_key}' has insecure or invalid 'sslmode_default' "
                            f"'{spec['sslmode_default']}' for neon."
                        )

                app_pw_key = spec.get("app_password_key") or "NEON_APP_PASSWORD"
                migrate_pw_key = spec.get("migrate_password_key") or "NEON_MIGRATE_PASSWORD"

                app_role_targets = ("backend", "worker", "ai", "knowledge_worker")
                if any(t in derived_targets for t in app_role_targets) and isinstance(app_pw_key, str):
                    if app_pw_key not in secrets:
                        errors.append(
                            f"Derived '{derived_key}' requires active secret '{app_pw_key}' "
                            "for neon app targets."
                        )
                    elif isinstance(secrets.get(app_pw_key), dict):
                        app_targets = secrets[app_pw_key].get("targets") or []
                        bad_targets = [
                            t for t in app_targets if t in ("migrate", "web", "postgres", "qdrant")
                        ]
                        if bad_targets:
                            errors.append(
                                f"Secret '{app_pw_key}' must not target {bad_targets} in neon mode."
                            )

                if "migrate" in derived_targets and isinstance(migrate_pw_key, str):
                    if migrate_pw_key not in secrets:
                        errors.append(
                            f"Derived '{derived_key}' requires active secret '{migrate_pw_key}' "
                            "for neon migrate target."
                        )
                    elif isinstance(secrets.get(migrate_pw_key), dict):
                        mig_targets = secrets[migrate_pw_key].get("targets") or []
                        bad_targets = [
                            t
                            for t in mig_targets
                            if t in ("backend", "worker", "web", "postgres", "ai", "knowledge_worker", "qdrant")
                        ]
                        if bad_targets:
                            errors.append(
                                f"Secret '{migrate_pw_key}' must not target {bad_targets} in neon mode."
                            )
            else:
                pw_key = spec.get("password_key") or "POSTGRES_PASSWORD"
                if isinstance(pw_key, str) and pw_key not in secrets:
                    errors.append(
                        f"Derived '{derived_key}' requires active secret '{pw_key}' for local provider."
                    )

    secret_keys = mapping.get("secret_keys")
    if not isinstance(secret_keys, list) or not all(
        isinstance(k, str) and ENV_KEY_RE.fullmatch(k) for k in secret_keys
    ):
        errors.append("Top-level 'secret_keys' must be a list of env var names.")
    else:
        if len(set(secret_keys)) != len(secret_keys):
            errors.append("Top-level 'secret_keys' contains duplicate keys.")
        expected_keys = set(secrets.keys()) | set(derived.keys())
        actual_keys = set(secret_keys)
        missing = sorted(expected_keys - actual_keys)
        extra = sorted(actual_keys - expected_keys)
        if missing:
            errors.append(f"Top-level 'secret_keys' is missing active key(s): {', '.join(missing)}.")
        if extra:
            errors.append(
                f"Top-level 'secret_keys' contains inactive/unknown key(s): {', '.join(extra)}."
            )

    web_allowed_keys = mapping.get("web_allowed_keys")
    if not isinstance(web_allowed_keys, list) or not all(
        isinstance(k, str) and ENV_KEY_RE.fullmatch(k) for k in web_allowed_keys
    ):
        errors.append("Top-level 'web_allowed_keys' must be a list of env var names.")
    elif isinstance(secret_keys, list):
        overlap = sorted(set(web_allowed_keys) & set(secret_keys))
        if overlap:
            errors.append(
                f"'web_allowed_keys' must not contain secret keys: {', '.join(overlap)}."
            )

    if errors:
        raise ValueError("\n".join(errors))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate OCI Vault secret naming and active mapping consistency."
    )
    parser.add_argument(
        "--map",
        type=Path,
        default=DEFAULT_MAP_PATH,
        help=f"Path to oci-secrets.json (default: {DEFAULT_MAP_PATH})",
    )
    parser.add_argument(
        "--main-yml",
        type=Path,
        default=DEFAULT_MAIN_YML_PATH,
        help=f"Path to Ansible group_vars/all/main.yml (default: {DEFAULT_MAIN_YML_PATH})",
    )
    args = parser.parse_args(argv)

    try:
        validate_mapping(args.map, args.main_yml)
    except ValueError as exc:
        for line in str(exc).splitlines():
            print(f"ERROR: {line}", file=sys.stderr)
        return 1

    with args.map.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    print(f"OK: validated {len(data.get('secrets', {}))} active OCI secret(s) in {args.map}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
