#!/usr/bin/env python3
"""Isolated iSTART recovery. No changes to production plans, images or policy."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import fcntl
import json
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
import pandas as pd

from harmonized import environment, inputs, ppi, workflow
from harmonized.common import (BASE, ROOT, VARIANT, code_stamps, command, config, grid, image_info,
                               key, lock, now, read_table, sha, stamp, table, unique, verify, write_json)
from harmonized.preprocess import SNAPSHOT
from verify_chloe_package import QC_FIELDS, index_table, require, run_key
from verify_chloe_recovery import SUPPLEMENT, TARGETS, check, correction
import prepare_chloe_handoff as handoff

CONFIG = ROOT / "config/linux2.json"
PRIMARY = "chloe-harmonized-l1-v1"
COMPONENTS = BASE[:6]
TOOLS = [*environment.AFNI, "feat", "feat_model"]


def read(path):
    return json.loads(path.read_text())


def paths(c):
    root = Path(c["istart_root"])
    releases = root / "derivatives/release-candidates"
    return root / "work/chloe-recovery-v1", releases / PRIMARY, releases / SUPPLEMENT


def original_table(study, name):
    record = index_table(study / "checksums.tsv", lambda r: r["file"])[name]
    path = study / name
    require(sha(path) == record["sha256"], f"Original table changed: {name}")
    return path


def rf1_fieldmap(root, sub, ses, task, run):
    """Check current RF1 WarpKit inputs without diagnosing past failure causes."""
    folder = root / f"bids/sub-{sub}/ses-{ses}"
    prefix = f"sub-{sub}_ses-{ses}"
    stem = f"{prefix}_task-{task}_run-{run}"
    echoes = {f"ses-{ses}/func/{p.name}" for p in (folder / "func").glob(stem + "_echo-*_part-mag_bold.nii.gz")
              if p.is_file()}
    if not echoes:
        return "no_magnitude_BOLD_found"
    base = f"{prefix}_acq-{task}_run-{run}"
    files = [folder / "fmap" / (base + suffix) for suffix in
             ("_fieldmap.json", "_fieldmap.nii.gz", "_magnitude.nii.gz", "_magnitude.json")]
    if not all(p.is_file() for p in files):
        return "missing_WarpKit_files"
    try:
        meta = read(files[0])
        intended = meta.get("IntendedFor", [])
        if isinstance(intended, str):
            intended = [intended]
        linked = {s.removeprefix(f"bids::sub-{sub}/") for s in intended}
        if meta.get("Units") != "Hz" or not echoes <= linked:
            return "check_units_or_links"
    except (OSError, TypeError, AttributeError, ValueError):
        return "unreadable_metadata"
    return "linked"


def audit_rf1(c):
    """Separate the recorded reason for omission from today's header coverage."""
    work, primary, _ = paths(c)
    source = original_table(primary / "rf1", "run_availability.tsv")
    rows = index_table(source, key)
    require(len(rows) == 1408 and sum(r["status"] == "ready" for r in rows.values()) == 735,
            "Unexpected RF1 baseline. Expected the complete 1,408-row availability table.")
    root = Path(c["rf1_root"])
    require((root / "bids").is_dir() and (root / "derivatives/fmriprep").is_dir(), "RF1 data unavailable")
    out = []
    for (sub, ses, task, run), row in sorted(rows.items()):
        require(task in ("doors", "socialdoors") and ses in c["rf1_sessions"] and run == "1"
                and sub.isdigit(), "Unexpected RF1 run key")
        stem = f"sub-{sub}_ses-{ses}_task-{task}_run-{run}"
        directory = root / f"derivatives/fmriprep/sub-{sub}/ses-{ses}/func"
        files = list(directory.glob(stem + "_*desc-confounds_timeseries.tsv"))
        recorded = (row["status"] == "missing_or_invalid"
                    and row["reason"].startswith("Missing required base confounds:")
                    and "a_comp_cor_" in row["reason"])
        missing = []
        state = "absent" if not files else "ambiguous"
        if len(files) == 1:
            try:
                with files[0].open(encoding="utf-8-sig", newline="") as stream:
                    header = next(csv.reader(stream, delimiter="\t"))
                require(bool(header) and len(header) == len(set(header)), "Invalid header")
                missing = [col for col in COMPONENTS if col not in header]
                state = "short" if missing else "six_present"
            except (StopIteration, OSError, csv.Error, ValueError):
                state = "unreadable"
        out.append(dict(unit=stem, original_status=row["status"], original_reason=row["reason"],
                        warpkit_now=rf1_fieldmap(root, sub, ses, task, run),
                        original_acompcor_gap=recorded, header=state, missing_now=",".join(missing)))
    table(work / "rf1_audit.tsv", out)
    summary = {"reviewed": len(out),
               "original_acompcor_gaps": [r["unit"] for r in out if r["original_acompcor_gap"]],
               "other_short_headers": [r["unit"] for r in out if r["header"] == "short"
                                       and not r["original_acompcor_gap"]],
               "current_headers_checked": sum(r["header"] in ("six_present", "short") for r in out),
               "raw_magnitude_runs": sum(r["warpkit_now"] != "no_magnitude_BOLD_found" for r in out),
               "fieldmaps_to_check": [r["unit"] for r in out
                                      if r["warpkit_now"] not in ("no_magnitude_BOLD_found", "linked")],
               "exported_without_six_confirmed_now": [r["unit"] for r in out
                    if r["original_status"] == "ready" and r["header"] != "six_present"]}
    write_json(work / "rf1_summary.json", summary)
    print("RF1 audit", json.dumps(summary, indent=2), flush=True)
    return summary


def baseline(c):
    _, primary, dest = paths(c)
    require(not dest.is_symlink() and not dest.exists(), "Supplement destination already exists")
    ready = read(primary / "READY.json")
    require(ready["export_profile"] == handoff.EXPORT_PROFILE and ready["counts"]["istart"]["runs"] == 106,
            "Expected the verified original COPE and Z package")
    study = primary / "istart"
    availability = index_table(original_table(study, "run_availability.tsv"), key)
    quality = index_table(original_table(study, "run_quality.tsv"), run_key)
    maps = {run_key(r) for r in read_table(original_table(study, "maps.tsv"))[1]}
    require(len(quality) == 106 and set(quality) == maps, "Original iSTART roster mismatch")
    for (sub, task), n in TARGETS.items():
        row = availability[(sub, "", task, "1")]
        reason = ("Missing required base confounds: " + ",".join(COMPONENTS[n:]) if n is not None
                  else "Expected one unsmoothed non-echo fMRIPrep MNI BOLD, found 0: []")
        require(("sub-" + sub, "n/a", task, 1) not in maps and row["status"] == "missing_or_invalid"
                and row["reason"] == reason, f"Baseline differs for {sub} {task}")
    return [stamp(primary / "READY.json"), stamp(study / "checksums.tsv")]


def raw_inputs(c, sub, task):
    root = Path(c["istart_root"])
    folder = root / "bids" / ("sub-" + sub)
    stem = f"sub-{sub}_task-{task}_run-1"
    receipt = root / "work/bids-stage.json"
    doc = read(receipt)
    require(doc["snapshot"] == SNAPSHOT, "Unexpected OpenNeuro source")
    frozen = {Path(s["path"]): s for s in doc["files"]}
    files = [p for p in folder.rglob("*") if p.is_file()]
    files += [p for p in folder.parent.iterdir() if p.suffix in (".json", ".tsv") and p.is_file()]
    require(all(p in frozen and frozen[p].get("sha256") for p in files), "Unrecorded raw inputs")
    verify([frozen[p] for p in files])
    unique((folder / "anat").glob("*_T1w.nii.gz"), "T1w")
    bold = unique((folder / "func").glob(f"*_task-{task}_*bold.nii.gz"), "raw BOLD")
    require(bold.name == stem + "_bold.nii.gz", "Unexpected run")
    meta = read(folder / "func" / (stem + "_bold.json"))
    require(np.isclose(meta["RepetitionTime"], 1.75), "Unexpected TR")
    event = folder / "func" / (stem + "_events.tsv")
    inputs.events(event, nib.load(bold).shape[3] * 1.75)
    fmaps = list((folder / "fmap").glob("*_phasediff.json"))
    if sub == "3186":
        require(not fmaps and not list((folder / "fmap").glob("*.nii.gz"))
                and meta.get("PhaseEncodingDirection") in ("i", "i-", "j", "j-", "k", "k-")
                and float(meta.get("TotalReadoutTime", 0)) > 0, "Check SyN inputs for 3186")
    else:
        associated = []
        for path in fmaps:
            info = read(path)
            intended = info.get("IntendedFor", [])
            if isinstance(intended, str):
                intended = [intended]
            if any(Path(v).name == bold.name for v in intended):
                require(0 < info["EchoTime1"] < info["EchoTime2"], "Invalid GRE echo times")
                for suffix in ("phasediff", "magnitude1", "magnitude2"):
                    require(path.with_name(path.name.replace("phasediff.json", suffix + ".nii.gz")).is_file(),
                            f"Missing GRE {suffix}")
                associated.append(path)
        unique(associated, "GRE association")
    return stem, event, [stamp(receipt)] + [stamp(p, full=False) for p in sorted(files)]


def container_info(c):
    image = Path(c["container"])
    runtime = shutil.which("apptainer") or shutil.which("singularity")
    license_dir = Path(c.get("licenses_dir", "/ZPOOL/data/tools/licenses"))
    license_file = license_dir / "fs_license.txt"
    require(runtime and image.is_file() and license_file.stat().st_size > 0, "Check container and license")
    version = command([runtime, "run", "--cleanenv", image, "--version"])
    require(re.search(r"fMRIPrep\s+v?25\.2\.5(?![\w.+-])", version, re.I), "Expected fMRIPrep 25.2.5")
    return dict(runtime=runtime, image=stamp(image, full=True), licenses=str(license_dir), version=version)


def prep_command(c, info, attempt, sub, task, *, cache=None):
    work = paths(c)[0]
    cache = cache or work / "templateflow"
    bids = Path(c["istart_root"]) / "bids"
    filters = attempt / "filters.json"
    write_json(filters, {"bold": {"task": [task]}}, exclusive=True)
    argv = [info["runtime"], "run", "--cleanenv", "--bind", f"{bids}:{bids}:ro",
            "--bind", f"{work}:{work}", "--bind", f"{info['licenses']}:/opts:ro",
            "--env", f"TEMPLATEFLOW_HOME={cache}", c["container"], bids,
            attempt / "fmriprep", "participant", "--participant-label", sub, "--bids-filter-file", filters,
            "--fs-no-reconall", "--fs-license-file", "/opts/fs_license.txt",
            "--output-spaces", "MNI152NLin6Asym", "--nprocs", "4", "--omp-nthreads", "2",
            "--return-all-components", "--notrack", "--stop-on-first-crash", "-w", attempt / "scratch"]
    if sub == "3186":
        argv += ["--use-syn-sdc", "error"]
    return list(map(str, argv))


def check_sdc(report, sub):
    methods = re.findall(r"Susceptibility distortion correction:\s*([^<]+)", report.read_text(), re.I)
    pattern = r"\bSyN\b|fieldmap-less" if sub == "3186" else r"phase[- ]?diff"
    require(len(methods) == 1 and re.search(pattern, methods[0], re.I),
            f"Expected {correction(sub)} in {report}, found {methods}")
    return methods[0].strip()


def six_components(conf, nvol):
    # The production reader fills NaNs, e.g. first-frame FD. Reject missing
    # component values BEFORE calling it, including those in retained columns.
    meta = read(conf.with_suffix(".json"))
    for col in COMPONENTS:
        entry = meta.get(col, {})
        require(entry.get("Mask") == "combined" and entry.get("Method") == "aCompCor"
                and entry.get("Retained") is True, f"Unverified combined component {col}")
    x = pd.read_csv(conf, sep="\t", usecols=COMPONENTS)[COMPONENTS].to_numpy(dtype=float)
    require(x.shape == (nvol, 6) and np.isfinite(x).all()
            and np.linalg.matrix_rank(x - x.mean(axis=0)) == 6, "Invalid six-component matrix")
    return inputs.base_confounds(conf, nvol)


def policy(c, sub, task):
    maps, excluded, policies = inputs.policy(c)
    decision = maps["istart_dispositions"].get((sub, "", task, "1"), {})
    require(decision.get("decision") in (None, "include"), f"iSTART disposition prevents recovery: {decision}")
    return excluded, policies


def prepare_run(c, attempt, sub, task, stem, event, sources):
    """Build one isolated plan in the format used by the original FEAT runner."""
    prep = attempt / "fmriprep"
    desc = prep / "dataset_description.json"
    require(any(r["Name"].lower() == "fmriprep" and r["Version"] == "25.2.5"
                for r in read(desc)["GeneratedBy"]), "Wrong fMRIPrep derivative version")
    folder = prep / ("sub-" + sub)
    func = folder / "func"
    report = unique((folder / "figures").glob(stem + "_*desc-summary_bold.html"), "run summary")
    applied = check_sdc(report, sub)
    bold = unique(func.glob(stem + "_space-MNI152NLin6Asym*_desc-preproc_bold.nii.gz"), "MNI BOLD")
    mask = bold.with_name(bold.name.replace("desc-preproc_bold", "desc-brain_mask"))
    conf = unique(func.glob(stem + "_*desc-confounds_timeseries.tsv"), "confounds")
    image = image_info(bold, tr=1.75)
    nvol = int(image.shape[3])
    require(nvol == nib.load(event.with_name(stem + "_bold.nii.gz")).shape[3], "Volume count changed")
    image_info(mask, mask=True)
    grid(mask, bold)
    values, columns = six_components(conf, nvol)
    evs, ignored = inputs.events(event, nvol * 1.75)
    excluded, policies = policy(c, sub, task)
    save_activation(c, attempt, sub, task, stem, event, sources, desc, report, applied, bold, mask,
                    conf, image, values, columns, evs, ignored, excluded, policies)


def save_activation(c, attempt, sub, task, stem, event, sources, desc, report, applied, bold, mask,
                    conf, image, values, columns, evs, ignored, excluded, policies, *,
                    dataset="istart", session="", tr=1.75, method=None, supplement=SUPPLEMENT):
    nvol = int(image.shape[3])
    private = attempt / "activation"
    folder = private / "inputs"
    folder.mkdir(parents=True)
    nuisance = folder / "baseonly.tsv"
    np.savetxt(nuisance, values, delimiter="\t", fmt="%.17g")
    ev_paths = {}
    for kind, data in evs.items():
        ev_paths[kind] = str(folder / (kind + ".txt"))
        np.savetxt(ev_paths[kind], np.array(data).reshape(-1, 3), delimiter="\t", fmt="%.17g")
    job = dict(dataset=dataset, subject=sub, session=session, task=task, run="1", stem=stem, unit=dataset + "_" + stem,
               tr=tr, nvol=nvol, spatial_voxels=int(np.prod(image.shape[:3])),
               correction=method or correction(sub), reported_sdc=applied, events_source="published_BIDS",
               bold=str(bold), mask=str(mask), source_confounds=str(conf), events=str(event),
               spatial=str(attempt / "spatial"), output=str(attempt / "fits" / (stem + "_model-1_type-act.feat")),
               confounds=str(nuisance), evs=ev_paths, missed=bool(evs["decision-missed"]),
               ignored_trial_types=ignored, columns=columns,
               inputs=[stamp(p) for p in (bold, mask, conf, event)],
               prepared=[stamp(p) for p in (nuisance, *ev_paths.values())])
    sources = sources + policies + code_stamps() + [stamp(p) for p in (
        CONFIG, Path(__file__), attempt / "preprocessing.json", attempt / "filters.json",
        conf.with_suffix(".json"), desc, report)] + [stamp(c["reference"], full=True)]
    plan = dict(schema=1, created=now(), variant=VARIANT, config=c, sources=sources,
                source_exclusions=excluded, tools=inputs.tools_snapshot(TOOLS), pilot=[], jobs=[job],
                recovery=supplement, qc_used_for_selection=False, scientific_inclusion_assigned=False)
    write_json(private / "plan.json", plan, exclusive=True)
    (private / "plan.sha256").write_text(sha(private / "plan.json") + "\n")


def fits(attempt, sub, task, execute=False, *, dataset="istart", session="", method=None, supplement=SUPPLEMENT,
         seed_workers=1):
    """Only newly built plans can start jobs. Reuse requires full receipt checks."""
    jobs = []
    for name in ("activation", "ppi"):
        private = attempt / name
        if execute and name == "ppi":
            ppi.prepare(attempt / "activation", private, seeds=list(handoff.SEEDS))
        plan = inputs.load_plan(private)
        digest = sha(private / "plan.json")
        require(plan.get("recovery") == supplement, "Expected a recovery plan")
        expected = list(handoff.SEEDS) if name == "ppi" else [None]
        require([j.get("seed") for j in plan["jobs"]] == expected, "Model set mismatch")
        for job in plan["jobs"]:
            require(job["dataset"] == dataset and key(job) == (sub, session, task, "1")
                    and job["correction"] == (method or correction(sub)), "Recovery run mismatch")
            for field in ("spatial", "output", "bold", "source_confounds", "mask", "confounds", "phys"):
                if field in job:
                    require(Path(job[field]).resolve().is_relative_to(attempt.resolve()), "Unsafe recovery path")
        def fit(job):
            if execute:
                workflow.spatial(job, plan)
                workflow.run_l1(job, plan, private, digest)
            else:
                workflow.complete(job, plan, digest)
            return job, digest

        if execute and name == "ppi" and seed_workers > 1:
            with ThreadPoolExecutor(max_workers=seed_workers) as pool:
                jobs.extend(pool.map(fit, plan["jobs"]))
        else:
            jobs.extend(map(fit, plan["jobs"]))
    return jobs


def recover(c, info, sub, task, baseline_stamps, *, parallel_root=None):
    work = paths(c)[0]
    policy(c, sub, task)
    stem, event, raw = raw_inputs(c, sub, task)
    unit = (parallel_root or work) / stem
    unit.mkdir(exist_ok=True)
    require(not unit.is_symlink(), "Unexpected run folder link")
    done = unit / "complete.json"
    if done.exists():
        record = read(done)
        attempt = unit / record["attempt"]
        require(attempt.resolve().parent == unit.resolve() and not attempt.is_symlink(), "Unexpected attempt")
        verify(record["plans"])
        return fits(attempt, sub, task)
    attempt = Path(tempfile.mkdtemp(prefix="attempt-", dir=unit))
    argv = prep_command(c, info, attempt, sub, task, cache=parallel_root / "templateflow" if parallel_root else None)
    print(f"{now()} {stem}  {attempt}", flush=True)
    command(argv, attempt / "fmriprep.log", cwd=attempt)
    verify(raw + baseline_stamps + [info["image"]])
    write_json(attempt / "preprocessing.json", dict(command=argv, container=info, completed=now(),
               snapshot=SNAPSHOT, raw=raw, correction=correction(sub)), exclusive=True)
    prepare_run(c, attempt, sub, task, stem, event, raw + baseline_stamps)
    jobs = fits(attempt, sub, task, execute=True, seed_workers=4 if parallel_root else 1)
    write_json(done, {"attempt": attempt.name, "plans": [stamp(attempt / plan / "plan.json")
               for plan in ("activation", "ppi")]}, exclusive=True)
    return jobs


def quality_row(c, job):
    work, primary, _ = paths(c)
    iqm = Path(c["istart_root"]) / "derivatives/mriqc" / ("sub-" + job["subject"]) / "func" / (job["stem"] + "_bold.json")
    version = read(iqm)["provenance"]["version"]
    candidates = handoff.mriqc_index({"mriqc": {"istart": {"files": [{"file": str(iqm), "version": version}]}}})
    row = handoff.qc_run(job, candidates, cache_dir=work / "qc-cache")
    require(row["mriqc_status"] == "available", "Invalid MRIQC summary")
    original = index_table(original_table(primary / "istart", "mriqc_metrics.tsv"), run_key)
    previous = original.get(run_key(row))
    if previous:
        require(previous["mriqc_source_sha256"] == row["mriqc_source_sha256"], "MRIQC source changed")
    n = TARGETS[job["subject"], job["task"]]
    return dict(row, correction=job["correction"], reported_sdc=job["reported_sdc"],
                original_components=n if n is not None else "n/a", combined_components_used=6,
                visual_qc="pending", review_note="Check motion and alignment before inclusion")


def assemble(c, results, baseline_stamps):
    require(results.keys() == TARGETS.keys(), "Incomplete recovery. No package published.")
    package_runs(c, results.values(), baseline_stamps, paths(c), "istart", quality_row,
                 "iSTART eight-run recovery supplement", "CHLOE_RECOVERY_README.txt",
                 "verify_chloe_recovery.py", SUPPLEMENT, check)


def package_runs(c, groups, baseline_stamps, locations, dataset, qc, title, guide, verifier, supplement, validate):
    _, primary, dest = locations
    verify(baseline_stamps)
    staging = Path(tempfile.mkdtemp(prefix="." + supplement + "-", dir=dest.parent))
    study = staging / dataset
    source = primary / dataset
    quality, maps, availability = [], [], []
    for jobs in groups:
        activation = jobs[0][0]
        sub, session, task, run = key(activation)
        require(activation["dataset"] == dataset, "Mixed study export")
        quality.append(qc(c, activation))
        for job, plan_hash in jobs:
            require(job["dataset"] == dataset and key(job) == key(activation), "Mixed run export")
            _, records = handoff.copy_fit(job, plan_hash, export_root=staging)
            maps.extend(records)
        rel = handoff.relative(activation, 1)
        mask = Path(activation["spatial"]) / "mask.nii.gz"
        rec = read(mask.parent / "receipt.json")
        frozen = next(r for r in rec["products"] if r["path"] == str(mask))
        name = activation["stem"] + "_space-MNI152NLin6Asym_desc-brain_mask.nii.gz"
        handoff.copy_checked(mask, study / rel.parent / name, frozen["sha256"])
        availability.append(dict(subject=sub, session=session, task=task, run=run, status="recovered",
                                 reason="originally_missing_GRE" if sub == "3186" else "originally_fewer_than_six_components",
                                 correction=activation["correction"]))
    table(study / "maps.tsv", sorted(maps, key=lambda r: r["file"]))
    table(study / "run_quality.tsv", quality)
    table(study / "mriqc_metrics.tsv", quality, fields=["participant_id", "session", "task", "run",
                                                       "mriqc_status", *QC_FIELDS])
    table(study / "participants.tsv", [{"participant_id": p} for p in sorted({r["participant_id"] for r in quality})])
    table(study / "run_availability.tsv", availability)
    checks = index_table(source / "checksums.tsv", lambda r: r["file"])
    seeds = {r["seed"]: r["sha256"] for r in read(Path(c["istart_root"]) / "masks/seed_manifest.json")["seeds"]}
    for name in sorted({r["file"].split("_space-MNI152NLin6Asym_")[1].replace(".nii.gz", ".json") for r in maps}):
        handoff.copy_checked(source / name, study / name, checks[name]["sha256"])
        meta = read(study / name)
        if meta.get("Seed"):
            require(meta["SeedMaskSHA256"] == seeds[meta["Seed"]], "Seed differs from original release")
    handoff.copy_checked(source / "run_quality.json", study / "run_quality.json", checks["run_quality.json"]["sha256"])
    description = read(original_table(source, "dataset_description.json"))
    description.update(Name=title, RecoveryMethods="See run_quality.tsv and README")
    write_json(study / "dataset_description.json", description)
    shutil.copyfile(ROOT / "docs" / guide, staging / "README.txt")
    shutil.copyfile(staging / "README.txt", study / "README")
    shutil.copyfile(ROOT / "code" / verifier, staging / "VERIFY_PACKAGE.py")
    shutil.copyfile(ROOT / "code/verify_chloe_package.py", staging / "verify_chloe_package.py")
    table(study / "checksums.tsv", [dict(file=str(p.relative_to(study)), sha256=sha(p), bytes=p.stat().st_size)
                                   for p in sorted(study.rglob("*")) if p.is_file()])
    counts = dict(runs=len(quality), maps=len(maps), mriqc_available=len(quality),
                  cope_maps=sum(r["statistic"] == "cope" for r in maps),
                  zstat_maps=sum(r["statistic"] == "zstat" for r in maps))
    write_json(staging / "READY.json", dict(created=now(), package=supplement, counts={dataset: counts},
               files={p.name: sha(p) for p in staging.iterdir() if p.is_file()},
               manifest_sha256=sha(study / "checksums.tsv"), parent_ready_sha256=baseline_stamps[0]["sha256"],
               scientific_inclusion_assigned=False, visual_qc="pending"), exclusive=True)
    validate(staging)
    verify(baseline_stamps)
    require(not dest.exists() and not dest.is_symlink(), "Existing supplement preserved")
    staging.rename(dest)
    print("Verified supplement", dest, flush=True)


def run(c, state):
    work, _, dest = paths(c)
    if dest.exists():
        check(dest)
        return
    frozen = baseline(c)
    environment.configure(dict(c, istart_root=str(work)))
    os.environ["IMAGING_PYTHON"] = sys.executable
    info = container_info(c)
    cache = work / "templateflow"
    require(not cache.is_symlink(), "Unexpected recovery cache link")
    if not cache.exists():
        original = Path(c["istart_root"]) / "work/templateflow"
        if original.is_dir():
            shutil.copytree(original, cache, ignore_dangling_symlinks=True)
        else:
            cache.mkdir()
    results = {}
    for sub, task in TARGETS:
        name = f"sub-{sub} {task}"
        state["runs"][name] = "running"
        write_json(work / "state.json", state)
        try:
            results[sub, task] = recover(c, info, sub, task, frozen)
            state["runs"][name] = "verified fits"
        except Exception as error:
            traceback.print_exc()
            state["runs"][name] = f"failed: {error}"
        write_json(work / "state.json", state)
    state["status"] = "checking package"
    write_json(work / "state.json", state)
    assemble(c, results, frozen)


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


def active(work):
    path = work / "worker.lock"
    if not path.exists():
        return False
    with path.open("r") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("launch", "worker", "audit", "status", "verify"))
    op = parser.parse_args().operation
    c = config(CONFIG)
    work, _, dest = paths(c)
    require(not work.is_symlink(), "Unexpected link at recovery root")
    if op == "verify":
        check(dest)
        print("PASS", dest)
        return
    if op == "status":
        print("Recovery worker lock held:", active(work))
        for path in (work / "rf1_summary.json", work / "state.json"):
            if path.is_file():
                print(path.read_text())
        if not (work / "state.json").exists():
            print("No recovery state yet. See", work / "controller.log")
        return
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    if op == "worker":
        worker(c)
        return
    with lock(work / "launch.lock"):
        if op == "audit":
            audit_rf1(c)
            return
        if active(work):
            print("Recovery already running. Use status to check progress.")
            return
        if dest.exists():
            check(dest)
            print("Already verified", dest)
            return
        baseline(c)
        try:
            audit_rf1(c)
        except Exception as error:
            print("RF1 audit incomplete; see error below. iSTART recovery is independent.", flush=True)
            write_json(work / "rf1_summary.json", {"error": str(error)})
            traceback.print_exc()
        log = work / "controller.log"
        with log.open("a") as stream:
            process = subprocess.Popen([sys.executable, "-u", str(Path(__file__).resolve()), "worker"],
                                       cwd=work, stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT,
                                       start_new_session=True)
        print(f"Started recovery process {process.pid}. Log: {log}")


if __name__ == "__main__":
    main()
