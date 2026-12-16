"""Synthetic multi-echo recovery. No real scans, remote pushes or imaging programs."""
import fcntl
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pandas as pd
import pytest

import publish_chloe_status as publisher
import recover_rf1 as rf
from harmonized.common import read_table, sha, stamp, table, write_json
from test_chloe_recovery import manifest, metadata, project
from test_workflow_synthetic import environment, simulated_commands


@pytest.fixture
def cohort(project):
    c = project
    work, primary, _ = rf.paths(c)
    work.mkdir()
    root = Path(c["rf1_root"])
    study = primary / "rf1"
    study.mkdir()
    for f in (primary / "istart").glob("*.json"):
        shutil.copyfile(f, study / f.name)
    ready = rf.read(primary / "READY.json")
    ready["counts"]["rf1"] = {"runs": 735}
    write_json(primary / "READY.json", ready)
    roster = [dict(participant_id=f"sub-{13000+i}", session="01", task="doors", run="1") for i in range(735)]
    for name in ("maps", "run_quality"):
        table(study / (name + ".tsv"), roster)
    rows = [dict(subject=str(13000+i), session="01", task="doors", run="1",
                 status="ready" if i < 735 else "missing_or_invalid", reason="") for i in range(1405)]
    write_json(root / "bids/dataset_description.json", {"Name": "test"})
    qc, metrics = [], []
    for sub, ses, task in rf.TARGETS:
        name = rf.stem(sub, ses, task)
        rows.append(dict(subject=sub, session=ses, task=task, run="1", status="missing_or_invalid",
                         reason="Missing required base confounds: a_comp_cor_05"))
        rel = Path(f"sub-{sub}/ses-{ses}")
        visit = root / "bids" / rel
        func = visit / "func"
        func.mkdir(parents=True, exist_ok=True)
        base = root / f"bids/sub-{sub}/ses-01/anat"
        base.mkdir(parents=True, exist_ok=True)
        (base / f"sub-{sub}_ses-01_T1w.nii.gz").write_bytes(b"test")
        fs = root / f"derivatives/freesurfer/sub-{sub}_ses-01/scripts"
        fs.mkdir(parents=True, exist_ok=True)
        (fs / "recon-all.done").write_text("original")
        for p in ("mri/aparc+aseg.mgz", "mri/brain.mgz",
                  *[f"surf/{hemi}.{part}" for hemi in ("lh", "rh") for part in ("white", "pial", "sphere.reg")]):
            (fs.parent / p).parent.mkdir(exist_ok=True)
            (fs.parent / p).write_text("anatomy")
        example = root / "derivatives/fmriprep/sub-10317/ses-01/func"
        old = root / "derivatives/fmriprep" / rel / "func"
        old.mkdir(parents=True, exist_ok=True)
        (old / (name + "_part-mag_desc-confounds_timeseries.tsv")).write_text(
            "\t".join(rf.common.COMPONENTS[:5]) + "\n")
        (func / (name + "_sbref.nii.gz")).write_bytes(b"sbref")
        (func / (name + "_events.tsv")).write_text("onset\tduration\ttrial_type\n1\t2\tdecision\n5\t1\twin\n9\t1\tloss\n")
        intended = []
        for i in range(1, 5):
            prefix = f"{name}_echo-{i}_part-mag_bold"
            shutil.copyfile(next(example.glob(f"*_task-{task}_*preproc_bold.nii.gz")), func / (prefix + ".nii.gz"))
            intended.append(f"ses-{ses}/func/{prefix}.nii.gz")
            write_json(func / (prefix + ".json"), dict(EchoTime=i*.01, RepetitionTime=rf.TR))
        prefix = name.replace("_task-", "_acq-")
        write_json(visit / "fmap" / (prefix + "_fieldmap.json"), dict(IntendedFor=intended, Units="Hz"))
        for suffix in ("_fieldmap.nii.gz", "_magnitude.nii.gz", "_magnitude.json"):
            (visit / "fmap" / (prefix + suffix)).write_text("test")
        iqm = root / "derivatives/mriqc" / rel / "func" / (name + "_echo-2_part-mag_bold.json")
        write_json(iqm, dict(fd_mean=.19, tsnr=41, provenance={"version": "test"}))
        qc.append(dict(subject=sub, session=ses, task=task, run="1", mriqc_json=iqm.relative_to(root),
                       qc_status="outlier" if sub == "11881" else "pass", outlier_reasons="coverage"))
        metrics.append(dict(participant_id="sub-" + sub, session=ses, task=task, run="1", mriqc_status="available",
                            mriqc_echo="2", mriqc_source_sha256=sha(iqm)))
    table(root / "qc/run_qc.tsv", qc)
    table(study / "run_availability.tsv", rows)
    table(study / "mriqc_metrics.tsv", metrics)
    manifest(study)
    return c


@pytest.mark.parametrize("parallel", [False, True])
def test_recovery_and_retry(cohort, simulated_commands, monkeypatch, parallel):
    c = cohort
    work, primary, dest = rf.paths(c)
    root = Path(c["rf1_root"])
    istart = rf.common.paths(c)[0]
    write_json(istart / "state.json", {"status": "running"})
    protected = {p: stamp(p, full=True) for d in (primary, istart, root) for p in d.rglob("*") if p.is_file()}
    calls = []
    def prepare(argv, log, cwd):
        name = cwd.parent.name
        calls.append(name)
        assert cwd.is_relative_to(work) and "--return-all-components" in argv
        assert "--me-output-echos" in argv and "--fs-no-reconall" not in argv and "--mem" not in argv
        assert "--use-syn-sdc" not in argv and f"{cwd}/bids:/data:ro" in argv
        assert f"{cwd}/freesurfer:/fs" in argv and str(root) not in " ".join(argv)
        assert len(list((cwd / "bids").rglob("*_bold.nii.gz"))) == 4
        target, = [target for target in rf.TARGETS if rf.stem(*target) == name]
        sub, ses, task = target
        assert (cwd / f"bids/sub-{sub}/ses-01/anat/sub-{sub}_ses-01_T1w.nii.gz").is_file()
        copied = cwd / f"freesurfer/sub-{sub}_ses-01/scripts/recon-all.done"
        assert copied.read_text() == "original"
        copied.write_text("changed private copy")
        visit = cwd / f"fmriprep/sub-{sub}/ses-{ses}"
        func = visit / "func"
        func.mkdir(parents=True)
        source = root / "derivatives/fmriprep"
        shutil.copyfile(source / "dataset_description.json", cwd / "fmriprep/dataset_description.json")
        for p in (source / "sub-10317/ses-01/func").glob(f"*_task-{task}_*"):
            shutil.copyfile(p, func / p.name.replace(f"sub-10317_ses-01_task-{task}_run-1", name + "_part-mag"))
        for i in range(1, 5):
            path = cwd / f"bids/sub-{sub}/ses-{ses}/func/{name}_echo-{i}_part-mag_bold.nii.gz"
            shutil.copyfile(path, func / f"{name}_echo-{i}_part-mag_desc-preproc_bold.nii.gz")
        conf = func / (name + "_part-mag_desc-confounds_timeseries.tsv")
        frame = pd.read_csv(conf, sep="\t")
        frame["framewise_displacement"] = frame["framewise_displacement"].abs()
        frame["non_steady_state_outlier00"] = 0
        frame["a_comp_cor_06"] = 15
        frame.to_csv(conf, sep="\t", index=False)
        metadata(conf)
        (visit / "figures").mkdir()
        fail = target == rf.TARGETS[1] and calls.count(name) == 1
        method = "None" if fail else "FMB (fieldmap-based) - directly measured B0 map"
        (visit / "figures" / (name + "_part-mag_desc-summary_bold.html")).write_text(
            f"<li>Susceptibility distortion correction: {method}</li>")
    monkeypatch.setattr(rf, "command", prepare)
    expected = [rf.stem(*t) for t in rf.TARGETS]
    if parallel:
        import parallel_recovery as helper
        from harmonized.common import lock
        unit = expected.pop()
        expected.insert(0, unit)
        private = work / "parallel-test"
        private.mkdir()
        (work / "templateflow").mkdir()
        write_json(work / "state.json", dict(status="running", runs={rf.stem(*rf.TARGETS[1]): "running"}))
        with lock(work / "worker.lock"):
            assert helper.compute(c, "rf1", unit, rf.TARGETS[-1], private) == "ready for worker"
            assert not helper.eligible(c, "rf1", unit)
        assert (private / unit).resolve() == (work / unit).resolve()
    with pytest.raises(ValueError, match="Incomplete recovery"):
        rf.worker(c)
    state = rf.read(work / "state.json")
    assert list(state["runs"].values()).count("verified fits") == 2, state
    assert len(calls) == 3 and not dest.exists()
    rf.worker(c)
    assert calls == expected + [rf.stem(*rf.TARGETS[1])]
    assert len([a for a in simulated_commands if a[0] == "feat"]) == 21
    assert not any("resample_to_rf1_grid" in " ".join(a) for a in simulated_commands)
    assert all(stamp(p, full=True) == rec for p, rec in protected.items())
    assert len(read_table(dest / "rf1/maps.tsv")[1]) == 168
    quality = read_table(dest / "rf1/run_quality.tsv")[1]
    assert {r["mriqc_echo"] for r in quality} == {"2"}
    assert [r["original_qc_status"] for r in quality] == ["pass", "outlier", "outlier"]
    assert {r["session"] for r in quality} == {"01", "02"}
    payload = publisher.collect(Path(c["istart_root"]), rf1=True)
    assert set(payload) == {"rf1-recovery.json"} and "coverage" not in str(payload)
    report = json.loads(payload["rf1-recovery.json"])
    assert report["package_verified"] and report["verified_fits_runs"] == 3
    script = [sys.executable, str(dest / "VERIFY_PACKAGE.py")]
    assert "PASS" in subprocess.check_output(script, text=True)
    rf.worker(c)
    assert len(calls) == 4
    image = next(dest.rglob("*_statmap.nii.gz"))
    image.write_bytes(b"bad")
    with pytest.raises(ValueError, match="mismatch"):
        rf.worker(c)
    assert image.read_bytes() == b"bad" and not publisher.recovery(Path(c["istart_root"]), True)["package_verified"]


def test_stops_on_hold_wrong_echo_changed_baseline_or_missing_raw_echo(cohort, tmp_path):
    c = cohort
    sub, ses, task = rf.TARGETS[0]
    root = Path(c["rf1_root"])
    hold = root / "code/task_availability_holds.tsv"
    table(hold, [dict(subject=sub, session=ses, task=task, run="1", reason="review")])
    with pytest.raises(ValueError, match="policy"):
        rf.policy(c, sub, ses, task)
    with pytest.raises(ValueError, match="echo-2"):
        rf.mriqc(c, sub, ses, task, {"mriqc_json": "wrong"})
    with pytest.raises(ValueError, match="outside"):
        rf.policy(c, sub, "01", task)
    path = rf.paths(c)[1] / "rf1/run_availability.tsv"
    path.write_text(path.read_text().replace("a_comp_cor_05", "a_comp_cor_04"))
    with pytest.raises(ValueError, match="Original table"):
        rf.baseline(c)
    path = next((root / f"bids/sub-{sub}/ses-{ses}/func").glob("*_echo-4_*bold.nii.gz"))
    path.rename(path.with_suffix(".old"))
    with pytest.raises(ValueError, match="four RF1"):
        rf.stage(c, tmp_path / "attempt", rf.TARGETS[0])


def test_separate_publisher_with_active_istart_lock(tmp_path, monkeypatch):
    original = tmp_path / publisher.MONITOR
    original.mkdir(parents=True)
    rf_monitor = tmp_path / publisher.RF1_MONITOR
    rf_monitor.mkdir()
    write_json(tmp_path / rf.WORK / "state.json", dict(status="incomplete",
               runs={rf.stem(*rf.TARGETS[1]): "failed: WarpKit fieldmap /private/secret"}))
    def fake(folder, data):
        assert folder == rf_monitor and list(data) == ["rf1-recovery.json"]
        assert "secret" not in str(data)
        report = json.loads(data["rf1-recovery.json"])
        assert report["planned"] == 3 and report["failed_runs"] == 1
        assert report["runs"][1]["reason"] == "fieldmap"
        return "rf1-only"
    monkeypatch.setattr(publisher, "publish", fake)
    with (original / "watch.lock").open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        assert publisher.watch(tmp_path, True) == 0
    assert not (original / "state.json").exists()
    assert rf.read(rf_monitor / "state.json")["last_commit"] == "rf1-only"


def test_detached_launcher_and_publisher_with_local_remote(tmp_path):
    """Use a deliberately incomplete local baseline. No real project paths or network."""
    import time
    import publish_processing_status as gitstatus
    from harmonized.common import ROOT

    repo = tmp_path / "project"
    remote = tmp_path / "remote.git"
    repo.mkdir()
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()
    git("init", "-q")
    git("init", "--bare", str(remote))
    for folder in ("code", "templates", "vendor"):
        shutil.copytree(ROOT / folder, repo / folder, ignore=shutil.ignore_patterns("__pycache__"))
    guide = "docs/RF1_RECOVERY_README.txt"
    (repo / "docs").mkdir()
    shutil.copyfile(ROOT / guide, repo / guide)
    source = repo / "code/publish_processing_status.py"
    source.write_text(source.read_text().replace(gitstatus.REMOTE, str(remote)))
    assert gitstatus.REMOTE not in source.read_text()
    cfg = rf.read(ROOT / "config/linux2.json")
    for k, v in cfg.items():
        if isinstance(v, str):
            cfg[k] = str(repo if k == "istart_root" else tmp_path / k)
    write_json(repo / "config/linux2.json", cfg)
    write_json(repo / "status/linux2/chloe-recovery.json", {"status": "running"})
    write_json(repo / "status/linux2/rf1-audit.json", {"status": "complete"})
    git("add", "code", "config", "templates", "vendor", "docs", "status")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "snapshot")
    head = git("rev-parse", "HEAD")
    git("push", str(remote), "HEAD:refs/heads/main")
    python = repo / ".venv/bin/python"
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
    write_json(rf.paths(cfg)[1] / "READY.json", {"export_profile": "test"})
    start = ["bash", "code/start_rf1_recovery.sh", head]
    output = subprocess.check_output([*start, "launch"], text=True, cwd=repo)
    assert "Publisher PID" in output and "Started RF1 recovery" in output
    monitor = repo / publisher.RF1_MONITOR
    for _ in range(150):
        state = publisher.read_json(monitor / "state.json", {})
        if state.get("status") == "finished":
            break
        time.sleep(.1)
    assert state.get("status") == "finished", (monitor / "publisher.log").read_text()
    assert (repo / rf.WORK / "REVISION").read_text().strip() == head
    assert "incomplete" in subprocess.check_output([*start, "status"], cwd=repo, text=True)
    changes = gitstatus.git(remote, ["diff", "--name-only", head, "refs/heads/main"])
    assert changes == "status/linux2/rf1-recovery.json"
    report = json.loads(gitstatus.git(remote, ["show", "main:status/linux2/rf1-recovery.json"]))
    assert report["status"] == "incomplete" and report["planned"] == 3
    assert not (repo / publisher.WORK).exists() and not (repo / publisher.MONITOR).exists()
