#!/usr/bin/env bash
set -euo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

start_case() {
    printf '\nTesting: %s\n' "$1"
    local repo
    repo=$(mktemp -d -- "$work/case.XXXXXXXX")
    cd -P -- "$repo"
    mkdir -p scripts .agents/skills
    cp "$root/scripts/sync-skills.sh" scripts/
}

write_skill() {
    mkdir -p -- "$1"
    printf '%s\n' "$2" > "$1/SKILL.md"
}

sync_skills() { bash scripts/sync-skills.sh "$@"; }

expect_rejection() {
    local expected=$1 output
    shift
    if output=$("$@" 2>&1); then
        printf 'Expected rejection from %s. Received success: %s\n' "$*" "$output" >&2
        exit 1
    fi
    if [[ $output != *"$expected"* ]]; then
        printf 'Expected diagnostic: %s\nReceived: %s\n' "$expected" "$output" >&2
        exit 1
    fi
}

start_case 'check reports a missing generated copy without creating a destination'
write_skill .agents/skills/example 'Example skill'

expect_rejection 'Skills are out of date.' sync_skills --check
[[ ! -e .claude ]]

start_case 'sync copies file bytes, executable permissions, and empty directories'
write_skill .agents/skills/example 'Example skill'
mkdir -p .agents/skills/example/assets/empty
printf '\0\1\2' > '.agents/skills/example/assets/binary file'
printf '#!/bin/sh\nexit 0\n' > .agents/skills/example/run.sh
chmod +x .agents/skills/example/run.sh

sync_skills
diff -r .agents/skills/example .claude/skills/example
[[ -x .claude/skills/example/run.sh ]]
[[ -d .claude/skills/example/assets/empty ]]
sync_skills --check

start_case 'check reports changed source bytes without updating the generated copy'
write_skill .agents/skills/example 'Original'
sync_skills
write_skill .agents/skills/example 'Updated'

expect_rejection 'Skills are out of date.' sync_skills --check
diff -u <(printf 'Original\n') .claude/skills/example/SKILL.md

start_case 'sync updates the managed skill while preserving the personal skill'
write_skill .agents/skills/example 'Original'
sync_skills
write_skill .claude/skills/personal 'Keep me'
write_skill .agents/skills/example 'Updated'

sync_skills
diff -u <(printf 'Updated\n') .claude/skills/example/SKILL.md
diff -u <(printf 'Keep me\n') .claude/skills/personal/SKILL.md
sync_skills --check

manual_edit_case() {
    start_case "$1"
    shift
    write_skill .agents/skills/example 'Generated'
    sync_skills
    write_skill .claude/skills/example 'Manual edit'

    expect_rejection 'Manual changes in example;' sync_skills "$@"
    diff -u <(printf 'Manual edit\n') .claude/skills/example/SKILL.md
}
manual_edit_case 'sync rejects a manual edit and preserves the edited bytes'
manual_edit_case 'check rejects a manual edit and preserves the edited bytes' --check

start_case 'sync rejects a symlink inside a source skill'
write_skill .agents/skills/example 'Example skill'
ln -s "$work" .agents/skills/example/link

expect_rejection "Symlink: $PWD/.agents/skills/example/./link" sync_skills

start_case 'sync rejects an unmanaged destination collision and preserves its contents'
write_skill .agents/skills/example 'Managed'
sync_skills
write_skill .agents/skills/personal 'Collision'
write_skill .claude/skills/personal 'Keep me'

expect_rejection 'Unmanaged destination exists: personal;' sync_skills
diff -u <(printf 'Keep me\n') .claude/skills/personal/SKILL.md

start_case 'sync rejects a manifest record with a path in the skill name'
write_skill .agents/skills/example 'Managed'
sync_skills
printf '../escape\t%064d\n' 0 >> .claude/skills/.sync-skills-manifest

expect_rejection 'Malformed manifest record' sync_skills

start_case 'sync rejects a manifest record with an invalid fingerprint'
write_skill .agents/skills/example 'Managed'
sync_skills
printf 'personal\tinvalid\n' >> .claude/skills/.sync-skills-manifest

expect_rejection 'Malformed manifest record' sync_skills

start_case 'check reports a removed source skill without removing the generated copy'
write_skill .agents/skills/example 'Original'
sync_skills
rm -r .agents/skills/example

expect_rejection 'Skills are out of date.' sync_skills --check
diff -u <(printf 'Original\n') .claude/skills/example/SKILL.md

start_case 'after source removal sync deletes the managed copy and preserves the personal skill'
write_skill .agents/skills/example 'Managed'
sync_skills
write_skill .claude/skills/personal 'Keep me'
rm -r .agents/skills/example

sync_skills
[[ ! -e .claude/skills/example ]]
diff -u <(printf 'Keep me\n') .claude/skills/personal/SKILL.md
sync_skills --check

start_case 'sync rejects a symlink to the source directory ancestor'
mv .agents .agents-real
ln -s .agents-real .agents

expect_rejection "Symlink directory: $PWD/.agents" sync_skills

printf 'All skill synchronization tests passed.\n'
