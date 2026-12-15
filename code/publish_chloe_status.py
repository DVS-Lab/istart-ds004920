#!/usr/bin/env python3
"""Publish bounded RF1 audit findings and iSTART recovery progress to main."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from publish_processing_status import clean, now, publish, read_json
from verify_chloe_package import MODELS
from verify_chloe_recovery import SUPPLEMENT, TARGETS, correction

WORK = "work/chloe-recovery-v1"
MONITOR = "work/github-chloe-status"
RF1_MONITOR = "work/github-rf1-recovery-status"
INTERVAL = 300
RF1_ID = re.compile(r"sub-[0-9]{5}_ses-0[12]_task-(?:social)?doors_run-1")
HEADERS = {"six_present", "short", "unreadable", "absent", "ambiguous"}
FIELDMAPS = {"linked", "missing_WarpKit_files", "check_units_or_links",
             "unreadable_metadata", "no_magnitude_BOLD_found"}


def timestamp(path):
    return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()


def rf1_audit(work):
    """Project the local TSV onto fixed categories. Never pass through free text."""
    summary_file = work / "rf1_summary.json"
    path = work / "rf1_audit.tsv"
    if not summary_file.exists():
        return {"status": "pending"}
    if summary_file.is_symlink() or path.is_symlink():
        return {"status": "invalid"}
    summary = read_json(summary_file)
    if "error" in summary:
        return {"status": "failed", "updated_utc": timestamp(summary_file)}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream, delimiter="\t"))
    if (len(rows) != 1408 or len({r["unit"] for r in rows}) != 1408
            or sum(r["original_status"] == "ready" for r in rows) != 735):
        return {"status": "unexpected_roster"}
    findings = []
    for row in rows:
        unit, header, fmap = row["unit"], row["header"], row["warpkit_now"]
        if (not RF1_ID.fullmatch(unit) or header not in HEADERS or fmap not in FIELDMAPS
                or row["original_acompcor_gap"] not in ("True", "False")
                or row["original_status"] not in ("ready", "missing_or_invalid", "held")):
            return {"status": "invalid"}
        issues = []
        if row["original_acompcor_gap"] == "True":
            issues.append("original_acompcor_gaps")
        elif header == "short":
            issues.append("other_short_headers")
        if row["original_status"] == "ready" and header != "six_present":
            issues.append("exported_without_six_confirmed_now")
        if fmap not in ("linked", "no_magnitude_BOLD_found"):
            issues.append("fieldmaps_to_check")
        if issues:
            findings.append(dict(unit=unit, issues=issues, original_status=row["original_status"],
                                 header=header, warpkit_now=fmap,
                                 missing_originally=re.findall(r"\ba_comp_cor_0[0-5]\b", row["original_reason"])[:6]
                                 if row["original_acompcor_gap"] == "True" else [],
                                 missing_now=re.findall(r"\ba_comp_cor_0[0-5]\b", row["missing_now"])[:6]))
    headers = Counter(r["header"] for r in rows)
    fmaps = Counter(r["warpkit_now"] for r in rows)
    totals = dict(reviewed=len(rows), current_headers_checked=headers["six_present"] + headers["short"],
                  raw_magnitude_runs=len(rows) - fmaps["no_magnitude_BOLD_found"])
    groups = ("original_acompcor_gaps", "other_short_headers",
              "exported_without_six_confirmed_now", "fieldmaps_to_check")
    # Match both files even during retries, when the TSV is written first.
    for group in groups:
        units = [r["unit"] for r in findings if group in r["issues"]]
        if units != summary.get(group):
            return {"status": "summary_mismatch"}
        totals[group] = len(units)
    if any(totals[k] != summary.get(k) for k in ("reviewed", "current_headers_checked", "raw_magnitude_runs")):
        return {"status": "summary_mismatch"}
    return dict(status="complete", updated_utc=timestamp(summary_file), counts=totals,
                current_headers=headers, current_fieldmaps=fmaps, flagged_runs=findings)


def held(path):
    if not path.is_file() or path.is_symlink():
        return False
    with path.open("r") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def failure_kind(message):
    """Use fixed labels, including for errors that may embed command arguments."""
    for pattern, label in (
        ("smooth|blur|5.4–6.6", "smoothness_review"),
        ("warpkit|fieldmap", "fieldmap"),
        ("freesurfer", "freesurfer"),
        ("comp_cor|compcor|component|confound", "confounds"),
        ("syn|phasediff|gre |sdc|run summary", "distortion_correction"),
        ("fmriprep|apptainer|singularity", "preprocessing"),
        ("seed|fslmeants", "seed_series"),
        ("feat|contrast|design", "model"),
        ("mriqc", "mriqc"),
        ("disposition|exclusion", "policy"),
        ("frozen|checksum|changed|mismatch", "integrity"),
        ("no space left", "disk_space"),
        ("incomplete recovery", "incomplete_runs"),
    ):
        if re.search(pattern, message, re.I):
            return label
    return "see_local_log"


def attempt_progress(unit):
    """Report milestones without reading any logs, images or model contents."""
    if unit.is_symlink():
        return {}
    candidates = [p for p in unit.glob("attempt-*") if p.is_dir() and not p.is_symlink()]
    if not candidates:
        return {}
    attempt = max(candidates, key=lambda p: p.stat().st_mtime_ns)
    result = {"attempts": len(candidates), "stage": "fmriprep"}
    log = attempt / "fmriprep.log"
    if log.is_file() and not log.is_symlink():
        result["fmriprep_log_updated_utc"] = timestamp(log)
    for marker, stage in (("preprocessing.json", "checking_preprocessing"),
                          ("activation/plan.json", "spatial"),
                          ("spatial/receipt.json", "activation"), ("ppi/plan.json", "ppi")):
        if (attempt / marker).is_file():
            result["stage"] = stage
    fits = attempt / "fits"
    result["ppi_receipts"] = sum(
        (fits / f"{unit.name}_model-1_type-ppi_seed-{seed}.feat/harmonized_success.json").is_file()
        for model, seed in MODELS if model == "ppi")
    return result


def recovery(root, rf1=False):
    if rf1:
        import verify_rf1_recovery as spec
        work, supplement, study = root / spec.WORK, spec.SUPPLEMENT, "rf1"
        expected = spec.COUNTS
        targets = [(spec.stem(*t), spec.stem(*t), spec.CORRECTION) for t in spec.TARGETS]
    else:
        work, supplement, study = root / WORK, SUPPLEMENT, "istart"
        expected = dict(runs=8, maps=448, cope_maps=224, zstat_maps=224, mriqc_available=8)
        targets = [(f"sub-{sub}_task-{task}_run-1", f"sub-{sub} {task}", correction(sub))
                   for sub, task in TARGETS]
    statefile = work / "state.json"
    if work.is_symlink() or statefile.is_symlink():
        raise ValueError("Unexpected recovery state link")
    state = read_json(statefile, {})
    active = held(work / "worker.lock")
    status = state.get("status", "waiting")
    if status not in ("running", "checking package", "incomplete", "verified", "waiting"):
        status = "unknown"
    runs = []
    for unit, label, method in targets:
        value = state.get("runs", {}).get(label, "pending")
        row = dict(unit=unit, correction=method)
        if value.startswith("failed:"):
            row.update(status="failed", reason=failure_kind(value))
        elif value in ("verified fits", "running", "pending"):
            row.update(status=value)
        else:
            row.update(status="unknown")
        if row["status"] in ("running", "failed"):
            row.update(attempt_progress(work / unit))
        runs.append(row)
    verified = sum(r["status"] == "verified fits" for r in runs)
    report = dict(status=status, worker_lock_held=active, planned=len(runs), verified_fits_runs=verified,
                  failed_runs=sum(r["status"] == "failed" for r in runs), runs=runs,
                  package_verified=False)
    if statefile.is_file():
        report["updated_utc"] = timestamp(statefile)
    revision = work / "REVISION"
    if revision.is_file() and not revision.is_symlink():
        value = revision.read_text().strip()
        if re.fullmatch("[a-f0-9]{40}", value):
            report["recovery_revision"] = value
    if state.get("error"):
        report["error_category"] = failure_kind(state["error"])
    if status in ("running", "checking package") and not active:
        # Check again before interpreting a lock released just after a final write.
        if read_json(statefile, {}) != state:
            return recovery(root, rf1)
        report["status"] = "interrupted"
    if status == "verified":
        marker = root / "derivatives/release-candidates" / supplement / "READY.json"
        ready = read_json(marker, {}) if not marker.is_symlink() else {}
        if ready.get("package") == supplement and ready.get("counts", {}).get(study) == expected:
            report.update(package_verified=True, package_counts=expected)
            if not state.get("runs"):
                # A worker rechecking an already published package has no new fits.
                report.update(rechecked_existing_package=True)
                for row in runs:
                    row["status"] = "verified in package"
        else:
            report["status"] = "check_package"
    return report


def collect(root, rf1=False):
    if rf1:
        report = recovery(root, rf1=True)
        report.update(collected_utc=now(), interval_seconds=INTERVAL)
        return {"rf1-recovery.json": json.dumps(report, indent=2) + "\n"}
    work = root / WORK
    if work.is_symlink():
        raise ValueError("Unexpected recovery workspace link")
    try:
        audit = rf1_audit(work)
    except (ValueError, OSError, csv.Error, KeyError, TypeError, AttributeError):
        audit = {"status": "unreadable"}
    report = recovery(root)
    report.update(collected_utc=now(), rf1_audit=audit["status"], interval_seconds=INTERVAL)
    return {"rf1-audit.json": json.dumps(audit, indent=2) + "\n",
            "chloe-recovery.json": json.dumps(report, indent=2) + "\n"}


def save(folder, state):
    tmp = folder / "state.tmp"
    tmp.write_text(json.dumps(state, indent=2) + "\n")
    tmp.replace(folder / "state.json")


def watch(root, rf1=False):
    folder = root / (RF1_MONITOR if rf1 else MONITOR)
    with (folder / "watch.lock").open("a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = {"pid": os.getpid(), "started": now(), "status": "watching"}
        save(folder, state)
        failures = 0
        while True:
            try:
                payload = collect(root, rf1)
                report = json.loads(payload["rf1-recovery.json" if rf1 else "chloe-recovery.json"])
                # Only stop on the snapshot that actually reached GitHub. A run
                # finishing during a push still needs a subsequent final push.
                # Independent Git index and lock. Both publishers fetch the latest
                # main tree and retry a rejected fast-forward without forcing.
                commit = publish(folder if rf1 else root, payload)
                failures = 0
                state.update(last_commit=commit, last_published=now(), last_error=None,
                             recovery=report["status"])
                if not rf1:
                    state["rf1_audit"] = report["rf1_audit"]
                if report["status"] not in ("running", "checking package") and not report["worker_lock_held"]:
                    state.update(status="finished")
                    save(folder, state)
                    return 0
                state.update(status="watching")
            except (OSError, ValueError, RuntimeError, TypeError, KeyError) as error:
                failures += 1
                state.update(status="publish_failed" if failures >= 3 else "retrying", last_error=clean(error))
                print(f"{now()} Publish failed: {clean(error)}", flush=True)
            save(folder, state)
            if failures >= 3:
                return 1
            time.sleep(INTERVAL)


def start(root, previous=None, rf1=False):
    folder = root / (RF1_MONITOR if rf1 else MONITOR)
    if rf1:
        import verify_rf1_recovery as spec
        work = root / spec.WORK
    else:
        work = root / WORK
    if folder.is_symlink() or work.is_symlink():
        raise ValueError("Unexpected workspace link")
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (folder / "start.lock").open("a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if held(folder / "watch.lock"):
            print("Already watching", folder / "state.json")
            return 0
        # On retry, an old terminal state may still exist during worker startup.
        statefile = work / "state.json"
        for _ in range(60):
            if held(work / "worker.lock"):
                break
            if statefile.is_file():
                if previous is None or subprocess.check_output(
                        ["git", "hash-object", str(statefile)], text=True).strip() != previous:
                    break
                if not rf1 and (root / "derivatives/release-candidates" / SUPPLEMENT / "READY.json").is_file():
                    break
            if rf1 and previous is None:
                raise ValueError("Launch RF1 recovery first.")
            if not rf1 and not (work / "rf1_summary.json").is_file():
                raise ValueError("No audit or recovery yet. Start recovery first.")
            time.sleep(0.5)
        else:
            if previous is not None:
                raise ValueError("Worker did not write a fresh state. Check controller.log and attach with start.")
        log = folder / "publisher.log"
        with log.open("a") as stream:
            child = subprocess.Popen([sys.executable, "-u", str(Path(__file__).resolve()), "watch",
                                      "--root", str(root), *(["--rf1"] if rf1 else [])], start_new_session=True,
                                     stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT)
        for _ in range(100):
            if held(folder / "watch.lock") or child.poll() is not None:
                break
            time.sleep(0.1)
        if child.poll() not in (None, 0):
            raise RuntimeError(f"Publisher failed. Check {log}")
        print(f"Publisher PID {child.pid}. See {folder / 'state.json'} and {log}")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("start", "watch", "status", "preview"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--rf1", action="store_true", help="Watch the separate three-run RF1 recovery")
    parser.add_argument("--previous", help=argparse.SUPPRESS)
    args = parser.parse_args()
    root = args.root.resolve()
    folder = root / (RF1_MONITOR if args.rf1 else MONITOR)
    if args.action == "status":
        state = read_json(folder / "state.json", {})
        print(json.dumps(dict(state, active=held(folder / "watch.lock")), indent=2))
    elif args.action == "preview":
        for name, text in collect(root, args.rf1).items():
            print(name, text)
    elif args.action == "start":
        return start(root, args.previous, args.rf1)
    else:
        return watch(root, args.rf1)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError) as exc:
        sys.exit("Publisher error: " + clean(exc))
