#!/usr/bin/env python3
"""Check the RF1/SRA supplement using Python 3 and the bundled checker."""
import json
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.dont_write_bytecode = True

from verify_chloe_package import index_table, require, run_key, sha256, verify_study

TARGETS = (("10866", "02", "socialdoors"), ("11881", "01", "doors"), ("11881", "01", "socialdoors"))
SUPPLEMENT = "chloe-harmonized-l1-rf1-recovery-v1"
WORK = "work/chloe-rf1-recovery-v1"
CORRECTION = "WarpKit_B0"
COUNTS = dict(runs=3, maps=168, cope_maps=84, zstat_maps=84, mriqc_available=3)


def stem(sub, ses, task):
    return f"sub-{sub}_ses-{ses}_task-{task}_run-1"


def check(package):
    study = package / "rf1"
    ready = json.loads((package / "READY.json").read_text())
    require(ready["package"] == SUPPLEMENT and ready["counts"] == {"rf1": COUNTS},
            "Expected the RF1 three-run supplement")
    files = {"README.txt", "VERIFY_PACKAGE.py", "verify_chloe_package.py"}
    require({p.name for p in package.iterdir()} == files | {"READY.json", "rf1"},
            "Unexpected or missing supplement files")
    for name in files:
        require(sha256(package / name) == ready["files"][name], f"Changed file {name}")
    require(sha256(study / "checksums.tsv") == ready["manifest_sha256"], "Changed checksum list")
    expected = {("sub-" + sub, ses, task, 1) for sub, ses, task in TARGETS}
    for name in ("run_quality", "mriqc_metrics"):
        rows = index_table(study / (name + ".tsv"), run_key)
        require(set(rows) == expected, f"Unexpected roster in {name}")
        for key, row in rows.items():
            require(row["mriqc_echo"] == "2", f"Expected the original MRIQC echo for {key}")
            if name == "run_quality":
                require(row["correction"] == CORRECTION and row["combined_components_used"] == "6"
                        and row["original_components"] == "5" and row["exclusion_decision"] == "not_assigned",
                        f"Unexpected RF1 recovery method for {key}")
    for row in index_table(study / "maps.tsv", lambda r: r["file"]).values():
        participant, session, task, _ = run_key(row)
        prefix = f"{participant}/ses-{session}/func/{stem(participant[4:], session, task)}_space-MNI152NLin6Asym_"
        require(row["file"].startswith(prefix), "Map path does not match the RF1 visit and task")
    require(len(list(study.glob("model-*_statmap.json"))) == 56, "Missing contrast descriptions")
    verify_study(study, COUNTS, len(TARGETS))


if __name__ == "__main__":
    try:
        check(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent)
    except (ValueError, KeyError, OSError, TypeError) as error:
        sys.exit(f"FAIL: {error}")
    print("PASS: all three RF1 task runs verified. Scientific review is separate.")
