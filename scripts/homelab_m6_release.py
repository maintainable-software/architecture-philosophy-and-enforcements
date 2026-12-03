"""Manual stateful fixture release transitions on the enrolled original disk."""

import json
import subprocess

from homelab_disk_state import REPO, read_json, require, write_json
from homelab_m6_backup_lab import pin_app
from homelab_m6_lab import BACKUP, REVISION, SW


TIMER = "homelab-backup.timer"
BACKUP_SERVICE = "homelab-backup.service"
WORKLOAD = "homelab-state.service"


def fixture_format(revision):
    require(REVISION.fullmatch(revision), "Use a full committed fixture release")
    subprocess.run(["git", "-C", REPO, "merge-base", "--is-ancestor", revision, "HEAD"], check=True)
    value = subprocess.check_output(["git", "-C", REPO, "show", revision + ":infra/tests/homelab-state-format"],
                                    text=True).strip()
    require(value in ("1", "2"), "Unexpected committed fixture format")
    return int(value)


def detail(lab, action, *words):
    return json.loads(lab.fixture(action, *words).stdout)


def release_path(state):
    return state / "m6/lab/release.json"


def release_state(lab, before):
    path = release_path(lab.state)
    if path.exists():
        value = read_json(path)
        require(value["enrollment_id"] == lab.manifest["enrollment_id"]
                and all(before[key] == value["original"][key] for key in ("disk", "filesystems", "marker", "marker_meta")),
                "M6 release enrollment, original disk or marker changed")
        return value
    m5 = read_json(lab.state / "releases/lab/state.json")
    require(m5["hold"]["recovered"] is True and m5["pending"] is None
            and before["release"]["revision"] == m5["accepted"]["revision"]
            and all(before[key] == m5["accepted"]["system"] for key in ("system", "profile", "booted")),
            "Initial M6 activation requires the recovered M5 release and hold")
    return dict(enrollment_id=lab.manifest["enrollment_id"], original=before, accepted=None, previous=None,
                pending=None, hold=None)


def activate(lab, revision, *, rollback=False, reason=None):
    before = lab.observe_app()
    value = release_state(lab, before)
    path = release_path(lab.state)
    accepted, pending = value["accepted"], value["pending"]
    if rollback:
        require(pending is None and accepted and value["previous"], "No previous settled M6 generation to roll back to")
        revision = value["previous"]["revision"]
    destination_format = fixture_format(revision)
    if pending is None:
        current = accepted or {"system": value["original"]["system"]}
        require(all(before[key] == current["system"] for key in ("system", "profile", "booted")),
                "Fixture release drifted from the last recorded generation")
        state = detail(lab, "smoke", accepted["revision"]) if accepted else None
        if accepted and (destination_format < state["format"] or (rollback and destination_format != state["format"])):
            value["hold"] = dict(reason=reason, refused_revision=revision, serving_revision=accepted["revision"],
                                 format=state["format"], operation=lab.operation)
            write_json(path, value)
            return dict(status="refused", reason="Retained generation is incompatible with current fixture bytes",
                        current=state, target_revision=revision, target_format=destination_format)
        require(accepted or destination_format == 1, "First fixture release must use format 1")
        require(not accepted or accepted["revision"] != revision, "This fixture release is already serving")
        if rollback:
            system = value["previous"]["system"]
        else:
            system = lab.build(revision, "app")
            lab.copy_app(system)
        pending = dict(revision=revision, system=system, format=destination_format, operation=lab.operation,
                       before=before, rollback=rollback, reason=reason, snapshot=None, verified=None, records=None)
        value["pending"] = pending
        write_json(path, value)
    else:
        require(not rollback and revision == pending["revision"], "Retry must name the exact pending fixture generation")
        require(before["system"] in (pending["before"]["system"], pending["system"])
                and before["profile"] in (pending["before"]["profile"], pending["system"]),
                "Pending fixture generation changed outside the recorded attempt")

    token = pending["operation"]
    system = pending["system"]
    previous_format = accepted["format"] if accepted else None
    service = SW + "systemctl"
    if pending["verified"] is None:
        if accepted:
            lab.fixture("fence", token)
            lab.root("app", service, "stop", TIMER, BACKUP_SERVICE)
            state = detail(lab, "inspect")
            if pending["records"] is None:
                pending["records"] = state["records_sha256"]
                write_json(path, value)
            require(state["records_sha256"] == pending["records"] and state["fence"] == token,
                    "Fixture records or ownership changed after quiescence")
            if destination_format > previous_format:
                if pending["snapshot"] is None:
                    require(state["format"] == previous_format, "Format changed before a verified pre-change backup")
                    backup = lab.root("app", BACKUP, "pre-change", label="pre-change-backup", timeout=600)
                    proof = json.loads(backup.stdout)
                    require(proof["trigger"] == "pre-change" and proof["format"] == previous_format
                            and proof["release"] == accepted["revision"]
                            and proof["files"]["records"]["sha256"] == pending["records"]
                            and proof["producer_exit"] == proof["backup_exit"] == 0,
                            "Pre-change snapshot disagrees with the frozen fixture")
                    pending["snapshot"] = proof
                    write_json(path, value)
                hook = lab.fixture("migrate", token, executable=system + "/sw/bin/homelab-state",
                                   label="migration-hook", timeout=120, check=False)
                if hook.returncode != 0:
                    frozen = detail(lab, "inspect")
                    require(frozen["fence"] == token and frozen["format"] == previous_format
                            and frozen["records_sha256"] == pending["records"]
                            and lab.observe_app() == before, "Failed mock migration left an unresolved state change")
                    return dict(status="hook-failed", operation=token, hook_exit=hook.returncode,
                                snapshot=pending["snapshot"], current=frozen)

        if (before["release"]["revision"] != revision or before["boot_id"] == pending["before"]["boot_id"]
                or any(before[key] != system for key in ("system", "profile", "booted"))):
            after = lab.app_boot(system, revision, before)
        else:
            after = before
        if accepted is None:
            pin_app(lab)
            state = detail(lab, "inspect")
            if not state["ready"]:
                lab.fixture("seed")
        lab.root("app", service, "start", WORKLOAD)
        smoke = detail(lab, "smoke", revision)
        require(smoke["format"] == destination_format and smoke["boot_id"] == after["boot_id"],
                "Read-only smoke did not observe the selected boot and data format")
        if accepted:
            require(smoke["records_sha256"] == pending["records"], "Activation lost acknowledged fixture bytes")
        pending["verified"] = dict(observed=after, smoke=smoke)
        write_json(path, value)

    smoke = detail(lab, "smoke", revision)
    if accepted and smoke["fence"] == token:
        lab.fixture("unfence", token)
        smoke = detail(lab, "smoke", revision)
    require(smoke["fence"] is None and smoke["format"] == destination_format, "Fixture writer fence did not release safely")
    lab.root("app", service, "start", TIMER)
    value.update(previous=accepted, pending=None,
                 accepted={key: pending[key] for key in ("revision", "system", "format")})
    write_json(path, value)
    return dict(status="accepted", before=pending["before"], after=pending["verified"]["observed"], smoke=smoke,
                pre_change=pending["snapshot"], rollback=pending["rollback"], reason=pending["reason"])
