#!/usr/bin/env python3
"""Sync nanokit's portable Codex config and shared agent files (Claude Code, Codex, Antigravity) into $HOME."""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import shutil
import sys
from pathlib import Path

NANOKIT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_SOURCE = NANOKIT_ROOT / "codex" / "config.toml"
RULES_SOURCE = NANOKIT_ROOT / "codex" / "rules"
INSTRUCTIONS_SOURCE = NANOKIT_ROOT / "claude" / "AGENTS.md"
SKILLS_SOURCE = NANOKIT_ROOT / "claude" / "skills"
SETTINGS_SOURCE = NANOKIT_ROOT / "claude" / "settings.json"
ANTIGRAVITY_SOURCE = NANOKIT_ROOT / "antigravity"
ANTIGRAVITY_HOOKS_SOURCE = ANTIGRAVITY_SOURCE / "hooks.json"
KEY_RE = re.compile(r"^([A-Za-z0-9_-]+)\s*=")
SECTION_RE = re.compile(r"^\s*\[")
# Hook commands that another app installs into the live settings.json and owns.
# Orca (stablyai/orca) re-adds its agent-status hooks only at app start, so
# dropping them here leaves Orca blind to Claude's state until it restarts.
EXTERNAL_HOOK_MARKERS = ("agent-hooks/claude-hook.sh",)


class SyncConflict(RuntimeError):
    pass


def home_path() -> Path:
    override = os.environ.get("NANOKIT_SYNC_HOME")
    if override:
        return Path(override).expanduser()
    return Path(os.path.expanduser("~"))


def codex_home() -> Path:
    override = os.environ.get("CODEX_HOME")
    return Path(os.path.expanduser(override)) if override else home_path() / ".codex"


def antigravity_config_dir() -> Path:
    """Global customization folder the Antigravity CLI and app share (rules, skills, hooks, MCP)."""
    return home_path() / ".gemini" / "config"


def live_config_path() -> Path:
    return codex_home() / "config.toml"


def managed_lines() -> dict[str, str]:
    managed: dict[str, str] = {}
    for raw in CONFIG_SOURCE.read_text().splitlines():
        match = KEY_RE.match(raw)
        if match:
            managed[match.group(1)] = raw
    if not managed:
        raise SyncConflict(f"no top-level keys found in {CONFIG_SOURCE}")
    return managed


def upsert(live_text: str, managed: dict[str, str]) -> str:
    lines = live_text.splitlines()
    section_start = next(
        (index for index, line in enumerate(lines) if SECTION_RE.match(line)), len(lines)
    )
    remaining = dict(managed)
    for index in range(section_start):
        match = KEY_RE.match(lines[index])
        if match and match.group(1) in remaining:
            lines[index] = remaining.pop(match.group(1))

    insert_at = section_start
    while insert_at > 0 and lines[insert_at - 1].strip() == "":
        insert_at -= 1
    for key in managed:
        if key in remaining:
            lines.insert(insert_at, remaining[key])
            insert_at += 1
    return "\n".join(lines) + "\n"


def config_change() -> tuple[Path, str, str]:
    live = live_config_path()
    old_text = live.read_text() if live.exists() else ""
    new_text = upsert(old_text, managed_lines()) if live.exists() else CONFIG_SOURCE.read_text()
    return live, old_text, new_text


def is_external_hook(entry: object) -> bool:
    if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
        return False
    commands = [h.get("command") for h in entry["hooks"] if isinstance(h, dict)]
    return any(
        isinstance(command, str) and marker in command
        for command in commands
        for marker in EXTERNAL_HOOK_MARKERS
    )


def with_external_hooks(source_hooks: dict, live_hooks: object) -> dict:
    """Return nanokit's hooks plus the live entries an external app owns.

    Each external entry keeps its event and goes after nanokit's entries, where
    its owner appends it, so the owner and this sync agree byte for byte and
    neither rewrites the file again.
    """
    hooks = {event: list(entries) for event, entries in source_hooks.items()}
    if not isinstance(live_hooks, dict):
        return hooks
    for event, entries in live_hooks.items():
        for entry in entries if isinstance(entries, list) else []:
            if is_external_hook(entry):
                hooks.setdefault(event, []).append(entry)
    return hooks


def settings_change() -> tuple[Path, str, str] | None:
    """Reflect nanokit's settings.json into ~/.claude/settings.json.

    Claude Code owns this file at runtime -- it rewrites it (via atomic replace)
    to persist in-app setting changes and to reorder keys -- so it cannot be a
    dotter symlink: the app's rewrite would clobber the link with a regular file.
    Instead nanokit is the source of truth for the top-level keys it declares,
    and any top-level key present only in the live file (app-added runtime state)
    is preserved. Consequence: in-app changes to a managed key reset to nanokit's
    value on the next sync; to make one stick, edit nanokit's settings.json.
    Hook entries another app owns (EXTERNAL_HOOK_MARKERS) survive alongside
    nanokit's hooks.
    """
    if not SETTINGS_SOURCE.exists():
        return None
    live = home_path() / ".claude" / "settings.json"
    try:
        source_obj = json.loads(SETTINGS_SOURCE.read_text())
    except ValueError as exc:
        raise SyncConflict(f"invalid JSON in {SETTINGS_SOURCE}: {exc}") from exc

    live_obj: dict = {}
    is_symlink = live.is_symlink()
    if live.exists() and not is_symlink:
        try:
            live_obj = json.loads(live.read_text())
        except (OSError, ValueError):
            live_obj = {}

    merged = dict(source_obj)  # nanokit keys win, in nanokit's order
    for key, value in live_obj.items():
        if key not in merged:  # preserve app-only top-level keys
            merged[key] = value
    if isinstance(source_obj.get("hooks"), dict):
        merged["hooks"] = with_external_hooks(source_obj["hooks"], live_obj.get("hooks"))

    new_text = json.dumps(merged, indent=2, ensure_ascii=False) + "\n"
    # Empty old_text when the path is still a symlink guarantees old != new, so
    # the first sync flips ownership from the symlink to a managed regular file.
    old_text = live.read_text() if (live.exists() and not is_symlink) else ""
    return live, old_text, new_text


def antigravity_hooks_change() -> tuple[Path, str, str]:
    """Merge nanokit's named Antigravity hooks into ~/.gemini/config/hooks.json.

    Antigravity keys hooks.json by hook name, so nanokit owns only the names it
    declares and keeps every other name (hooks added through /hooks or by hand).
    """
    live = antigravity_config_dir() / "hooks.json"
    try:
        source_obj = json.loads(ANTIGRAVITY_HOOKS_SOURCE.read_text())
    except (OSError, ValueError) as exc:
        raise SyncConflict(f"cannot read {ANTIGRAVITY_HOOKS_SOURCE}: {exc}") from exc
    old_text = live.read_text() if live.exists() else ""
    try:
        live_obj = json.loads(old_text) if old_text.strip() else {}
    except ValueError as exc:
        raise SyncConflict(f"invalid JSON in {live}: {exc}") from exc
    if not isinstance(live_obj, dict):
        raise SyncConflict(f"{live} is not a JSON object")
    merged = dict(source_obj)
    for name, hook in live_obj.items():
        merged.setdefault(name, hook)
    return live, old_text, json.dumps(merged, indent=2, ensure_ascii=False) + "\n"


def atomic_write(path: Path, text: str) -> None:
    """Write text, atomically replacing an existing regular file OR symlink."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".nanokit.tmp")
    tmp.write_text(text)
    if path.exists():
        shutil.copymode(path, tmp)
    os.replace(tmp, path)


def resolved_link(path: Path) -> Path | None:
    if not path.is_symlink():
        return None
    raw = Path(os.readlink(path))
    return (path.parent / raw).resolve() if not raw.is_absolute() else raw.resolve()


def is_previous_nanokit_link(path: Path) -> bool:
    if not path.is_symlink():
        return False
    raw = os.readlink(path).replace("\\", "/")
    return (
        "/nanokit/claude/" in raw
        or raw.startswith("nanokit/claude/")
        or "/nanokit/codex/" in raw
        or raw.startswith("nanokit/codex/")
        or "/nanokit/antigravity/" in raw
        or raw.startswith("nanokit/antigravity/")
    )


def tree_snapshot(root: Path) -> dict[str, tuple[str, bytes | str]]:
    snapshot: dict[str, tuple[str, bytes | str]] = {}
    for path in sorted(root.rglob("*")):
        relative = str(path.relative_to(root))
        if path.is_symlink():
            snapshot[relative] = ("symlink", os.readlink(path))
        elif path.is_file():
            snapshot[relative] = ("file", path.read_bytes())
        elif path.is_dir():
            snapshot[relative] = ("directory", "")
    return snapshot


def plan_link(source: Path, destination: Path, *, replace_empty_file: bool = False) -> str | None:
    if not source.exists():
        raise SyncConflict(f"source does not exist: {source}")
    if destination.is_symlink():
        if resolved_link(destination) == source.resolve():
            return None
        if is_previous_nanokit_link(destination):
            return "relink"
        raise SyncConflict(f"refusing to replace foreign symlink: {destination} -> {os.readlink(destination)}")
    if destination.exists():
        if replace_empty_file and destination.is_file() and destination.stat().st_size == 0:
            return "replace empty file"
        if source.is_dir() and destination.is_dir() and tree_snapshot(source) == tree_snapshot(destination):
            return "replace identical directory"
        if source.is_file() and destination.is_file() and source.read_bytes() == destination.read_bytes():
            return "replace identical file"
        raise SyncConflict(f"refusing to replace non-symlink path: {destination}")
    return "link"


def desired_links() -> list[tuple[Path, Path, bool]]:
    links: list[tuple[Path, Path, bool]] = [
        (INSTRUCTIONS_SOURCE, codex_home() / "AGENTS.md", True),
        (INSTRUCTIONS_SOURCE, antigravity_config_dir() / "AGENTS.md", True),
    ]
    for source in sorted(RULES_SOURCE.glob("*.rules")):
        links.append((source, codex_home() / "rules" / source.name, False))
    for source in sorted((ANTIGRAVITY_SOURCE / "rules").glob("*.md")):
        links.append((source, antigravity_config_dir() / "rules" / source.name, False))
    skill_dirs = sorted(
        path for path in SKILLS_SOURCE.iterdir() if path.is_dir() and (path / "SKILL.md").is_file()
    )
    for source in skill_dirs:
        links.append((source, home_path() / ".claude" / "skills" / source.name, False))
        links.append((source, home_path() / ".agents" / "skills" / source.name, False))
        links.append((source, antigravity_config_dir() / "skills" / source.name, False))
    return links


def stale_skill_links() -> list[Path]:
    """Links this sync made for a skill that has since been deleted from claude/skills.

    Only dangling symlinks whose target sits directly in SKILLS_SOURCE are returned, so links
    made by anything else (plugins, other repos) are never touched.
    """
    stale: list[Path] = []
    for root in (
        home_path() / ".claude" / "skills",
        home_path() / ".agents" / "skills",
        antigravity_config_dir() / "skills",
    ):
        if not root.is_dir():
            continue
        for link in sorted(root.iterdir()):
            if link.is_symlink() and not link.exists() and resolved_link(link).parent == SKILLS_SOURCE.resolve():
                stale.append(link)
    return stale


def apply_link(source: Path, destination: Path, action: str) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if action == "replace identical directory":
        shutil.rmtree(destination)
    elif action in {"relink", "replace empty file", "replace identical file"}:
        destination.unlink()
    destination.symlink_to(source, target_is_directory=source.is_dir())


def print_config_diff(live: Path, old_text: str, new_text: str) -> None:
    diff = "".join(
        difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=str(live),
            tofile=f"{live} (after sync)",
        )
    )
    if diff:
        print(diff, end="")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--diff", action="store_true", help="preview without writing")
    args = parser.parse_args()

    try:
        live, old_text, new_text = config_change()
        settings = settings_change()
    except (OSError, SyncConflict) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    # A broken Antigravity hooks.json must not stop the Claude/Codex sync.
    conflicts: list[str] = []
    try:
        hooks_live, hooks_old, hooks_new = antigravity_hooks_change()
    except (OSError, SyncConflict) as exc:
        conflicts.append(str(exc))
        hooks_live, hooks_old, hooks_new = antigravity_config_dir() / "hooks.json", "", ""

    # Plan links one at a time so a single stale/conflicting path can't abort the
    # whole sync. (2026-07: one non-symlink dir sitting in ~/.claude/skills made the
    # old all-or-nothing comprehension raise SyncConflict and skip ALL 40 Claude-side
    # skill links, while the clean ~/.agents side succeeded -- an invisible failure.)
    # Collect conflicts instead of raising, apply everything safe, and report loudly.
    link_actions: list[tuple[Path, Path, str]] = []
    for source, destination, replace_empty in desired_links():
        try:
            action = plan_link(source, destination, replace_empty_file=replace_empty)
        except (OSError, SyncConflict) as exc:
            conflicts.append(str(exc))
            continue
        if action:
            link_actions.append((source, destination, action))

    stale = stale_skill_links()
    config_changed = old_text != new_text
    settings_changed = settings is not None and settings[1] != settings[2]
    hooks_changed = hooks_old != hooks_new
    if args.diff:
        print_config_diff(live, old_text, new_text)
        if settings_changed:
            print_config_diff(settings[0], settings[1], settings[2])
        if hooks_changed:
            print_config_diff(hooks_live, hooks_old, hooks_new)
        for source, destination, action in link_actions:
            print(f"{action}: {destination} -> {source}")
        for link in stale:
            print(f"remove stale link: {link} -> {os.readlink(link)}")
        for msg in conflicts:
            print(f"WOULD SKIP (conflict): {msg}", file=sys.stderr)
        if not (config_changed or settings_changed or hooks_changed or link_actions or stale or conflicts):
            print("All shared agent settings are already in sync.")
        return 2 if conflicts else 0

    if config_changed:
        live.parent.mkdir(parents=True, exist_ok=True)
        live.write_text(new_text)
        print(f"✓ synced portable Codex config: {live}")
    else:
        print(f"✓ portable Codex config already in sync: {live}")

    if settings is not None:
        s_live, _s_old, s_new = settings
        if settings_changed:
            atomic_write(s_live, s_new)
            print(f"✓ reflected settings.json: {s_live}")
        else:
            print(f"✓ settings.json already in sync: {s_live}")

    if hooks_changed:
        atomic_write(hooks_live, hooks_new)
        print(f"✓ reflected Antigravity hooks: {hooks_live}")
    elif hooks_new:
        print(f"✓ Antigravity hooks already in sync: {hooks_live}")

    failures: list[str] = []
    for source, destination, action in link_actions:
        try:
            apply_link(source, destination, action)
        except OSError as exc:
            failures.append(f"{destination}: {exc}")
            continue
        print(f"✓ {action}: {destination} -> {source}")
    for link in stale:
        try:
            link.unlink()
        except OSError as exc:
            failures.append(f"{link}: {exc}")
            continue
        print(f"✓ removed stale link: {link}")
    if not link_actions and not stale and not conflicts:
        print("✓ shared instructions and skills already in sync")

    problems = conflicts + failures
    if problems:
        print("", file=sys.stderr)
        print(
            f"⚠️  agent-config-sync: {len(problems)} shared item(s) NOT synced:",
            file=sys.stderr,
        )
        for msg in problems:
            print(f"    - {msg}", file=sys.stderr)
        print(
            "    Fix: remove the stale non-symlink path above, then re-run "
            "`./nanokit agent-config-sync`.",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
