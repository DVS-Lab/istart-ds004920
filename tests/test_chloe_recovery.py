"""Exercise the isolated Linux2 supplement with simulated imaging programs."""
from pathlib import Path
import shutil
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest

import recover_chloe as recovery
from harmonized.common import read_table, sha, stamp, table, write_json
from test_ppi import seed_assets
from test_workflow_synthetic import environment, simulated_commands


def manifest(study):
    table(study / "checksums.tsv", [dict(file=str(p.relative_to(study)), sha256=sha(p), bytes=p.stat().st_size)
          for p in sorted(study.rglob("*")) if p.is_file() and p.name != "checksums.tsv"])


def metadata(path):
    write_json(path.with_suffix(".json"), {col: dict(Method="aCompCor", Mask="combined", Retained=True)
                                         for col in recovery.COMPONENTS})


@pytest.fixture
def project(environment, monkeypatch, tmp_path):
    c, config, legacy = environment
    c["rf1_sessions"] = ["01", "02"]
    root = Path(c["istart_root"])
    work, primary, dest = recovery.paths(c)
    work.mkdir()
    original = primary / "istart"
    original.mkdir(parents=True)
    seed_assets(c)
    seed_map = {r["seed"]: r["sha256"] for r in recovery.read(root / "masks/seed_manifest.json")["seeds"]}
    monkeypatch.setattr(recovery, "CONFIG", config)
    monkeypatch.setattr(recovery.environment, "configure", lambda cfg: None)
    monkeypatch.setattr(recovery.shutil, "which", lambda tool: str(config))
    monkeypatch.setenv("IMAGING_PYTHON", "test")
    Path(c["container"]).write_text("container")
    monkeypatch.setattr(recovery, "container_info", lambda cfg: dict(runtime="apptainer", licenses="/licenses",
                        image=stamp(cfg["container"], full=True)))
    monkeypatch.setattr(recovery.handoff, "work", lambda: pytest.fail("Primary cache"))
    monkeypatch.setattr(recovery.handoff, "destination", lambda: pytest.fail("Primary export"))
    write_json(primary / "READY.json", dict(export_profile=recovery.handoff.EXPORT_PROFILE,
               counts={"istart": {"runs": 106}}))
    ready = [dict(participant_id=f"sub-{4000+i}", session="n/a", task="doors", run=1) for i in range(106)]
    for name in ("maps", "run_quality"):
        table(original / (name + ".tsv"), ready)
    write_json(original / "dataset_description.json", {"Name": "test"})
    write_json(original / "run_quality.json", {})
    for model, seed in [("activation", None)] + [("ppi" + v, k) for k, v in recovery.handoff.SEEDS.items()]:
        for contrast in recovery.handoff.CONTRASTS.values():
            for stat in ("effect", "z"):
                write_json(original / f"model-{model}_contrast-{contrast}_stat-{stat}_statmap.json",
                           dict(Seed=seed, SeedMaskSHA256=seed_map.get(seed)))
    availability, metrics = [], []
    bids = root / "bids"
    deriv = root / "derivatives/fmriprep"
    for (sub, task), n in recovery.TARGETS.items():
        stem = f"sub-{sub}_task-{task}_run-1"
        reason = ("Missing required base confounds: " + ",".join(recovery.COMPONENTS[n:]) if n is not None
                  else "Expected one unsmoothed non-echo fMRIPrep MNI BOLD, found 0: []")
        availability.append(dict(subject=sub, session="", task=task, run=1, reason=reason, status="missing_or_invalid"))
        folder = bids / ("sub-" + sub)
        (folder / "anat").mkdir(parents=True, exist_ok=True)
        (folder / "anat" / f"sub-{sub}_T1w.nii.gz").write_text("T1")
        raw = folder / "func"
        raw.mkdir(exist_ok=True)
        shutil.copyfile(bids / f"sub-1001/func/sub-1001_task-{task}_run-1_events.tsv", raw / (stem + "_events.tsv"))
        shutil.copyfile(next((deriv / "sub-1001/func").glob(f"*_task-{task}_*preproc_bold.nii.gz")),
                        raw / (stem + "_bold.nii.gz"))
        write_json(raw / (stem + "_bold.json"), dict(RepetitionTime=1.75, PhaseEncodingDirection="j-", TotalReadoutTime=.04))
        if sub != "3186":
            write_json(folder / "fmap" / (stem + "_phasediff.json"),
                       dict(EchoTime1=.004, EchoTime2=.006, IntendedFor=["func/" + stem + "_bold.nii.gz"]))
            for suffix in ("phasediff", "magnitude1", "magnitude2"):
                (folder / "fmap" / f"{stem}_{suffix}.nii.gz").write_text("GRE")
        iqm = root / f"derivatives/mriqc/sub-{sub}/func/{stem}_bold.json"
        write_json(iqm, dict(provenance={"version": "24.1"}, fd_mean=.45, tsnr=31))
        metrics.append(dict(participant_id="sub-" + sub, session="n/a", task=task, run=1, mriqc_source_sha256=sha(iqm)))
    table(original / "run_availability.tsv", availability)
    table(original / "mriqc_metrics.tsv", metrics)
    manifest(original)
    write_json(root / "work/bids-stage.json", dict(snapshot=recovery.SNAPSHOT,
               files=[stamp(p, full=True) for p in bids.rglob("*") if p.is_file()]))
    return c


def test_rf1_full_audit_beyond_200_and_current_headers(project):
    c = project
    work, primary, _ = recovery.paths(c)
    rows = [dict(subject=str(12000+i), session="02", task="doors", run=1, status="ready", reason="")
            for i in range(735)]
    rows.extend(dict(subject=str(13000+i), session="02", task="doors", run=1, status="missing_or_invalid",
                     reason="No preprocessed BOLD") for i in range(671))
    gap = dict(subject="10866", session="02", task="socialdoors", run=1, status="missing_or_invalid",
               reason="Missing required base confounds: a_comp_cor_05")
    rows.extend([gap, dict(gap, subject="11881", status="held", reason="hold")])
    for sub in ("10866", "11881"):
        folder = Path(c["rf1_root"]) / f"bids/sub-{sub}/ses-02"
        (folder / "func").mkdir(parents=True)
        bold = f"sub-{sub}_ses-02_task-socialdoors_run-1_echo-1_part-mag_bold.nii.gz"
        (folder / "func" / bold).touch()
        if sub == "10866":
            base = f"sub-{sub}_ses-02_acq-socialdoors_run-1"
            write_json(folder / "fmap" / (base + "_fieldmap.json"), dict(Units="Hz", IntendedFor=["ses-02/func/" + bold]))
            for suffix in ("_magnitude.json", "_fieldmap.nii.gz", "_magnitude.nii.gz"):
                (folder / "fmap" / (base + suffix)).touch()
        header = Path(c["rf1_root"]) / f"derivatives/fmriprep/sub-{sub}/ses-02/func"
        header.mkdir(parents=True)
        (header / f"sub-{sub}_ses-02_task-socialdoors_run-1_part-mag_desc-confounds_timeseries.tsv").write_text(
            "\t".join(recovery.COMPONENTS[:5]) + "\n")
    table(primary / "rf1/run_availability.tsv", rows)
    manifest(primary / "rf1")
    audit = recovery.audit_rf1(c)
    assert audit["original_acompcor_gaps"] == ["sub-10866_ses-02_task-socialdoors_run-1"]
    assert audit["other_short_headers"] == ["sub-11881_ses-02_task-socialdoors_run-1"]
    assert audit["fieldmaps_to_check"] == ["sub-11881_ses-02_task-socialdoors_run-1"]
    assert audit["raw_magnitude_runs"] == 2
    assert len(read_table(work / "rf1_audit.tsv")[1]) == 1408


@pytest.mark.parametrize("bad", ["wrong_mask", "not_retained", "nan", "duplicate", "missing"])
def test_no_padding_or_substitution(tmp_path, bad):
    path = tmp_path / "test.tsv"
    metadata(path)
    matrix = pd.DataFrame(np.random.default_rng(31).normal(size=(25, len(recovery.BASE))), columns=recovery.BASE)
    if bad in ("wrong_mask", "not_retained"):
        meta = recovery.read(path.with_suffix(".json"))
        meta["a_comp_cor_05"].update({"Mask": "WM"} if bad == "wrong_mask" else {"Retained": False})
        write_json(path.with_suffix(".json"), meta)
    if bad == "nan":
        matrix.loc[3, "a_comp_cor_05"] = np.nan
    if bad == "duplicate":
        matrix["a_comp_cor_05"] = matrix["a_comp_cor_00"]
    if bad == "missing":
        del matrix["a_comp_cor_05"]
    matrix.to_csv(path, sep="\t", index=False)
    with pytest.raises(ValueError):
        recovery.six_components(path, len(matrix))


def test_original_overlap_or_hold_stops_recovery(project):
    c = project
    _, primary, _ = recovery.paths(c)
    table(Path(c["istart_dispositions"]), [dict(subject="1240", session="", task="doors", run="1",
           decision="review", reason="review", evidence="test")])
    with pytest.raises(ValueError, match="disposition"):
        recovery.policy(c, "1240", "doors")
    for name in ("maps", "run_quality"):
        path = primary / "istart" / (name + ".tsv")
        path.write_text(path.read_text().replace("sub-4000", "sub-1240"))
    manifest(primary / "istart")
    with pytest.raises(ValueError, match="Baseline differs"):
        recovery.baseline(c)


@pytest.mark.parametrize("parallel", [False, True])
def test_full_recovery_resume_and_standalone_verifier(project, simulated_commands, monkeypatch, parallel):
    c = project
    root = Path(c["istart_root"])
    work, primary, dest = recovery.paths(c)
    original = {p: stamp(p) for source in (primary, root / "bids", root / "derivatives/fmriprep")
                for p in source.rglob("*") if p.is_file()}
    calls = []
    def container(argv, log, cwd):
        sub = argv[argv.index("--participant-label") + 1]
        task, = recovery.read(cwd / "filters.json")["bold"]["task"]
        calls.append((sub, task))
        assert ("--use-syn-sdc" in argv) == (sub == "3186") and "--return-all-components" in argv
        assert "--mem" not in argv and f"{root}/bids:{root}/bids:ro" in argv
        assert cwd.is_relative_to(work)
        folder = cwd / "fmriprep" / ("sub-" + sub)
        source = root / "derivatives/fmriprep"
        (folder / "func").mkdir(parents=True)
        shutil.copyfile(source / "dataset_description.json", folder.parent / "dataset_description.json")
        for p in (source / "sub-1001/func").glob(f"*_task-{task}_*"):
            shutil.copyfile(p, folder / "func" / p.name.replace("1001", sub))
        stem = f"sub-{sub}_task-{task}_run-1"
        conf = folder / "func" / (stem + "_desc-confounds_timeseries.tsv")
        frame = pd.read_csv(conf, sep="\t")
        frame["framewise_displacement"] = frame["framewise_displacement"].abs()
        frame["non_steady_state_outlier00"] = 0
        frame["a_comp_cor_06"] = 12
        frame.to_csv(conf, sep="\t", index=False)
        metadata(conf)
        (folder / "figures").mkdir()
        sdc = 'FLB ("fieldmap-less", SyN-based)' if sub == "3186" else 'FMB (fieldmap-based) - phase-difference map'
        if (sub, task) == ("3186", "doors") and calls.count((sub, task)) == 1:
            sdc = "None"
        (folder / "figures" / (stem + "_desc-summary_bold.html")).write_text(
            f"<li>Susceptibility distortion correction: {sdc}</li>")
    monkeypatch.setattr(recovery, "command", container)
    expected = list(recovery.TARGETS)
    if parallel:
        import parallel_recovery as helper
        from harmonized.common import lock
        target = expected.pop()
        expected.insert(0, target)
        unit = "sub-3186_task-socialdoors_run-1"
        private = work / "parallel-test"
        private.mkdir()
        (work / "templateflow").mkdir()
        write_json(work / "state.json", dict(status="running", runs={"sub-3223 doors": "running"}))
        with lock(work / "worker.lock"):
            assert helper.compute(c, "istart", unit, target, private) == "ready for worker"
            assert not helper.eligible(c, "istart", unit)
        assert (private / unit).resolve() == (work / unit).resolve()
        assert not (work / unit).is_symlink()
    with pytest.raises(ValueError, match="Incomplete recovery"):
        recovery.worker(c)
    status = recovery.read(work / "state.json")
    assert expected == calls and not dest.exists()
    assert "fieldmapless_SyN" in status["runs"]["sub-3186 doors"]
    assert list(status["runs"].values()).count("verified fits") == 7, status
    recovery.worker(c)
    assert len(calls) == 9 and calls[-1] == ("3186", "doors")
    assert len(list((work / "sub-3186_task-doors_run-1").glob("attempt-*"))) == 2
    assert all(stamp(p) == s for p, s in original.items())
    assert len(read_table(dest / "istart/maps.tsv")[1]) == 448
    assert len([cmd for cmd in simulated_commands if cmd[0] == "feat"]) == 56
    recovery.worker(c)
    assert len(calls) == 9
    script = [sys.executable, str(dest / "VERIFY_PACKAGE.py")]
    assert "PASS" in subprocess.check_output(script, text=True)
    target = next(dest.rglob("*_statmap.nii.gz"))
    target.write_bytes(b"corrupt")
    assert subprocess.run(script).returncode == 1
    with pytest.raises(ValueError, match="mismatch"):
        recovery.worker(c)
    assert target.read_bytes() == b"corrupt"


def test_snapshot_launcher_does_not_switch_checkout(tmp_path):
    root = recovery.ROOT
    repo = tmp_path / "project"
    repo.mkdir()
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()
    git("init", "-q")
    for path in ("code", "config", "templates", "vendor"):
        shutil.copytree(root / path, repo / path, ignore=shutil.ignore_patterns("__pycache__"))
    (repo / "docs").mkdir()
    shutil.copyfile(root / "docs/CHLOE_RECOVERY_README.txt", repo / "docs/CHLOE_RECOVERY_README.txt")
    git("add", "code", "config", "templates", "vendor", "docs")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "snapshot")
    revision = git("rev-parse", "HEAD")
    source = repo / "code/recover_chloe.py"
    source.write_text("local edit\n")
    script = repo / "code/start_chloe_recovery.sh"
    python = repo / ".venv/bin/python"
    python.parent.mkdir(parents=True)
    python.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    python.chmod(0o755)
    ready = repo / "derivatives/release-candidates" / recovery.PRIMARY / "READY.json"
    write_json(ready, {})
    snapshot = repo / "work" / ("chloe-recovery-code-" + revision)
    for op in ["launch", "status", "launch"]:
        args = subprocess.check_output(["bash", str(script), revision, op], cwd=repo, text=True).splitlines()
        assert args == [str(snapshot / "code/recover_chloe.py"), op]
    assert (repo / "work/chloe-recovery-v1/REVISION").read_text().strip() == revision
    assert source.read_text() == "local edit\n"
    assert sha(snapshot / "code/recover_chloe.py") == sha(root / "code/recover_chloe.py")
    assert "launch" in subprocess.check_output([sys.executable, str(snapshot / "code/recover_chloe.py"), "--help"],
                                             cwd=repo, text=True)
