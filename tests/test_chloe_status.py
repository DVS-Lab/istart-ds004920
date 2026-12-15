"""Test public report boundaries and Git publication with no network or real inputs."""
import fcntl
import json
import subprocess
import sys
import time

import pytest

from harmonized.common import ROOT, table, write_json
import publish_chloe_status as monitor
import publish_processing_status as publisher

SUB = "sub-1240 doors"
STEM = "sub-1240_task-doors_run-1"


def recovery_state(root, status, runs=None):
    write_json(root / monitor.WORK / "state.json", dict(status=status, runs=runs or {}, pid=99,
               extra="secret", error="secret" if status == "incomplete" else ""))


def test_reports_include_only_safe_identifiers_and_categories(tmp_path):
    work = tmp_path / monitor.WORK
    recovery_state(tmp_path, "incomplete", {SUB: "failed: missing combined component /private/secret",
                                           "secret": "running", "sub-3186 doors": "verified fits"})
    rows = [dict(unit=f"sub-{10000+i}_ses-01_task-doors_run-1", header="six_present" if i < 735 else "absent",
                 original_status="ready" if i < 735 else "missing_or_invalid", original_acompcor_gap=False,
                 original_reason="secret", warpkit_now="no_magnitude_BOLD_found", missing_now="") for i in range(1408)]
    rows[-1].update(header="short", original_acompcor_gap=True, original_reason="a_comp_cor_05 secret",
                    warpkit_now="missing_WarpKit_files", missing_now="a_comp_cor_05,secret")
    table(work / "rf1_audit.tsv", rows)
    write_json(work / "rf1_summary.json", dict(reviewed=1408, raw_magnitude_runs=1, current_headers_checked=736,
               original_acompcor_gaps=[rows[-1]["unit"]], fieldmaps_to_check=[rows[-1]["unit"]],
               other_short_headers=[], exported_without_six_confirmed_now=[], extra="secret"))
    (work / "controller.log").write_text("secret")
    payload = monitor.collect(tmp_path)
    assert set(payload) == {"chloe-recovery.json", "rf1-audit.json"}
    assert "secret" not in str(payload)
    audit = json.loads(payload["rf1-audit.json"])
    assert audit["status"] == "complete"
    assert audit["counts"]["original_acompcor_gaps"] == 1 and audit["counts"]["reviewed"] == 1408
    assert audit["flagged_runs"][0]["missing_originally"] == ["a_comp_cor_05"]
    assert audit["flagged_runs"][0]["missing_now"] == ["a_comp_cor_05"]
    report = json.loads(payload["chloe-recovery.json"])
    assert report["verified_fits_runs"] == report["failed_runs"] == 1
    assert len(report["runs"]) == 8 and report["runs"][0]["reason"] == "confounds"
    assert not report["package_verified"]
    rows[-1].update(unit="secret")
    table(work / "rf1_audit.tsv", rows)
    assert monitor.rf1_audit(work)["status"] == "invalid"
    write_json(work / "rf1_summary.json", {"error": "secret"})
    assert monitor.rf1_audit(work)["status"] == "failed"
    assert "secret" not in str(monitor.collect(tmp_path))


def test_live_progress_interrupted_and_package_counts(tmp_path):
    work = tmp_path / monitor.WORK
    recovery_state(tmp_path, "running", {SUB: "running"})
    assert monitor.recovery(tmp_path)["status"] == "interrupted"
    attempt = work / STEM / "attempt-a"
    write_json(attempt / "ppi/plan.json", {"secret": 1})
    write_json(attempt / f"fits/{STEM}_model-1_type-ppi_seed-IPL.feat/harmonized_success.json", {"secret": 1})
    with (work / "worker.lock").open("a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        report = monitor.recovery(tmp_path)
        assert report["status"] == "running"
        assert report["runs"][0]["stage"] == "ppi" and report["runs"][0]["ppi_receipts"] == 1
        assert "secret" not in str(report)
    recovery_state(tmp_path, "verified")
    assert monitor.recovery(tmp_path)["status"] == "check_package"
    ready = tmp_path / "derivatives/release-candidates" / monitor.SUPPLEMENT / "READY.json"
    counts = dict(runs=8, maps=448, cope_maps=224, zstat_maps=224, mriqc_available=8)
    write_json(ready, dict(package=monitor.SUPPLEMENT, counts={"istart": counts}))
    assert monitor.recovery(tmp_path)["package_verified"]
    counts["mriqc_available"] = 7
    write_json(ready, dict(package=monitor.SUPPLEMENT, counts={"istart": counts}))
    assert not monitor.recovery(tmp_path)["package_verified"]


def test_final_push_when_worker_finishes_during_first_push_and_git_retries(tmp_path, monkeypatch):
    folder = tmp_path / monitor.MONITOR
    folder.mkdir(parents=True)
    recovery_state(tmp_path, "running", {SUB: "running"})
    calls = []
    def fake(root, payload):
        calls.append(json.loads(payload["chloe-recovery.json"])["status"])
        if len(calls) == 1:
            recovery_state(root, "incomplete", {SUB: "failed: test"})
            guard.close()
        elif len(calls) == 2:
            raise RuntimeError("simulated push failed")
        return "commit"
    monkeypatch.setattr(monitor, "publish", fake)
    monkeypatch.setattr(monitor.time, "sleep", lambda n: None)
    with (tmp_path / monitor.WORK / "worker.lock").open("a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        assert monitor.watch(tmp_path) == 0
    assert calls == ["running", "incomplete", "incomplete"]
    state = monitor.read_json(folder / "state.json")
    assert state["status"] == "finished" and state["last_commit"] == "commit"
    assert not monitor.held(folder / "watch.lock")


def test_real_isolated_git_push_only_updates_recovery_files(tmp_path):
    repo = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", str(repo)], check=True, capture_output=True)
    blob = publisher.git(repo, ["hash-object", "-w", "--stdin"], "unchanged")
    tree = publisher.git(repo, ["mktree"], f"100644 blob {blob}\tREADME.md\n")
    initial = publisher.git(repo, ["commit-tree", tree], "Initial\n")
    publisher.git(repo, ["update-ref", "refs/heads/main", initial])
    original = publisher.publish(tmp_path, {"status.json": '{"archived":true}'}, remote=str(repo))
    recovery_state(tmp_path, "incomplete")
    result = publisher.publish(tmp_path, monitor.collect(tmp_path), remote=str(repo))
    changes = publisher.git(repo, ["diff", "--name-only", original, result]).splitlines()
    assert changes == ["status/linux2/chloe-recovery.json", "status/linux2/rf1-audit.json"]
    assert publisher.git(repo, ["rev-parse", result + "^"]) == original
    assert publisher.git(repo, ["show", "main:status/linux2/status.json"]) == '{"archived":true}'
    with pytest.raises(ValueError, match="allowlist"):
        publisher.publish(tmp_path, {"rf1_audit.tsv": "secret"}, remote=str(repo))


def test_launch_attaches_without_changing_frozen_code_or_restarting(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()
    git("init", "-q")
    code = tmp_path / "code"
    code.mkdir()
    for name in ("monitor_chloe_recovery.sh", "publish_processing_status.py", "publish_chloe_status.py",
                 "verify_chloe_package.py", "verify_chloe_recovery.py", "start_chloe_recovery.sh"):
        (code / name).write_bytes((ROOT / "code" / name).read_bytes())
    # Keep the detached Python subprocess entirely local, even with working credentials.
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
    module = code / "publish_processing_status.py"
    module.write_text(module.read_text().replace(publisher.REMOTE, str(remote)))
    assert publisher.REMOTE not in module.read_text()
    write_json(tmp_path / "config/linux2.json", {})
    git("add", "code", "config")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "snapshot")
    revision = git("rev-parse", "HEAD")
    git("push", str(remote), "HEAD:refs/heads/main")
    work = tmp_path / monitor.WORK
    recovery_state(tmp_path, "incomplete")
    (work / "REVISION").write_text("old\n")
    python = tmp_path / ".venv/bin/python"
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
    launcher = ["bash", str(code / "monitor_chloe_recovery.sh"), revision]
    preview = subprocess.check_output([*launcher, "preview"], text=True, cwd=tmp_path)
    assert "chloe-recovery.json" in preview and "rf1-audit.json" in preview
    folder = tmp_path / monitor.MONITOR
    folder.mkdir()
    with (folder / "watch.lock").open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        assert "Already watching" in subprocess.check_output(launcher, cwd=tmp_path, text=True)
    assert (work / "REVISION").read_text() == "old\n"
    assert monitor.read_json(work / "state.json")["status"] == "incomplete"
    assert not (tmp_path / "work/chloe-recovery-code-old").exists()
    assert "Publisher PID" in subprocess.check_output(launcher, cwd=tmp_path, text=True)
    for _ in range(150):
        state = monitor.read_json(folder / "state.json", {})
        if state.get("status") == "finished":
            break
        time.sleep(.1)
    assert state["status"] == "finished", (folder / "publisher.log").read_text()
    current = publisher.git(remote, ["rev-parse", "refs/heads/main"])
    assert state["last_commit"] == current
    assert publisher.git(remote, ["rev-parse", current + "^"]) == revision
    actual = json.loads(publisher.git(remote, ["show", "main:status/linux2/chloe-recovery.json"]))
    assert actual["status"] == "incomplete" and not actual["package_verified"]


def test_retry_waits_for_new_worker_before_spawning_watcher(tmp_path, monkeypatch):
    recovery_state(tmp_path, "incomplete")
    folder = tmp_path / monitor.WORK
    write_json(folder / "rf1_summary.json", {"error": "test"})
    previous = subprocess.check_output(["git", "hash-object", str(folder / "state.json")], text=True).strip()
    events = []
    def wake(_):
        events.append("waiting")
        recovery_state(tmp_path, "running", {SUB: "running"})
    class Child:
        pid = 123
        def poll(self):
            return 0
    def spawn(*args, **kwargs):
        events.append(monitor.read_json(folder / "state.json")["status"])
        return Child()
    monkeypatch.setattr(monitor.time, "sleep", wake)
    real = subprocess.Popen
    monkeypatch.setattr(monitor.subprocess, "Popen", lambda argv, **kwargs:
                        real(argv, **kwargs) if argv[0] == "git" else spawn(argv, **kwargs))
    assert monitor.start(tmp_path, previous) == 0
    assert events == ["waiting", "running"]
