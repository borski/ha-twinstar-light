"""Repository hygiene checks ensuring no real hardware identifiers leak into the repo."""

from __future__ import annotations

import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _forbidden_needles() -> list[tuple[str, str]]:
    """Build forbidden identifier strings dynamically so literals never appear in source."""
    mac_octets = tuple(f"{byte:02x}" for byte in (0x94, 0x51, 0xDC, 0x73, 0xEF, 0xFE))
    uuid_parts = ("4d", "2b", "b5", "82")
    return [
        ("real device MAC (colon)", ":".join(mac_octets)),
        ("real device MAC (hyphen)", "-".join(mac_octets)),
        ("real device MAC (underscore)", "_".join(mac_octets)),
        ("real device MAC (stripped)", "".join(mac_octets)),
        ("CoreBluetooth UUID fragment", "".join(uuid_parts)),
        ("CoreBluetooth UUID fragment (hyphenated)", f"{uuid_parts[0]}{uuid_parts[1]}-{uuid_parts[2]}{uuid_parts[3]}"),
    ]


def _repo_files() -> list[Path]:
    """Return tracked files (plus untracked non-ignored files) via git ls-files."""
    tracked = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
    ).stdout
    untracked = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard", "-z"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
    ).stdout
    rel_paths = {
        entry.decode("utf-8")
        for blob in (tracked, untracked)
        for entry in blob.split(b"\x00")
        if entry
    }
    return sorted(REPO_ROOT / rel for rel in rel_paths if (REPO_ROOT / rel).is_file())


def test_no_real_hardware_identifiers_in_repo() -> None:
    """Ensure no real device MAC address or CoreBluetooth UUID appears in any repo file."""
    files = _repo_files()
    assert files, "Expected at least one file in repository"

    needles = _forbidden_needles()
    violations: list[str] = []

    for path in files:
        content = path.read_bytes().decode("utf-8", errors="ignore").lower()
        rel = path.relative_to(REPO_ROOT)
        for label, needle in needles:
            if needle in content:
                violations.append(f"{rel}: matched forbidden {label}")

    assert not violations, "Forbidden hardware identifiers found:\n" + "\n".join(violations)
