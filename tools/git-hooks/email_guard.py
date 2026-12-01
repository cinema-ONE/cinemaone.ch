#!/usr/bin/env python3
"""Keeps e-mail addresses that do not belong here out of the repository.

The hooks beside this file run it (git config core.hooksPath tools/git-hooks):
pre-commit checks the author, the committer and the staged changes, commit-msg
the message, and pre-push every commit about to leave, so a commit made with
--no-verify is still stopped before it reaches a remote.

An address passes when allowed-emails lists it, or its domain as @domain.
Text on the clone's own blocklist -- `git config --add c1.blockedText TEXT`,
kept in .git/config and never committed -- is refused wherever it appears,
and never repeated in what this prints.
"""

import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ALLOWED_FILE = os.path.join(HERE, "allowed-emails")
EMAIL = re.compile(rb"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
# "icon@2x.png" looks like an address; names ending like this never are.
FILE_ENDINGS = {"png", "jpg", "jpeg", "gif", "svg", "webp", "ico", "icns", "pdf", "mkv", "mp4"}
NULL_SHA = "0" * 40


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, check=True).stdout


class Guard:
    def __init__(self):
        self.addresses, self.domains = set(), set()
        with open(ALLOWED_FILE, encoding="utf-8") as f:
            for line in f:
                entry = line.split("#", 1)[0].strip().lower()
                if entry.startswith("@"):
                    self.domains.add(entry[1:])
                elif entry:
                    self.addresses.add(entry)
        try:
            listed = git("config", "--get-all", "c1.blockedText").splitlines()
        except subprocess.CalledProcessError:
            listed = []
        self.blocked = [b.strip().lower() for b in listed if b.strip()]
        self.problems = []

    def is_blocked(self, data):
        low = data.lower()
        return any(b in low for b in self.blocked)

    def scan(self, data, where):
        if self.is_blocked(data):
            self.problems.append(f"{where}: text on this clone's blocklist (c1.blockedText)")
        for match in sorted(set(EMAIL.findall(data))):
            address = match.decode("latin-1").lower()
            domain = address.rpartition("@")[2]
            if domain.rpartition(".")[2] in FILE_ENDINGS or self.is_blocked(match):
                continue
            if address not in self.addresses and domain not in self.domains:
                self.problems.append(f"{where}: {address} is not in tools/git-hooks/allowed-emails")

    def require_allowed(self, address, what):
        if self.is_blocked(address.encode("latin-1")):
            self.problems.append(f"{what}: an address on this clone's blocklist (c1.blockedText)")
            return
        address = address.strip().lower()
        if address not in self.addresses and address.rpartition("@")[2] not in self.domains:
            self.problems.append(f"{what} <{address}> is not in tools/git-hooks/allowed-emails")

    def scan_patch(self, patch):
        prefix, path = "", "?"
        for line in patch.split(b"\n"):
            if line.startswith(b"commit ") and len(line) == 47:
                prefix = f"commit {line[7:14].decode()}: "
            elif line.startswith(b"+++ "):
                path = line[4:].decode("utf-8", "replace")
                path = path[2:] if path.startswith("b/") else path
                self.scan(line[4:], f"{prefix}{path} (its name)")
            elif line.startswith(b"+"):
                self.scan(line[1:], f"{prefix}{path}")


def pre_commit(guard):
    for var, what in (("GIT_AUTHOR_IDENT", "author"), ("GIT_COMMITTER_IDENT", "committer")):
        ident = git("var", var)
        guard.require_allowed(ident[ident.find(b"<") + 1:ident.rfind(b">")].decode("latin-1"), what)
    guard.scan_patch(git("diff", "--cached", "--no-color", "--no-ext-diff", "--text", "-U0"))
    return "commit"


def commit_msg(guard, path):
    comment = b"#"
    try:
        configured = git("config", "core.commentChar").strip()
        if configured and configured != b"auto":
            comment = configured
    except subprocess.CalledProcessError:
        pass
    kept = []
    with open(path, "rb") as f:
        for line in f.read().split(b"\n"):
            if line.startswith(comment + b" ------------------------ >8"):
                break
            if not line.startswith(comment):
                kept.append(line)
    guard.scan(b"\n".join(kept), "the commit message")
    return "commit"


def pre_push(guard, remote):
    for line in sys.stdin.read().splitlines():
        parts = line.split()
        if len(parts) != 4 or parts[1] == NULL_SHA:
            continue
        local_sha, remote_sha = parts[1], parts[3]
        revs = [local_sha, "--not", f"--remotes={remote}"]
        if remote_sha != NULL_SHA and subprocess.run(
                ["git", "cat-file", "-e", remote_sha + "^{commit}"], capture_output=True).returncode == 0:
            revs.append(remote_sha)
        for record in git("log", "--format=%H%x00%ae%x00%ce%x00%B%x00%x00", *revs).split(b"\x00\x00"):
            record = record.lstrip(b"\n")
            if not record:
                continue
            sha, author, committer, body = record.split(b"\x00", 3)
            label = f"commit {sha[:7].decode()}"
            guard.require_allowed(author.decode("latin-1"), f"{label}: author")
            guard.require_allowed(committer.decode("latin-1"), f"{label}: committer")
            guard.scan(body, f"{label}: message")
        guard.scan_patch(git("log", "-p", "--text", "-U0", "--no-color", "--no-ext-diff",
                             "--diff-merges=first-parent", "--format=commit %H", *revs))
    return "push"


def main():
    hook = sys.argv[1] if len(sys.argv) > 1 else ""
    guard = Guard()
    if hook == "pre-commit":
        action = pre_commit(guard)
    elif hook == "commit-msg" and len(sys.argv) > 2:
        action = commit_msg(guard, sys.argv[2])
    elif hook == "pre-push" and len(sys.argv) > 2:
        action = pre_push(guard, sys.argv[2])
    else:
        sys.exit("usage: email_guard.py pre-commit | commit-msg FILE | pre-push REMOTE [URL]")
    if guard.problems:
        print(f"email guard: this {action} is stopped.", file=sys.stderr)
        for problem in dict.fromkeys(guard.problems):
            for blocked in guard.blocked:  # a file's name may hold it too
                problem = re.sub(re.escape(blocked.decode("latin-1")), "<blocked>", problem,
                                 flags=re.IGNORECASE)
            print(f"  {problem}", file=sys.stderr)
        print("Take the address out, or, if it belongs in the repository, add it to "
              "tools/git-hooks/allowed-emails.", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
