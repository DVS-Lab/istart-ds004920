# Separate RF1/SRA recovery on Linux2

Run this in the **iSTART** project. It contains the harmonized model and the original handoff for both datasets. The [RF1 audit](../status/linux2/rf1-audit.json) identified three runs missing `a_comp_cor_05`.

| Participant | Visit | Run 1 task |
| --- | --- | --- |
| sub-10866 | 02 | Social Doors |
| sub-11881 | 01 | Doors (monetary) |
| sub-11881 | 01 | Social Doors |

## Launch the worker and GitHub publisher together

```bash
cd /ZPOOL/data/projects/istart-ds004920 &&
git fetch origin main &&
revision=$(git rev-parse FETCH_HEAD) &&
git show "$revision:code/start_rf1_recovery.sh" > work/start_rf1_recovery.sh &&
bash work/start_rf1_recovery.sh "$revision" launch
```

Wait for the RF1 recovery and publisher process IDs before disconnecting. You can leave the iSTART job running. RF1 uses the original L1 virtual environment and a separate snapshot under `work/chloe-rf1-code-<commit>`. It processes one RF1 task at a time with four processes and two OpenMP threads. The new launcher never switches the production checkout. Each retry keeps the RF1 analysis revision recorded at first launch.

While the original workers are running, the [parallel launch instructions](CHLOE_RECOVERY.md#parallel-processing-alongside-the-original-workers) cover pending tasks across both studies. Run that block only once for both studies.

## Follow progress

After the first successful push, open [rf1-recovery.json](../status/linux2/rf1-recovery.json) on main. The detached publisher pushes immediately, then every five minutes during recovery and once at the end. It uses its own Git index and updates only the RF1 recovery report. The shared main branch also receives independent updates from the iSTART publisher.

Look at `collected_utc`, `status`, `verified_fits_runs`, `failed_runs`, the current stage and `package_verified`. PPI receipt counts are progress indicators. A verified fit still requires package verification. Only the three run IDs, fixed processing categories, counts, times and revision are published. Free text, scan data, QA values, source paths and raw logs stay on Linux2.

To see both local states, run

```bash
cd /ZPOOL/data/projects/istart-ds004920 &&
bash work/start_rf1_recovery.sh "$(cat work/chloe-rf1-recovery-v1/REVISION)" status
```

The controller log is `work/chloe-rf1-recovery-v1/controller.log`. Each attempt has its own `fmriprep.log`. For Git errors check `work/github-rf1-recovery-status/publisher.log`. Three consecutive publication failures stop only the publisher. Repeat the status command with `monitor` in place of `status` to reattach it. Use `preview` to display the exact report locally.

If a run fails, inspect the logs and resolve the cause. Repeat the launch block. The worker rechecks the successful runs, preserves prior attempts and gives each incomplete run a fresh directory. A conflicting source, frozen plan, disposition or existing package is preserved for investigation. Keep the original results, source files, and prior code snapshots intact.

## Check the supplement before sharing

```bash
cd /ZPOOL/data/projects/istart-ds004920 &&
python3 derivatives/release-candidates/chloe-harmonized-l1-rf1-recovery-v1/VERIFY_PACKAGE.py
```

Expect PASS, 168 maps (84 COPE and 84 Z), three masks and three MRIQC summaries. The supplement contains three activation fits and 18 seed PPI fits represented by their four selected contrasts. Check the new alignment reports, motion and prior coverage flags before deciding on inclusion. Keep this folder separate from the original package and the iSTART supplement. Copy the whole folder over SSH and verify it on the receiving machine using the [included guide](RF1_RECOVERY_README.txt). No transfer or email happens automatically.

## Processing and checks

- The original release must identify each requested visit and task as missing just the sixth component, with no exported maps for that run. The worker rechecks live source exclusions, holds and dispositions. It preserves previous QA flags separately from those decisions.
- Each attempt stages independent, hash-checked copies of the four magnitude echoes, SBRefs, events, associated WarpKit inputs and relevant anatomical scans. Visit 02 retains baseline anatomy without bringing in baseline functional runs. A complete matching FreeSurfer subject is copied privately. A missing or incomplete match triggers a private reconstruction. Review `freesurfer_staging` in the supplement.
- The [RF1 workflow](https://github.com/DVS-Lab/rf1-sra-linux2/blob/68772383c948ef43d30e778d5b465abaf9c42267/code/fmriprep.sh) uses fMRIPrep 25.2.5 with multi-echo, FreeSurfer, MNI152NLin6Asym and fsLR outputs. The recovery adds [all-component retention](https://fmriprep.org/en/25.2.5/usage.html#options-relating-to-confounds). It requires reported direct B0 correction, four output echo series, the combined MNI scan and its matching mask, volume count, 1.615-second TR and the original reference grid. The six actual combined-mask components must be present, finite and independent. No components are imputed.
- The original smoothing checks, six seed masks and harmonized FEAT model apply. MRIQC echo 2 comes from the original run QC selection and must match the original checksum. All 21 fit receipts are rechecked before the separate export is verified and renamed into place. A partial set never publishes a completed supplement.
