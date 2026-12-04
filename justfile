set shell := ["bash", "-euo", "pipefail", "-c"]
set positional-arguments

# Inspect prerequisites and probe disposable storage; --read-only skips the probe.
doctor *args:
    @bash scripts/homelab-doctor.sh "$@"

# Allocate or validate lab disks; lab-up will compose this same journaled stage.
disks *args:
    @bash scripts/homelab-disks.sh "$@"

# Initialize or validate operator-held identities; --recover restores a matching kit.
enroll *args:
    @bash scripts/homelab-enroll.sh "$@"

# Install/resume the builder and verify the blank app; --installers-only bounds the first stage.
lab-up *args:
    @bash scripts/homelab-lab.sh up "$@"

# Gracefully stop owned guests; preserve disks, definitions, NVRAM and trust records.
lab-down *args:
    @bash scripts/homelab-lab.sh down "$@"

# Read-only owned-domain/network observations; safe while installers are active.
lab-status *args:
    @bash scripts/homelab-lab.sh status "$@"

# Prove descriptor-only startup with a tiny disposable image and paused domain.
lab-fd-smoke *args:
    @bash scripts/homelab-lab.sh fd-smoke "$@"

# Builder-led first app installation; --check-trust ends before private relay/disko.
provision target revision *args:
    @bash scripts/homelab-provision.sh "$@"

# Builder-native exact OS switch/reboot; workstation mode transfers and dispatches.
deploy target revision:
    @bash scripts/homelab-deploy.sh "$@"

# Receive an exact public Git commit in the installed builder's own filesystem.
builder-release target revision:
    @bash scripts/homelab-builder.sh release "$@"

# Refresh only registered immutable OS command tooling at the exact clean HEAD.
builder-commands target revision:
    @bash scripts/homelab-builder.sh commands "$@"

# Transfer automatically, then prove the exact local sandboxed nested KVM check.
test-infra revision from="":
    @bash scripts/homelab-builder.sh test-infra "$@"

# Qualify the exact candidate using a disposable guest and retain the result.
qualify target revision run_id *args:
    @bash scripts/homelab-release-command.sh qualify "$@"

# Cancel and remove resources belonging to one qualification attempt.
cleanup run_id:
    @python3 scripts/homelab-qualification.py cleanup "$@"

# Verify teardown of an interrupted counter qualification.
counter-cleanup run_id target="counter":
    @bash scripts/homelab-release-command.sh cleanup "$2" "$1"

# Recover the original counter's v2 jobs on an isolated v1 disk, or park that disk.
counter-v1-rehearse rehearsal_id *args:
    @bash scripts/homelab-operation.sh run counter-v1-rehearsal "Retained v1 counter rehearsal $*" python3 -B scripts/homelab_counter_v1_rehearsal.py "$@"

# Pause the independent recovery target's worker and record the acknowledged, pending job.
counter-recovery-seed:
    @bash scripts/homelab-operation.sh run counter-recovery-seed "Record the accepted v1 counter-recovery disk and its pending second job" python3 -B scripts/homelab_counter_recovery_seed.py

# Configure the workstation calendar timer for the recovery counter.
counter-backup-timer mode:
    @case "$1" in enable|disable) exec python3 -B scripts/homelab_counter_backup.py "$1";; *) echo 'Use enable or disable' >&2; exit 2;; esac

# Independently reclaim expired, orphaned qualification attempts.
qualification-reap:
    @python3 scripts/homelab-qualification.py reap

# Activate an exact, qualified GitLab HTTP release on its dedicated persistent VM.
gitlab-deploy job_id revision:
    @bash scripts/homelab-gitlab-deploy.sh "$@"

# Produce a local test integration commit without advancing the base.
qualification-integrate source_ref base_ref:
    @python3 scripts/homelab-qualification.py integrate "$@"

# Advance the local review base using current passing qualification evidence.
qualification-merge target run_id source_ref base_ref:
    @python3 scripts/homelab-qualification.py merge "$@"

# Register an isolated local release repository and adopt the enrolled baseline.
release-init target repository governed_start ca:
    @python3 -B scripts/homelab-release.py init "$@"

# Advance the registered main using the latest passing integrated review.
release-merge target run_id source_ref:
    @python3 -B scripts/homelab-release.py merge "$@"

# Recheck and retry an exact qualified release.
promote target revision run_id:
    @bash scripts/homelab-release-command.sh promote "$@"

# Retry a tagged release only after proving the builder never issued its switch.
release-retry-unstarted target revision run_id:
    @python3 -B scripts/homelab-release.py retry-unstarted "$@"

# Accept a pending release only after observing its exact new boot and smoke.
release-reconcile target:
    @bash scripts/homelab-release-command.sh reconcile "$@"

# Observe the actual enrolled guest and compare it with the release record.
release-status target:
    @bash scripts/homelab-release-command.sh status "$@"

# Verify the expected revision using its own read-only workload check.
smoke target revision:
    @bash scripts/homelab-release-command.sh smoke "$@"

# Request manual rollback to the retained release after checking live state compatibility.
rollback-previous target reason="Manual recovery requested":
    @bash scripts/homelab-release-command.sh rollback "$@"

# Clear a recovered hold after validating a fresh qualification on corrected main.
release-resume target run_id:
    @python3 -B scripts/homelab-release.py resume "$@"

# Build and install the backup endpoint on the enrolled builder.
m6-builder target revision:
    @python3 -B scripts/homelab-m6.py builder "$@"

# Cold-attach or detach the enrolled backup volume without formatting it.
m6-volume target mode:
    @python3 -B scripts/homelab-m6.py volume "$@"

# Explicitly initialize, or start and validate, the enrolled Restic endpoint.
m6-repository target mode:
    @python3 -B scripts/homelab-m6.py repository "$@"

# Activate or retry an exact committed state fixture release without changing the M5 hold.
m6-release target revision:
    @python3 -B scripts/homelab-m6.py release "$@"

# Take and independently verify an on-demand snapshot of the state fixture.
backup target:
    @python3 -B scripts/homelab-m6.py backup "$@"

# Read verified snapshots from the selected target's recovery kit.
backup-snapshots target:
    @if [[ $1 == counter-recovery ]]; then exec python3 -B scripts/homelab_counter_backup.py list; fi; exec python3 -B scripts/homelab-m6.py snapshots "$@"

# Allocate and verify a blank replacement while leaving the original active.
prepare-blank target:
    @python3 -B scripts/homelab_recovery.py prepare-blank "$@"

# Restore the exact release and accepted state on the prepared replacement.
restore target revision snapshot *options:
    @if [[ $1 == counter-recovery ]]; then exec bash scripts/homelab-operation.sh run counter-recovery-restore "Restore $1 release $2 from scheduled snapshot $3" python3 -B scripts/homelab_counter_recovery.py "$3" --revision "$2" "${@:4}"; fi; exec python3 -B scripts/homelab_recovery.py restore "$@"

# Rehearse interrupted restore, verified retry, reboot persistence, and handback.
test-recovery target revision snapshot:
    @python3 -B scripts/homelab_recovery.py test-recovery "$@"

recovery-status target:
    @if [[ $1 == counter-recovery ]]; then exec python3 -B scripts/homelab_counter_recovery.py --status; fi; exec python3 -B scripts/homelab_recovery.py status "$@"

recovery-retry target revision snapshot:
    @python3 -B scripts/homelab_recovery.py retry "$@"

recovery-handback target revision snapshot:
    @python3 -B scripts/homelab_recovery.py handback "$@"
