#!/usr/bin/env python3
"""Verify the separate eight-run iSTART supplement with Python 3."""
import json
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.dont_write_bytecode = True

from verify_chloe_package import index_table, require, run_key, sha256, verify_study

# Number of combined-mask components exported in the original attempt.
# None means no original fMRIPrep output, not zero components.
TARGETS = {
    ("1240", "doors"): 3, ("1300", "socialdoors"): 5,
    ("3210", "doors"): 5, ("3218", "socialdoors"): 5,
    ("3223", "doors"): 4, ("3223", "socialdoors"): 4,
    ("3186", "doors"): None, ("3186", "socialdoors"): None,
}
SUPPLEMENT = "chloe-harmonized-l1-recovery-v1"


def correction(subject):
    return "fieldmapless_SyN" if subject == "3186" else "GRE_phasediff"


def check(package):
    study = package / "istart"
    ready = json.loads((package / "READY.json").read_text())
    require(ready["package"] == SUPPLEMENT and set(ready["counts"]) == {"istart"},
            "Expected the separate iSTART recovery folder")
    require({p.name for p in package.iterdir()} == {
        "README.txt", "VERIFY_PACKAGE.py", "verify_chloe_package.py", "READY.json", "istart"
    }, "Unexpected or missing files at the top of the supplement")
    for name in ("README.txt", "VERIFY_PACKAGE.py", "verify_chloe_package.py"):
        require(sha256(package / name) == ready["files"][name], f"Changed file {name}")
    require(sha256(study / "checksums.tsv") == ready["manifest_sha256"], "Changed checksum list")
    quality = index_table(study / "run_quality.tsv", run_key)
    expected = {("sub-" + sub, "n/a", task, 1) for sub, task in TARGETS}
    require(set(quality) == expected, "Wrong supplement roster")
    for key, row in quality.items():
        require(row["correction"] == correction(key[0][4:]) and row["combined_components_used"] == "6"
                and row["exclusion_decision"] == "not_assigned", f"Unexpected recovery method for {key}")
    require(len(list(study.glob("model-*_statmap.json"))) == 56, "Missing contrast descriptions")
    verify_study(study, ready["counts"]["istart"], len(TARGETS))


if __name__ == "__main__":
    try:
        check(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent)
    except (ValueError, KeyError, OSError, TypeError) as error:
        sys.exit(f"FAIL: {error}")
    print("PASS: all eight requested iSTART runs verified. Scientific review is separate.")
