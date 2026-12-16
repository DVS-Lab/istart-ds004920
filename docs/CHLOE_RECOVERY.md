# Linux2 recovery for Chloe and Johanna

Use this only for the eight additional iSTART task runs. Monetary is `doors` for 1240, 3186, 3210 and 3223. Social is `socialdoors` for 1300, 3186, 3218 and 3223. Keep the original 841-run folder intact. The RF1 check only reads the original RF1 release and upstream data.

## Publish progress from Linux2

If recovery is already running or has finished, paste this block into the Linux2 terminal. The default `start` action attaches a detached publisher without starting or retrying any analysis. It also works with the original `dda09dc` worker. **For a new recovery**, change the last word from `start` to `launch` to run the RF1 audit, start recovery and publish progress together.

```bash
cd /ZPOOL/data/projects/istart-ds004920 &&
git fetch origin main &&
revision=$(git rev-parse FETCH_HEAD) &&
git show "$revision:code/monitor_chloe_recovery.sh" > work/monitor_chloe_recovery.sh &&
bash work/monitor_chloe_recovery.sh "$revision" start
```

Wait for the publisher process ID before disconnecting. The first push runs immediately. Every five minutes while recovery is active, the publisher updates two files on the public main branch. It publishes a final snapshot when the worker finishes, fails or stops. A worker that already finished needs only one push.

- [rf1-audit.json](../status/linux2/rf1-audit.json) reports counts and all flagged run IDs, with the affected components and WarpKit check categories. The files appear after the first successful push.
- [chloe-recovery.json](../status/linux2/chloe-recovery.json) reports the eight task runs, the current processing stage, PPI receipt counts, failure categories, and package verification. Check `collected_utc` for freshness. An older timestamp can mean publication stopped. Only `package_verified: true` indicates a verified worker result with the expected release counts.

The two reports use the existing isolated Git publisher. They leave the original processing snapshot in place. Raw logs, command arguments, paths, participant QA values, images and the full local RF1 table stay on Linux2. Use `preview` instead of `start` to see the exact fields locally without a push.

The publisher has its own log and lock. To check it, run the following commands. The publisher stops after three consecutive failures. After resolving the problem, repeat the first block with `start`. A Git failure leaves analysis running.

```bash
cd /ZPOOL/data/projects/istart-ds004920 &&
cat work/github-chloe-status/state.json &&
tail -n 10 work/github-chloe-status/publisher.log
```

The launcher extracts code into separate directories under `work/`. The recovery worker keeps its original code revision on retries. It runs one task at a time with four processes, two OpenMP threads, no explicit memory limit and a private copy of the TemplateFlow cache. SyN may require additional templates.

## Parallel processing alongside the original workers

Use this once from Linux2 while the standard workers are running. Leave both running.
The helper takes a snapshot of up to four pending runs across both studies. It skips
anything with a run folder or a previous status. It uses the existing virtual
environment and a separate code snapshot. It does not change either worker's code,
locks, state, or study package.

```bash
cd /ZPOOL/data/projects/istart-ds004920 &&
git fetch origin main &&
revision=$(git rev-parse FETCH_HEAD) &&
git show "$revision:code/start_parallel_recovery.sh" > work/start_parallel_recovery.sh &&
bash work/start_parallel_recovery.sh "$revision" launch
```

Wait for the parallel controller PID before disconnecting. Each helper has its own
TemplateFlow cache, attempt, and scratch space. RF1 also has private FreeSurfer
files. With both original workers and four helpers, at most six fMRIPrep runs
can overlap, each with four processes and two OpenMP threads. After activation,
each helper can run four of its six single-threaded seed models at a time.
Check available memory and free space on the host when scheduling other work.

See `work/chloe-parallel/status.json` locally and `status/linux2/parallel-recovery.json`
on GitHub after its first push. The helper reports only the study, target, progress,
code revision and timestamps. Its log at `work/chloe-parallel/controller.log` lists
the private directories containing each `run.log`. Publication failures do not stop
computation.

**Ready for worker** means the helper put a fully checked run into the queue. The
original worker will recheck it in order, so the main study report may still say
pending in the meantime. **Original worker** means the helper stepped aside.
If the original worker reached the same task first, some computation can overlap.
The helper never replaces an existing directory. A failed helper leaves the
original job in charge. Keep all work directories and snapshots. The plans refer
to their original paths, including a private symbolic link to each accepted run.
Only the original workers can verify and release their respective supplements.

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
.venv/bin/python "work/chloe-recovery-code-$revision/code/recover_chloe.py" status
```

For a retry with GitHub progress, use the first block with `launch`. For just the full RF1 check, replace `status` in the last command with `audit` and run the publisher with `start` to refresh GitHub.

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
