"""Read governed main history and publish release tags in the trusted repository."""

import os
from pathlib import Path
import re
import subprocess


COMMIT = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
TARGET = re.compile(r"[a-z][a-z0-9-]{0,62}")
MAIN = "refs/heads/main"
RELEASE_TYPES = frozenset({"feat", "fix", "refactor"})
HEADER = re.compile(
    r"(build|chore|ci|docs|feat|fix|perf|refactor|revert|style|test)"
    r"(?:\([^()\s]+\))?!?: \S.*"
)


class ReleaseError(RuntimeError):
    """The trusted inputs or observed state cannot authorize a release operation."""


def require(condition, message):
    if not condition:
        raise ReleaseError(message)


class ReleaseGit:
    def __init__(self, repository):
        self.path = Path(repository).resolve(strict=True)
        require(self._git("rev-parse", "--is-bare-repository").strip() == "true",
                "Release policy requires an isolated bare Git repository")
        require(self._git("rev-parse", "--is-shallow-repository").strip() == "false",
                "Release policy requires complete Git history")

    def _invoke(self, *args, data=None, text=True):
        environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        environment.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_TERMINAL_PROMPT="0")
        return subprocess.run(
            ["git", "--no-replace-objects", "-c", "core.hooksPath=/dev/null", "-c", "core.fsync=reference",
             "-C", str(self.path), *args], input=data, capture_output=True, text=text, env=environment,
            timeout=30,
        )

    def _git(self, *args, data=None):
        result = self._invoke(*args, data=data)
        require(result.returncode == 0, f"Git {args[0]} failed: {result.stderr.strip()}")
        return result.stdout

    def identity(self):
        identity = self.path.stat()
        return {"path": str(self.path), "device": identity.st_dev, "inode": identity.st_ino}

    def commit(self, revision):
        require(isinstance(revision, str) and COMMIT.fullmatch(revision), "Use a full Git commit SHA")
        require(self._git("cat-file", "-t", revision).strip() == "commit", f"Not a Git commit: {revision}")
        return revision

    def file(self, revision, filename):
        self.commit(revision)
        result = self._invoke("show", f"{revision}:{filename}", text=False)
        require(result.returncode == 0, f"Unable to read tracked {filename} from {revision}")
        return result.stdout

    def tip(self):
        require(self._invoke("symbolic-ref", "--quiet", MAIN).returncode == 1,
                "Main must be a direct Git ref")
        return self.commit(self._git("show-ref", "--hash", "--verify", MAIN).strip())

    def assert_tip(self, revision):
        require(self.tip() == revision, "Current main does not match the candidate; qualify the new tip")

    def skipped(self, revision):
        self.commit(revision)
        return "[skip ci]" in self._git("show", "-s", "--format=%B", revision)

    def require_ancestor(self, base, tip):
        self.commit(base)
        self.commit(tip)
        require(self._invoke("merge-base", "--is-ancestor", base, tip).returncode == 0,
                f"Cannot prove {base} is in current main history")

    def _types(self, baseline, tip, *, required):
        self.require_ancestor(baseline, tip)
        history = self._git("log", "-z", "--format=%H%x00%B", f"{baseline}..{tip}")
        if not history:
            return set()
        records = history.removesuffix("\0").split("\0")
        require(len(records) % 2 == 0, "Could not read all commit headers")
        types = set()
        for revision, message in zip(records[::2], records[1::2]):
            require(COMMIT.fullmatch(revision), "Invalid commit identity in main history")
            match = HEADER.fullmatch(message.partition("\n")[0])
            require(match or not required, f"Commit {revision} requires a semantic header")
            if match:
                types.add(match[1])
        return types

    def eligible(self, governed_start, baseline, tip):
        governed = self._types(governed_start, tip, required=True)
        release_types = governed if baseline in (None, governed_start) else self._types(baseline, tip, required=False)
        return bool(RELEASE_TYPES & release_types)

    def reconciles(self, hold_tip, tip):
        return bool({"fix", "revert"} & self._types(hold_tip, tip, required=True))

    def tag(self, target, revision):
        require(TARGET.fullmatch(target), "Invalid release target")
        self.commit(revision)
        return f"release/{target}/{revision}"

    def ensure_tag(self, target, revision):
        """Create the one tag, or verify its exact retry identity, while main is unchanged."""
        name = self.tag(target, revision)
        ref = f"refs/tags/{name}"
        existing = self._invoke("show-ref", "--hash", "--verify", "--quiet", ref)
        require(existing.returncode in (0, 1), f"Could not inspect release tag {name}")
        require(self._invoke("symbolic-ref", "--quiet", ref).returncode == 1,
                f"Release tag is a symbolic ref: {name}")
        if existing.returncode == 0:
            resolved = self._git("show-ref", "--hash", "--verify", ref).strip()
            require(resolved == revision, f"Conflicting release tag {name}")
            action = f"verify {ref} {revision}"
        else:
            action = f"create {ref} {revision}"
        self._git("update-ref", "--stdin", data=(
            f"start\noption no-deref\nverify {MAIN} {revision}\n"
            f"option no-deref\n{action}\nprepare\ncommit\n"
        ))
        return name
