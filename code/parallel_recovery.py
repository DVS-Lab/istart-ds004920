#!/usr/bin/env python3
"""Run unclaimed tasks alongside existing Linux2 workers. Never write their state."""
from __future__ import annotations

import argparse
import ctypes
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback

from harmonized.common import ROOT, THREADS, config, lock, now, write_json
import publish_chloe_status as monitor
import recover_chloe as chloe
import recover_rf1 as rf

FOLDER = "work/chloe-parallel"
REPORT = "parallel-recovery.json"
STUDIES = {"istart": chloe, "rf1": rf}


def rename_new(source, target):
    """Unlike ordinary rename, fail even if the worker just created an empty directory."""
    libc = ctypes.CDLL(None, use_errno=True)
    a, b = os.fsencode(source), os.fsencode(target)
    if sys.platform == "linux":
        result = libc.renameat2(-100, a, -100, b, 1)  # AT_FDCWD, RENAME_NOREPLACE
    elif sys.platform == "darwin":
        result = libc.renamex_np(a, b, 4)  # RENAME_EXCL
    else:
        raise RuntimeError("Exclusive directory rename unavailable")
    if result:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), str(target))


def offer(source, dest):
    """Expose the entire verified unit at once, including its complete.json.

    The plans pin absolute paths. Keep the original private name as an alias.
    Neither the worker's unit nor its attempt directory is a symlink.
    """
    if source.name != dest.name or source.is_symlink() or not (source / "complete.json").is_file():
        raise ValueError("Invalid parallel unit")
    staged = source.parent / "ready"
    rename_new(source, staged)
    source.symlink_to(dest, target_is_directory=True)
    try:
        rename_new(staged, dest)
    except OSError as exc:
        # Restore the local alias to our own private results on a lost race.
        alternate = source.parent / "retained"
        alternate.symlink_to(staged, target_is_directory=True)
        alternate.replace(source)
        if isinstance(exc, FileExistsError):
            return False
        raise
    return True


def eligible(c, study, unit):
    mod = STUDIES[study]
    work, _, dest = mod.paths(c)
    if work.is_symlink() or dest.exists() or dest.is_symlink() or not chloe.active(work):
        return False
    if os.path.lexists(work / unit):
        return False
    status = monitor.recovery(Path(c["istart_root"]), rf1=study == "rf1")
    return (status["status"] == "running" and status["worker_lock_held"]
            and any(r["status"] == "running" for r in status["runs"])
            and any(r["unit"] == unit and r["status"] == "pending" for r in status["runs"]))


def targets():
    for sub, task in chloe.TARGETS:
        yield "istart", f"sub-{sub}_task-{task}_run-1", (sub, task)
    for target in rf.TARGETS:
        yield "rf1", rf.stem(*target), target


def compute(c, study, unit, target, private):
    mod = STUDIES[study]
    work = mod.paths(c)[0]
    if not eligible(c, study, unit):
        return "original worker"
    frozen = mod.baseline(c)
    chloe.environment.configure(dict(c, istart_root=str(private)))
    os.environ["IMAGING_PYTHON"] = sys.executable
    info = chloe.container_info(c)
    cache = work / "templateflow"
    if cache.is_symlink() or not cache.is_dir():
        raise ValueError("Missing private TemplateFlow cache")
    shutil.copytree(cache, private / "templateflow", ignore_dangling_symlinks=True)
    if not eligible(c, study, unit):
        return "original worker"
    args = (target,) if study == "rf1" else target
    mod.recover(c, info, *args, frozen, parallel_root=private)
    # Exercise the frozen-plan reuse path before offering this directory.
    mod.recover(c, info, *args, frozen, parallel_root=private)
    if not eligible(c, study, unit) or not offer(private / unit, work / unit):
        return "original worker"
    return "ready for worker"


def publish(folder, jobs):
    rows = []
    for unit, (study, private, child) in jobs.items():
        code = child.poll()
        status = {None: "running", 0: "ready for worker", 2: "original worker"}.get(code, "failed")
        row = dict(study=study, unit=unit, status=status)
        if code is None:
            row.update(monitor.attempt_progress(private / unit))
        rows.append(row)
    revision = (ROOT / "REVISION").read_text().strip()
    if not re.fullmatch("[a-f0-9]{40}", revision):
        raise ValueError("Expected a Git revision")
    report = dict(collected_utc=now(), runs=rows, revision=revision)
    write_json(folder / "status.json", report)
    monitor.publish(folder, {REPORT: json.dumps(report, indent=2) + "\n"})


def selection(c):
    return [t for t in targets() if eligible(c, *t[:2])][:4]


def start(c, folder, todo):
    jobs = {}
    for study, unit, _ in todo:
        work = STUDIES[study].paths(c)[0]
        private = Path(tempfile.mkdtemp(prefix="parallel-", dir=work))
        with (private / "run.log").open("a") as log:
            proc = subprocess.Popen([sys.executable, "-u", __file__, "task", unit], cwd=private,
                                    stdout=log, stderr=subprocess.STDOUT, env=dict(os.environ, **THREADS),
                                    pass_fds=(int(os.environ["HARMONIZED_LOCK_FD"]),))
        print(now(), unit, private, proc.pid, flush=True)
        jobs[unit] = study, private, proc
    failures = 0
    while jobs:
        final = all(child.poll() is not None for _, _, child in jobs.values())
        try:
            publish(folder, jobs)
            failures = 0
            if final:
                return
        except Exception:
            traceback.print_exc()
            failures += 1
            if final and failures >= 3:
                return
        for _ in range(60):
            if not final and all(p.poll() is not None for _, _, p in jobs.values()):
                break
            time.sleep(5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("launch", "worker", "task", "status"))
    parser.add_argument("unit", nargs="?")
    args = parser.parse_args()
    c = config(chloe.CONFIG)
    root = Path(c["istart_root"])
    folder = root / FOLDER
    if folder.is_symlink():
        raise ValueError("Unexpected parallel workspace link")
    if args.action == "task":
        study, unit, target = next(t for t in targets() if t[1] == args.unit)
        private = Path.cwd()
        if private.parent != STUDIES[study].paths(c)[0] or not private.name.startswith("parallel-"):
            raise ValueError("Run with launch from the project root")
        status = compute(c, study, unit, target, private)
        print(now(), status)
        return 0 if status == "ready for worker" else 2
    if root != Path.cwd():
        raise ValueError("Run from the Linux2 iSTART root")
    folder.mkdir(mode=0o700, exist_ok=True)
    if args.action == "status":
        print("Parallel lock held:", chloe.active(folder))
        print((folder / "status.json").read_text() if (folder / "status.json").exists() else "No report yet")
        return
    if args.action == "worker":
        with lock(folder / "worker.lock"):
            todo = selection(c)
            if todo:
                start(c, folder, todo)
        return
    with lock(folder / "launch.lock"):
        if chloe.active(folder):
            print("Parallel recovery already active")
            return
        todo = selection(c)
        if not todo:
            print("No unclaimed runs with an active recovery controller")
            return
        print("Queued for parallel recovery:", *(t[1] for t in todo), sep="\n")
        # Test the actual filesystem before spending hours on preprocessing.
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            a, b = Path(tmp) / "a", Path(tmp) / "b"
            a.mkdir()
            b.mkdir()
            try:
                rename_new(a, b)
            except FileExistsError:
                rename_new(a, Path(tmp) / "test")
            else:
                raise RuntimeError("This filesystem cannot protect existing runs")
        with (folder / "controller.log").open("a") as log:
            child = subprocess.Popen([sys.executable, "-u", __file__, "worker"], start_new_session=True,
                                     stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        for _ in range(150):
            if chloe.active(folder):
                print("Parallel controller PID", child.pid, "Log:", folder / "controller.log")
                return
            if child.poll() is not None:
                break
            time.sleep(.1)
        raise RuntimeError(f"Check {folder / 'controller.log'} before retrying")


if __name__ == "__main__":
    sys.exit(main())
