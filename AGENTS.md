# nanokit agent instructions

Dotfile & development environment manager. Config files here are symlinked to `$HOME` via dotter.
This file is the repository instruction source for Claude Code, Codex, and Antigravity. Claude Code reads `AGENTS.md` directly when no `CLAUDE.md` exists (v2.1.277+), so there is no `CLAUDE.md` here; do not add one, or Claude Code stops reading this file.

## Design principles

- **pixi-only**: All shell tools are managed exclusively through `pixi global` + conda-forge. Do NOT use cargo install, pip install, go install, or brew to add tools. If a tool isn't on conda-forge, it should be packaged with `rattler-build` and contributed to conda-forge.
- **Declarative & portable**: `pixi-global.toml` is the single source of truth. `pixi global sync` reproduces the entire tool environment anywhere.
- **No sudo**: Everything installs to `$HOME/.pixi`. No system-level dependencies.
- **Cross-platform**: Must work on Linux (x86_64/aarch64) and macOS. Windows is optional.

## Key commands

```bash
./nanokit deploy         # Apply every config change: dotter deploy + agent-config-sync (--diff previews)
./nanokit install        # Full setup: dotter deploy + pixi global sync
./nanokit claude-setup   # Claude Code config + plugin install
./nanokit agent-config-sync  # Shared Claude Code / Codex instructions, skills, and Codex config
./nanokit upgrade        # Update everything pulled in from upstream (--dry-run previews, --schedule runs it daily)
./nanokit uninstall      # Remove symlinks and tools
dotter deploy            # Symlink dotfiles only
dotter undeploy          # Remove symlinks only
pixi global sync         # Install/sync tools from pixi-global.toml
```

`./nanokit deploy` is the default way to reflect an edit made in this repo — it covers both distribution mechanisms below, so there is no need to remember which one a given file uses. It works from any directory and is safe to re-run.

## Agent config distribution

`claude/AGENTS.md` and `claude/skills/*` are the global agent sources. Two mechanisms distribute them, and `./nanokit deploy` runs both:

- **dotter** symlinks tool-specific files under `~/.claude/` (scripts, output styles, ccstatusline config), including `claude/AGENTS.md` → `~/.claude/CLAUDE.md`: Claude Code reads `AGENTS.md` only inside a repository, and its user-scope instructions must still be named `CLAUDE.md`. The mappings live in `.dotter/global.toml` — that file is the source of truth, do not restate it elsewhere. Reflect changes with `dotter deploy`.
- **`./nanokit agent-config-sync`** distributes the shared instructions, skills, Codex config, Antigravity config, and `settings.json`. It symlinks `claude/AGENTS.md` → `~/.codex/AGENTS.md` and `~/.gemini/config/AGENTS.md`, and each `claude/skills/<name>` → `~/.claude/skills/<name>`, `~/.agents/skills/<name>`, and `~/.gemini/config/skills/<name>`. A `SessionStart` hook (`agent-config-sync-reconnect.sh`) re-runs it idempotently every session: **silent on success, `systemMessage` warning only when something is out of sync** (added after skill distribution silently drifted in 2026-07). `sync-config.py` does not abort the whole run on one collision — it skips that item, distributes the rest, and reports explicitly (`rc=2`). Deleting a skill directory is enough to retire it: the sync removes the links it made for that skill, and only dangling links that point into `claude/skills/`.

Individual skill mappings do not belong in `.dotter/global.toml`; `agent-config-sync` discovers every directory containing `SKILL.md`.

### `settings.json` is merged, not symlinked

`~/.claude/settings.json` is a file **Claude Code itself owns and writes**. Every UI change (`/model`, `/vim`, output style, plugin enable) and key normalization rewrites it via atomic replace, which destroys a symlink (it becomes a regular file). So it is not under dotter: `agent-config-sync` (`settings_change()` in `codex/sync-config.py`) merges **nanokit's declared keys into live as the authority**, the same model as Codex `config.toml`.

- Top-level keys declared by the source win. **Live-only app-authored keys (`hasCompletedOnboarding`, `skillOverrides`, …) are preserved** — no data loss.
- `hooks` is the one managed key with an exception: entries another app installs and owns (Orca's agent-status hooks, matched by `EXTERNAL_HOOK_MARKERS`) are kept after nanokit's own entries. Orca re-adds them only at app start, so dropping them would blind it until a restart.
- The `SessionStart` hook self-heals this every session, so a diverged live file needs **no manual repair**.
- Implication: changing a managed key inside the app reverts at the next sync. To make a change permanent, **edit nanokit's `settings.json`** (single source).

```bash
# Manual reflection (normally unnecessary — SessionStart does it)
./nanokit deploy        # --diff to preview
```

### Codex config

Codex's portable settings (`model`, `model_reasoning_effort`, `approval_policy`, `web_search`, …) are managed here too. Edit `codex/config.toml`; reflect with `./nanokit agent-config-sync` (`--diff` previews). The live file can't be a symlink because the Codex desktop app writes host-specific state (`[projects.*]` trust levels) back into it, and nanokit is a public repo — so the sync upserts only the managed keys idempotently and preserves other sections. `codex-install` runs it automatically.

On a new host the Codex plugin is declared in `claude/settings.json` via `extraKnownMarketplaces` + `enabledPlugins`. If it doesn't install itself, run `claude plugin install codex@openai-codex`; install the `codex` CLI that skills call through `codex exec` with `./nanokit codex-install`.

### Antigravity CLI

`./nanokit antigravity-install` installs Google's Antigravity CLI (`agy`) and then runs `agent-config-sync`. Google ships it only as a self-updating native binary through its install script, so it lives in `~/.local/bin/agy` outside pixi and `./nanokit upgrade` leaves it alone. That script always ends with `agy install`, which appends a PATH line to `~/.zshrc` (a symlink into this repo) and four other shell profiles, so nanokit runs it with a throwaway `HOME`.

Antigravity reads its global customizations from `~/.gemini/config/`. Besides the shared `AGENTS.md` and skills, the sync links `antigravity/rules/*.md` there (`personal-memory.md` inlines the personal memory index, since Antigravity has no `@import`), merges the named hooks in `antigravity/hooks.json` into the live `hooks.json` while keeping hook names it does not own, and registers the shared MCPs with `agy mcp add`. Antigravity truncates a rule file at 24,000 bytes after inlining.

### 1Password CLI

`./nanokit op-install` installs the 1Password CLI (`op`) into `~/.local/bin/op`. It is not on conda-forge and 1Password ships it only as a signed binary from its own CDN, so it lives outside pixi like `agy`. Before installing, the command checks the binary's signature: the Apple code signature (team `2BUA8C4S2C`) on macOS, and `op.sig` with GPG on Linux, where it installs with a warning if `gpg` is missing. Re-running it updates to the latest release, because `op` does not update itself and `./nanokit upgrade` leaves it alone. Desktop app integration (Touch ID) is turned on by hand in the 1Password app under Settings > Developer.

## Upstream updates (`./nanokit upgrade`)

`claude/scripts/nanokit-upgrade.sh` checks and updates everything nanokit pulls in from outside. It finds its targets in the repo itself, so there is no separate list to keep in sync:

- **Skills mirrored from GitHub**: every `claude/skills/*/SKILL.md` that carries `metadata.github-repo`, which `gh skill install` writes. Add one with `gh skill install <owner/repo> <skill> --dir ~/nanokit/claude/skills`; it follows the latest release, or the default branch when the repo has none. Do not hand-edit a tracked skill, because the next update overwrites it. To fork one, delete its `metadata.github-*` lines. The skills copied in by hand earlier (`write-a-skill`, `agent-reach`) stay untracked: `write-a-skill` carries local edits and is gone from upstream, and `agent-reach` must move together with the rev pinned in `tools/agent-reach/pixi.toml`. `modern-web-guidance` is generated, not mirrored: `tools/modern-web-guidance/sync-skill.sh` extracts its SKILL.md from the npm version pinned in the sibling wrapper and points every call at that wrapper, which sets `DISABLE_TELEMETRY=1` for that process only (Claude Code reads the same variable and hides models and features when it is set globally). The npx-pin step reruns the script whenever it bumps the pin.
- **Everything else**: `use-spark` (through `spark-skill-sync.sh`), the `pixi.lock` of every `tools/*` and `claude/mcp-servers/*` project, `npx -y "pkg@X.Y.Z"` pins in wrappers, the npm-installed Codex CLI and OpenCode, gh extensions, and `pixi global`.
- **Claude Code plugins** update themselves: `extraKnownMarketplaces.*.autoUpdate` is `true` in `claude/settings.json`.

Packages follow the 7-day cooldown in the README: each project `pixi.toml` sets `exclude-newer = "7d"`, and npm pins move to the newest release at least 7 days old within the same major version (a new major is only logged). Skills skip the cooldown so they keep up with fast-moving upstreams, but an update is held back until `./nanokit upgrade --accept-held` when its added code lines contain network or dynamic-exec calls, or when the SKILL.md frontmatter changes anywhere beyond `description`, `name`, `license`, and `metadata` (for example `allowed-tools` or `hooks`). After a lock bump the project's `post-update` task runs if it has one (scrapling re-downloads its browser there), then the `version` task must pass and a resident MCP server must come back up and answer its health check, or the lock is reverted. The LaunchAgent sets `AbandonProcessGroup` so the servers it restarts outlive the job.

The run commits only the paths it changed (`chore(upgrade): …`), including the `exposed` entries that `pixi global update` sometimes adds to `pixi-global.toml`, and pushes only when the branch was neither behind origin nor carrying unpushed commits beforehand. A target with uncommitted edits is skipped and reported.

`./nanokit upgrade --schedule` copies `claude/scripts/local.nanokit-upgrade.plist` into `~/Library/LaunchAgents/` (a copy, never a symlink) for a daily 04:30 run; `--unschedule` removes it. Success is silent. Failures go to `~/.local/state/nanokit-upgrade/failed.txt`, and the `SessionStart` hook `nanokit-upgrade.sh --report` shows them as a `systemMessage`, as it also does when a scheduled job has not run for 3 days. The full log is `~/.local/state/nanokit-upgrade/upgrade.log`.

## Gotchas

- Files in this repo are symlinked to their targets (see `.dotter/global.toml`). Editing `zshrc` here directly changes `~/.zshrc`.
- The `nanokit` CLI is a Bash script. Always run uninstall from system bash, not pixi-installed zsh.
- pixi-installed zsh should NOT be set as login shell -- if pixi env breaks, login becomes impossible.
