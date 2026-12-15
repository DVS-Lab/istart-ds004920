# Linux2 recovery for Chloe and Johanna

Use this only for the eight additional iSTART task runs. Monetary is `doors` for 1240, 3186, 3210 and 3223. Social is `socialdoors` for 1300, 3186, 3218 and 3223. Keep the original 841-run folder intact. The RF1 check only reads the original RF1 release and upstream data.

## Start on Linux2

Paste this block into a terminal. It downloads the code to Git and extracts a separate copy under `work/`. The existing checkout, processing plans and derivatives stay in place. The launcher records the selected commit so a later retry can use the same code.

```bash
cd /ZPOOL/data/projects/istart-ds004920 &&
git fetch origin main &&
revision=$(git rev-parse FETCH_HEAD) &&
git show "$revision:code/start_chloe_recovery.sh" > work/start_chloe_recovery.sh &&
bash work/start_chloe_recovery.sh "$revision"
```

The RF1 audit prints first. Wait for the recovery process ID before disconnecting. The worker runs one task at a time, each with four processes, two OpenMP threads and no explicit memory limit. Use the original L1 virtual environment. The worker uses a private copy of the TemplateFlow cache. SyN may require additional templates.

## Check progress

```bash
cd /ZPOOL/data/projects/istart-ds004920 &&
cat work/chloe-recovery-v1/rf1_summary.json work/chloe-recovery-v1/state.json &&
tail -n 20 work/chloe-recovery-v1/controller.log
```

For the full RF1 audit, open `work/chloe-recovery-v1/rf1_audit.tsv`. Each of the 1,408 planned subject, session and task combinations has a row. The `original_acompcor_gaps` list identifies omissions attributed to missing components in the original handoff. The other lists describe current files. Missing confounds, an ambiguous file match, and a header with fewer than six columns are distinct. For raw magnitude runs the audit also checks the RF1 WarpKit files, units and IntendedFor links. A flag for a current file does not establish why an earlier job was omitted or whether correction was applied. RF1 processing and dispositions stay unchanged.

## If a run fails

Look for `incomplete` and the failed run in the status. Inspect the controller log and the matching `work/chloe-recovery-v1/sub-*/attempt-*/fmriprep.log`. Completed fits have receipts. A retry rechecks those fits and starts a new attempt for each incomplete run, preserving earlier attempts. Resolve the cause first. Keep the source snapshot, QC inputs, model and software fixed. Never delete a lock. If the process stopped unexpectedly, the status command below also reports whether a worker holds the lock.

```bash
cd /ZPOOL/data/projects/istart-ds004920 &&
revision=$(cat work/chloe-recovery-v1/REVISION) &&
bash work/start_chloe_recovery.sh "$revision" status
```

For a retry replace `status` with `launch`. For just the full RF1 check use `audit`.

## Verify before sharing

Wait for `verified` and run the following check. A partial run never publishes the supplement. If the destination already exists the program checks it without replacing it.

```bash
cd /ZPOOL/data/projects/istart-ds004920 &&
python3 derivatives/release-candidates/chloe-harmonized-l1-recovery-v1/VERIFY_PACKAGE.py
```

Expect 448 maps (224 COPEs, 224 Z maps), eight masks, eight MRIQC summaries and PASS. Check alignment in the new fMRIPrep reports and motion in `istart/run_quality.tsv`, especially for sub-3186. Scientific inclusion remains unassigned. Copy only the complete `chloe-harmonized-l1-recovery-v1` folder as a sibling of the old folder via rsync or scp. Keep both verifier files together and run `python3 VERIFY_PACKAGE.py` in the new folder after copying. The code sends no emails and transfers no results.

## Processing differences

- The original [availability record](../status/linux2/status.json) and [L1 notes](L1_NEXT.txt) describe six runs with missing aCompCor columns and two without GRE fieldmaps. Sub-1240 lacks a social BOLD acquisition. That task is outside this supplement.
- Each target gets an independent fMRIPrep 25.2.5 attempt using the pinned BIDS stage, mounted read-only. The [all-components option](https://fmriprep.org/en/25.2.5/usage.html#options-relating-to-confounds) retains extra components. Only the first six genuine combined-mask components enter the model. The [component metadata](https://fmriprep.org/en/25.2.5/outputs.html) and finite, independent time series must agree. Each attempt supplies its own BOLD image, mask and confounds.
- Sub-3186 alone uses [fieldmap-less SyN correction](https://fmriprep.org/en/25.2.5/usage.html#specific-options-for-syn-distortion-correction). The functional summary must confirm the expected correction. There is no uncorrected fallback. Inspect both tasks separately and consider a sensitivity analysis without this participant.
- The production resampling, smoothing limits, activation model, six seed PPI models, contrast checks and release QC calculations apply. The new package reuses the original contrast descriptions, verified seeds and raw MRIQC values. The [recipient guide](CHLOE_RECOVERY_README.txt) is included in the supplement. Only the recovery workspace and the new release are written on Linux2, apart from the code snapshot and Git fetch.
