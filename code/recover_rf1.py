#!/usr/bin/env python3
"""Run the three audited RF1 recoveries in independent, private workspaces."""
from __future__ import annotations

import argparse
import csv
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import traceback

import nibabel as nib
import numpy as np

from harmonized import environment, inputs
from harmonized.common import (command, config, grid, image_info, key, lock, now,
                               read_table, sha, stamp, unique, verify, write_json)
from verify_chloe_package import index_table, require, run_key
from verify_rf1_recovery import CORRECTION, SUPPLEMENT, TARGETS, WORK, check, stem
import recover_chloe as common
from recover_chloe import handoff, original_table, read

TR = 1.615
FILTERS = {name: dict(datatype="func", suffix=name, part=[None, "mag"]) for name in ("bold", "sbref")}


def paths(c):
    primary = common.paths(c)[1]
    return Path(c["istart_root"]) / WORK, primary, primary.parent / SUPPLEMENT


def baseline(c):
    _, primary, dest = paths(c)
    require(not dest.exists() and not dest.is_symlink(), "Existing RF1 supplement preserved")
    ready = read(primary / "READY.json")
    require(ready["export_profile"] == handoff.EXPORT_PROFILE and ready["counts"]["rf1"]["runs"] == 735,
            "Unexpected original RF1 release")
    study = primary / "rf1"
    availability = index_table(original_table(study, "run_availability.tsv"), key)
    exported = index_table(original_table(study, "run_quality.tsv"), run_key)
    maps = {run_key(r) for r in read_table(original_table(study, "maps.tsv"))[1]}
    require(len(availability) == 1408 and len(exported) == 735 and maps == set(exported), "RF1 roster mismatch")
    for sub, ses, task in TARGETS:
        row = availability[sub, ses, task, "1"]
        require(("sub-" + sub, ses, task, 1) not in maps and row["status"] == "missing_or_invalid"
                and row["reason"] == "Missing required base confounds: a_comp_cor_05",
                f"Unexpected original status for {stem(sub, ses, task)}")
    return [stamp(primary / "READY.json"), stamp(study / "checksums.tsv")]


def policy(c, sub, ses, task):
    require((sub, ses, task) in TARGETS, "Run outside the audited RF1 set")
    maps, excluded, sources = inputs.policy(c)
    k = (sub, ses, task, "1")
    require(sub not in excluded and not maps["holds"].get(k, {}).get("reason")
            and maps["rf1_dispositions"].get(k, {}).get("decision") in (None, "include"),
            f"Existing RF1 policy prevents recovery for {k}")
    return excluded, sources, maps["qc"][k]


def mriqc(c, sub, ses, task, qc):
    """Match the single original echo, including its exact source hash."""
    root = Path(c["rf1_root"])
    path = root / qc["mriqc_json"]
    name = stem(sub, ses, task)
    expected = root / f"derivatives/mriqc/sub-{sub}/ses-{ses}/func/{name}_echo-2_part-mag_bold.json"
    require(path == expected and path.is_file(), "Check the recorded MRIQC echo-2 source")
    previous = index_table(original_table(paths(c)[1] / "rf1", "mriqc_metrics.tsv"), run_key)
    prior = previous[("sub-" + sub, ses, task, 1)]
    require(prior["mriqc_status"] == "available" and prior["mriqc_echo"] == "2"
            and prior["mriqc_source_sha256"] == sha(path), "Original RF1 MRIQC record changed")
    return path


def copy_input(source, target):
    require(source.is_file(), f"Missing source {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    before = stamp(source, full=True)
    with source.open("rb") as src, target.open("xb") as dst:
        shutil.copyfileobj(src, dst, length=8 * 1024 * 1024)
    require(sha(target) == before["sha256"], f"Input copy mismatch: {target}")
    return before


def copy_anatomy(root, attempt, sub, sessions):
    """Use only a matching private FreeSurfer copy. No live subjects directory is mounted."""
    directory = attempt / "freesurfer"
    directory.mkdir()
    basename = "sub-" + sub + (f"_ses-{sessions[0]}" if len(sessions) == 1 else "")
    source = root / "derivatives/freesurfer" / basename
    if not source.exists() and not source.is_symlink():
        return {"method": "new_private_reconstruction", "subject": basename}
    require(source.is_dir() and not source.is_symlink() and not list((source / "scripts").glob("IsRunning*")),
            f"Check the FreeSurfer subject directory for {basename}")
    required = ["scripts/recon-all.done", "mri/aparc+aseg.mgz", "mri/brain.mgz",
                *[f"surf/{hemi}.{part}" for hemi in ("lh", "rh") for part in ("white", "pial", "sphere.reg")]]
    if not all((source / p).is_file() for p in required):
        return {"method": "new_private_reconstruction", "subject": basename}
    manifest = []
    for path in sorted(source.rglob("*")):
        if path.is_dir():
            require(not path.is_symlink(), "Unexpected directory link in FreeSurfer subject")
            continue
        manifest.append(copy_input(path, directory / basename / path.relative_to(source)))
    require(manifest and not list((source / "scripts").glob("IsRunning*")), "Check the FreeSurfer copy")
    return {"method": "private_copy", "subject": basename, "originals": manifest}


def stage(c, attempt, target):
    """Physically restrict the BIDS view to one run, retaining baseline anatomy for visit 02."""
    sub, ses, task = target
    name = stem(*target)
    root = Path(c["rf1_root"])
    bids = root / "bids"
    subject = bids / f"sub-{sub}"
    visit = subject / f"ses-{ses}"
    func = visit / "func"
    previous = root / f"derivatives/fmriprep/sub-{sub}/ses-{ses}/func"
    old = unique(previous.glob(name + "_*desc-confounds_timeseries.tsv"), "original RF1 confounds")
    with old.open(encoding="utf-8-sig") as stream:
        header = next(csv.reader(stream, delimiter="\t"))
    require([col for col in common.COMPONENTS if col not in header] == ["a_comp_cor_05"],
            "Current RF1 header differs from audited gap")
    require(common.rf1_fieldmap(root, *target, "1") == "linked", "Check WarpKit associations")
    files = [bids / "dataset_description.json"]
    files += [p for p in bids.glob("*.json") if p.name != "dataset_description.json"
              and (not p.name.startswith("task-") or p.name.startswith(f"task-{task}_"))]
    sessions = []
    for visit_id in sorted({"01", ses}):
        folder = subject / f"ses-{visit_id}/anat"
        if list(folder.glob("*_T1w.nii.gz")):
            sessions.append(visit_id)
            files.extend(p for p in folder.iterdir() if p.name.endswith((".nii.gz", ".json")))
    require("01" in sessions, "Missing baseline T1w")
    echoes = sorted(func.glob(name + "_echo-*_part-mag_bold.nii.gz"))
    require(echoes == [func / f"{name}_echo-{e}_part-mag_bold.nii.gz" for e in range(1, 5)],
            "Expected four RF1 magnitude echoes")
    times = []
    for echo in echoes:
        meta = echo.with_name(echo.name.removesuffix(".nii.gz") + ".json")
        values = read(meta)
        require(np.isclose(values["RepetitionTime"], TR), "RF1 echo TR mismatch")
        times.append(float(values["EchoTime"]))
        grid(echo, echoes[0])
        files.extend([echo, meta])
    shapes = {nib.load(p).shape for p in echoes}
    require(len(shapes) == 1 and len(next(iter(shapes))) == 4 and times[0] > 0 and np.all(np.diff(times) > 0),
            "RF1 echo timing or dimensions differ")
    refs = [p for p in func.glob(name + "_*sbref.nii.gz") if "_part-phase_" not in p.name]
    require(refs, "No RF1 SBRef")
    for ref in refs:
        files.append(ref)
        meta = ref.with_name(ref.name.removesuffix(".nii.gz") + ".json")
        if meta.is_file():
            files.append(meta)
    for suffix in ("fieldmap", "magnitude"):
        for ext in ("nii.gz", "json"):
            files.append(visit / "fmap" / f"{name.replace('_task-', '_acq-')}_{suffix}.{ext}")
    event = func / (name + "_events.tsv")
    inputs.events(event, nib.load(echoes[0]).shape[3] * TR)
    files.append(event)
    originals = [copy_input(p, attempt / "bids" / p.relative_to(bids)) for p in files]
    anatomy = copy_anatomy(root, attempt, sub, sessions)
    write_json(attempt / "inputs.json", dict(raw=originals, anatomy=anatomy, original_confounds=stamp(old)),
               exclusive=True)
    return attempt / "bids" / event.relative_to(bids)


def prep_command(c, info, attempt, sub, *, cache=None):
    cache = cache or paths(c)[0] / "templateflow"
    write_json(attempt / "filters.json", FILTERS, exclusive=True)
    for d in ("scratch", "fmriprep", "mpl"):
        (attempt / d).mkdir()
    # No production BIDS, preprocessing, or FreeSurfer directory is bound for writing.
    cmd = [info["runtime"], "run", "--cleanenv"]
    for binding in (f"{attempt / 'bids'}:/data:ro", f"{attempt / 'filters.json'}:/filters.json:ro",
                    f"{attempt / 'fmriprep'}:/out", f"{attempt / 'freesurfer'}:/fs",
                    f"{attempt / 'scratch'}:/scratch", f"{attempt / 'mpl'}:/opt/mplconfigdir",
                    f"{cache}:/opt/templateflow", f"{info['licenses']}:/opts:ro"):
        cmd.extend(["--bind", binding])
    return cmd + ["--env", "TEMPLATEFLOW_HOME=/opt/templateflow", "--env", "MPLCONFIGDIR=/opt/mplconfigdir",
                  c["container"], "/data", "/out", "participant", "--participant-label", sub,
                  "--bids-filter-file", "/filters.json", "--skip-bids-validation", "--me-output-echos",
                  "--fs-license-file", "/opts/fs_license.txt", "--fs-subjects-dir", "/fs",
                  "--output-spaces", "MNI152NLin6Asym", "fsLR", "--cifti-output", "91k",
                  "--return-all-components", "--nprocs", "4", "--omp-nthreads", "2",
                  "--notrack", "--stop-on-first-crash", "-w", "/scratch"]


def prepare(c, attempt, target, event, frozen):
    sub, ses, task = target
    name = stem(*target)
    prep = attempt / "fmriprep"
    desc = prep / "dataset_description.json"
    require(any(r["Name"].lower() == "fmriprep" and r["Version"] == "25.2.5"
                for r in read(desc)["GeneratedBy"]), "Wrong fMRIPrep version")
    visit = prep / f"sub-{sub}/ses-{ses}"
    report = unique((prep / f"sub-{sub}").rglob(name + "_*desc-summary_bold.html"), "RF1 run summary")
    methods = re.findall(r"Susceptibility distortion correction:\s*([^<]+)", report.read_text(), re.I)
    require(len(methods) == 1 and re.search(r"directly measured B0 map", methods[0], re.I),
            f"WarpKit fieldmap correction unconfirmed: {methods}")
    func = visit / "func"
    bold = unique(prep.glob("sub-*/ses-*/func/*_space-MNI152NLin6Asym*_desc-preproc_bold.nii.gz"),
                  "combined RF1 MNI BOLD")
    require(bold == func / (name + "_part-mag_space-MNI152NLin6Asym_desc-preproc_bold.nii.gz"),
            "Unexpected RF1 task, visit or echo")
    mask = bold.with_name(bold.name.replace("desc-preproc_bold", "desc-brain_mask"))
    conf = func / (name + "_part-mag_desc-confounds_timeseries.tsv")
    grid(bold, c["reference"])
    grid(mask, bold)
    image_info(mask, mask=True)
    image = image_info(bold, tr=TR)
    nvol = int(image.shape[3])
    for i in range(1, 5):
        echo = nib.load(func / f"{name}_echo-{i}_part-mag_desc-preproc_bold.nii.gz")
        raw = nib.load(event.with_name(f"{name}_echo-{i}_part-mag_bold.nii.gz"))
        require(echo.shape[3:] == raw.shape[3:] == (nvol,), "RF1 echo volume count mismatch")
    values, columns = common.six_components(conf, nvol)
    evs, ignored = inputs.events(event, nvol * TR)
    excluded, policies, _ = policy(c, *target)
    sources = frozen + [stamp(Path(__file__)), stamp(attempt / "inputs.json")]
    common.save_activation(c, attempt, sub, task, name, event, sources, desc, report, methods[0].strip(),
                           bold, mask, conf, image, values, columns, evs, ignored, excluded, policies,
                           dataset="rf1", session=ses, tr=TR, method=CORRECTION, supplement=SUPPLEMENT)


def recover(c, info, target, frozen, *, parallel_root=None):
    sub, ses, task = target
    name = stem(*target)
    _, policies, prior = policy(c, *target)
    iqm = mriqc(c, *target, prior)
    sources = [*frozen, *policies, stamp(iqm)]
    unit = (parallel_root or paths(c)[0]) / name
    unit.mkdir(exist_ok=True)
    require(not unit.is_symlink(), "Unexpected RF1 run link")
    done = unit / "complete.json"
    kwargs = dict(dataset="rf1", session=ses, method=CORRECTION, supplement=SUPPLEMENT)
    if done.exists():
        record = read(done)
        attempt = unit / record["attempt"]
        require(attempt.resolve().parent == unit.resolve() and not attempt.is_symlink(), "Unexpected attempt")
        verify(record["plans"])
        return common.fits(attempt, sub, task, **kwargs)
    attempt = Path(tempfile.mkdtemp(prefix="attempt-", dir=unit))
    print(now(), name, attempt, flush=True)
    event = stage(c, attempt, target)
    argv = prep_command(c, info, attempt, sub, cache=parallel_root / "templateflow" if parallel_root else None)
    command(argv, attempt / "fmriprep.log", cwd=attempt)
    verify(sources + [info["image"]])
    spec = read(attempt / "inputs.json")
    verify(spec["raw"] + [spec["original_confounds"]])
    write_json(attempt / "preprocessing.json", dict(command=argv, container=info, completed=now(),
               target=name, correction=CORRECTION), exclusive=True)
    prepare(c, attempt, target, event, sources)
    jobs = common.fits(attempt, sub, task, execute=True, seed_workers=4 if parallel_root else 1, **kwargs)
    write_json(done, {"attempt": attempt.name, "plans": [stamp(attempt / plan / "plan.json")
               for plan in ("activation", "ppi")]}, exclusive=True)
    return jobs


def quality_row(c, job):
    sub, ses, task, _ = key(job)
    _, _, prior = policy(c, sub, ses, task)
    iqm = mriqc(c, sub, ses, task, prior)
    candidates = handoff.mriqc_index({"mriqc": {"rf1": {"files": [
        {"file": str(iqm), "version": read(iqm)["provenance"]["version"]}]}}})
    row = handoff.qc_run(job, candidates, cache_dir=paths(c)[0] / "qc-cache")
    require(row["mriqc_status"] == "available" and row["mriqc_echo"] == "2", "Missing echo-2 MRIQC")
    anatomy = read(Path(job["spatial"]).parent / "inputs.json")["anatomy"]
    return dict(row, original_components=5, combined_components_used=6, correction=CORRECTION,
                freesurfer_staging=anatomy["method"],
                reported_sdc=job["reported_sdc"], visual_qc="pending",
                original_qc_status=prior.get("qc_status", "n/a"),
                original_qc_flags=prior.get("outlier_reasons") or "n/a")


def run(c, state):
    work, _, dest = paths(c)
    if dest.exists():
        check(dest)
        return
    frozen = baseline(c)
    environment.configure(dict(c, istart_root=str(work)))
    os.environ["IMAGING_PYTHON"] = sys.executable
    info = common.container_info(c)
    cache = work / "templateflow"
    require(not cache.is_symlink(), "Unexpected RF1 TemplateFlow cache link")
    if not cache.exists():
        original = Path(c["container"]).parent / "templateflow"
        if not original.is_dir():
            original = Path(c["istart_root"]) / "work/templateflow"
        if original.is_dir():
            shutil.copytree(original, cache, ignore_dangling_symlinks=True)
        else:
            cache.mkdir()
    results = {}
    for target in TARGETS:
        name = stem(*target)
        state["runs"][name] = "running"
        write_json(work / "state.json", state)
        try:
            results[target] = recover(c, info, target, frozen)
            state["runs"][name] = "verified fits"
        except Exception as error:
            traceback.print_exc()
            state["runs"][name] = f"failed: {error}"
        write_json(work / "state.json", state)
    require(set(results) == set(TARGETS), "Incomplete recovery. No RF1 package published.")
    state["status"] = "checking package"
    write_json(work / "state.json", state)
    # Recheck receipts, policies and software for all three runs before publishing.
    for target in TARGETS:
        results[target] = recover(c, info, target, frozen)
    common.package_runs(c, results.values(), frozen, paths(c), "rf1", quality_row,
                        "RF1/SRA three-run recovery supplement", "RF1_RECOVERY_README.txt",
                        "verify_rf1_recovery.py", SUPPLEMENT, check)


def worker(c):
    work = paths(c)[0]
    with lock(work / "worker.lock"):
        state = dict(status="running", pid=os.getpid(), started=now(), runs={})
        write_json(work / "state.json", state)
        try:
            run(c, state)
            state["status"] = "verified"
        except Exception as error:
            state.update(status="incomplete", error=str(error))
            raise
        finally:
            write_json(work / "state.json", dict(state, finished=now()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("launch", "worker", "verify", "status"))
    action = parser.parse_args().action
    c = config(common.CONFIG)
    work, _, dest = paths(c)
    require(not work.is_symlink() and not dest.is_symlink(), "Unexpected RF1 link")
    if action == "verify":
        check(dest)
        print("PASS", dest)
        return
    if action == "status":
        print("Worker lock held:", common.active(work))
        if (work / "state.json").is_file():
            print((work / "state.json").read_text())
        return
    work.mkdir(parents=True, mode=0o700, exist_ok=True)
    if action == "worker":
        worker(c)
        return
    with lock(work / "launch.lock"):
        if common.active(work):
            print("RF1 recovery already running")
            return
        log = work / "controller.log"
        with log.open("a") as out:
            child = subprocess.Popen([sys.executable, "-u", str(Path(__file__).resolve()), "worker"],
                                     cwd=work, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                     start_new_session=True)
        print(f"Started RF1 recovery process {child.pid}. Log: {log}")


if __name__ == "__main__":
    main()
