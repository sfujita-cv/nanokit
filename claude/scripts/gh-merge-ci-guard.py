#!/usr/bin/env python3
"""Block merging a pull request while its CI checks are running or failing.

`gh pr merge` does not wait for checks unless the repository makes them
required, so an agent that merges right after creating or pushing to a pull
request merges unchecked code. Rules that only asked the agent to wait were
not enough, so this hook checks the pull request itself.

PreToolUse hook (matcher: Bash). Each simple command is examined (quotes,
operators and heredoc bodies respected; `cd` moves the directory used for the
lookups). For `gh pr merge [<pr>] [-R <repo>]` and `gh api ... pulls/<n>/merge`
it runs `gh pr checks` and blocks (exit 2, reason on stderr) when:

- a check is pending, failed or cancelled;
- no check is reported yet, but a workflow run for the head commit is queued
  or running, or the repository has active workflows and the pull request was
  created or last committed to less than RECENT_S ago (checks not registered);
  workflows that are turned off do not count, as no check will ever come;
- the same command line pushes before merging (the checks seen now belong to
  the old head);
- the lookup fails (merging needs gh and the network anyway).

The lookups use the account the merge will use: a GH_CONFIG_DIR set in the
command (`GH_CONFIG_DIR=... gh pr merge`, or `export GH_CONFIG_DIR=...` before
it) replaces the one of this process, which cannot see the private
repositories of another account.

Anything else, including commands without a merge, exits 0.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from datetime import UTC, datetime

TIMEOUT_S = 8
RECENT_S = 300
ACCOUNT_VAR = "GH_CONFIG_DIR"
ASSIGNMENT = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)", re.DOTALL)
PREFIX_WORDS = {"if", "then", "else", "elif", "do", "while", "until", "time", "!", "env", "command", "exec", "nohup"}
OPERATORS = {";", "&&", "||", "|", "&", "(", ")", "{", "}", ";;"}
VALUE_FLAGS = {"-R", "--repo", "-b", "--body", "-F", "--body-file", "-t", "--subject", "-A", "--author-email", "--match-head-commit"}
API_MERGE = re.compile(r"repos/([^/\s]+)/([^/\s]+)/pulls/(\d+)/merge\b")
WAIT_HINT = "`gh pr checks {sel} --watch --fail-fast` で終わるのを待ってから merge してください。"


def strip_heredoc_bodies(cmd: str) -> str:
    """Drop heredoc bodies, whose text is data, not commands."""
    lines = cmd.split("\n")
    out, i = [], 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        i += 1
        for _, word in re.findall(r"(?<!<)<<-?(?!<)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_-]*)\1", line):
            while i < len(lines) and lines[i].strip() != word:
                i += 1
            i += 1
    return "\n".join(out)


def simple_commands(cmd: str) -> list[tuple[dict[str, str], list[str]]]:
    """Split a shell command line into simple commands: (variables assigned in front, words).

    The words are empty for a command that only assigns variables.
    """
    lex = shlex.shlex(strip_heredoc_bodies(cmd).replace("\n", " ; "), posix=True, punctuation_chars=";&|(){}")
    lex.whitespace_split = True
    commands, current = [], []
    for token in lex:
        if token in OPERATORS:
            if current:
                commands.append(current)
            current = []
        else:
            current.append(token)
    if current:
        commands.append(current)
    out = []
    for words in commands:
        assigned: dict[str, str] = {}
        while words:
            m = ASSIGNMENT.fullmatch(words[0])
            if m:
                assigned[m.group(1)] = m.group(2)
            elif words[0] not in PREFIX_WORDS:
                break
            words = words[1:]
        if words or assigned:
            out.append((assigned, words))
    return out


class Account:
    """GH_CONFIG_DIR as the shell sees it while the command line runs."""

    def __init__(self) -> None:
        self.value = os.environ.get(ACCOUNT_VAR)
        self.exported = self.value is not None

    def follow(self, assigned: dict[str, str], words: list[str]) -> None:
        """Apply a plain assignment, `export` or `unset`. Other commands change nothing."""
        if not words:
            self.value = assigned.get(ACCOUNT_VAR, self.value)
        elif words[0] == "export":
            for w in words[1:]:
                name, _, value = w.partition("=")
                if name == ACCOUNT_VAR:
                    self.exported = True
                    if "=" in w:
                        self.value = value
        elif words[0] == "unset" and ACCOUNT_VAR in words[1:]:
            self.value, self.exported = None, False

    def env_for(self, assigned: dict[str, str]) -> dict[str, str]:
        """Environment of a command with these variables in front. ValueError when the value cannot be read."""
        env = {k: v for k, v in os.environ.items() if k != ACCOUNT_VAR}
        value = assigned.get(ACCOUNT_VAR, self.value if self.exported else None)
        if value is not None:
            value = os.path.expanduser(os.path.expandvars(value))
            if "$" in value or "`" in value:
                raise ValueError(f"{ACCOUNT_VAR} の値を読み取れませんでした。絶対 path で書いてください。")
            env[ACCOUNT_VAR] = value
        return env


def merge_target(words: list[str]) -> tuple[str, str] | None:
    """(selector, repo) when the words merge a pull request, else None. Empty strings mean defaults."""
    if os.path.basename(words[0]) != "gh" or len(words) < 2:
        return None
    if words[1:3] == ["pr", "merge"]:
        selector, repo, i = "", "", 3
        while i < len(words):
            w = words[i]
            if w in ("-R", "--repo"):
                repo = words[i + 1] if i + 1 < len(words) else ""
                i += 2
                continue
            if w.startswith("--repo="):
                repo = w.split("=", 1)[1]
            elif w in VALUE_FLAGS:
                i += 1
            elif not w.startswith("-") and not selector:
                selector = w
            i += 1
        return selector, repo
    if words[1] == "api":
        for w in words[2:]:
            m = API_MERGE.search(w)
            if m:
                return m.group(3), f"{m.group(1)}/{m.group(2)}"
    return None


def gh(args: list[str], cwd: str, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(["gh", *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=TIMEOUT_S)


def seconds_since(stamp: str) -> float:
    return (datetime.now(UTC) - datetime.fromisoformat(stamp.replace("Z", "+00:00"))).total_seconds()


def decide(checks: list[dict], runs_active: bool, has_workflows: bool, age_s: float) -> str | None:
    """Reason to block, or None to allow."""
    pending = [c["name"] for c in checks if c.get("bucket") == "pending"]
    failed = [c["name"] for c in checks if c.get("bucket") in ("fail", "cancel")]
    if pending:
        return f"CI の check が実行中です（{', '.join(pending)}）。"
    if failed:
        return f"CI の check が失敗しています（{', '.join(failed)}）。原因を直すか、ユーザーに確かめてください。"
    if not checks and runs_active:
        return "check はまだ報告されていませんが、head の commit の workflow が実行中です。"
    if not checks and has_workflows and age_s < RECENT_S:
        return "check がまだ報告されていません（PR か最後の commit が新しく、check の登録を待っている可能性があります）。"
    return None


def check_pull_request(selector: str, repo: str, cwd: str, env: dict[str, str]) -> str | None:
    """Reason to block the merge of one pull request, or None."""
    repo_args = ["-R", repo] if repo else []
    sel_args = [selector] if selector else []
    view = gh(["pr", "view", *sel_args, *repo_args, "--json", "url,headRefOid,createdAt,commits"], cwd, env)
    if view.returncode != 0:
        return f"PR の情報を取れませんでした: {view.stderr.strip()[:300]}"
    pr = json.loads(view.stdout)
    owner_repo = "/".join(pr["url"].split("/")[3:5])
    res = gh(["pr", "checks", *sel_args, *repo_args, "--json", "name,bucket"], cwd, env)
    if res.stdout.strip().startswith("["):
        checks = json.loads(res.stdout)
    elif "no checks reported" in res.stderr:
        checks = []
    else:
        return f"check の状態を取れませんでした: {res.stderr.strip()[:300]}"
    runs_active, has_workflows, age_s = False, False, float("inf")
    if not checks:
        runs = gh(["run", "list", "-R", owner_repo, "--commit", pr["headRefOid"], "--json", "status"], cwd, env)
        if runs.returncode == 0:
            runs_active = any(r.get("status") != "completed" for r in json.loads(runs.stdout or "[]"))
        active = '[.workflows[] | select(.state == "active")] | length'
        wf = gh(["api", f"repos/{owner_repo}/actions/workflows?per_page=100", "--jq", active], cwd, env)
        has_workflows = wf.returncode != 0 or wf.stdout.strip() not in ("", "0")
        stamps = [pr["createdAt"]] + [c.get("committedDate", "") for c in pr.get("commits", [])[-1:]]
        age_s = min(seconds_since(s) for s in stamps if s)
    return decide(checks, runs_active, has_workflows, age_s)


def main() -> int:
    try:
        data = json.load(sys.stdin)
    except Exception:
        return 0
    if data.get("tool_name") != "Bash":
        return 0
    cmd = (data.get("tool_input") or {}).get("command") or ""
    if "merge" not in cmd or "gh" not in cmd:
        return 0
    cwd = data.get("cwd") or os.getcwd()
    try:
        commands = simple_commands(cmd)
    except ValueError:
        if re.search(r"\bgh\s+(pr\s+merge|api\b.*pulls/\d+/merge)", cmd):
            print("[gh-merge-ci-guard] merge を含むコマンドを解析できませんでした。merge は単独の単純なコマンドで実行してください。", file=sys.stderr)
            return 2
        return 0
    pushed = False
    account = Account()
    for assigned, words in commands:
        account.follow(assigned, words)
        if not words:
            continue
        if words[0] == "cd" and len(words) > 1:
            cwd = os.path.join(cwd, os.path.expanduser(words[1]))
            continue
        if os.path.basename(words[0]) == "git" and "push" in words[1:5]:
            pushed = True
            continue
        target = merge_target(words)
        if target is None:
            continue
        selector, repo = target
        if pushed:
            reason = "同じコマンドで push してから merge しようとしています。今見える check は push 前の head のものです。"
        else:
            try:
                reason = check_pull_request(selector, repo, cwd, account.env_for(assigned))
            except Exception as e:  # fail closed: merging needs gh and the network anyway
                reason = f"check の確認に失敗しました: {e}"
        if reason:
            hint = WAIT_HINT.format(sel=selector or "<PR>")
            print(f"[gh-merge-ci-guard] {reason} {hint}", file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
