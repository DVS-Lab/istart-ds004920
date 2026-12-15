iSTART supplement for Chloe and Johanna

Keep this whole folder beside the original package. Do not merge their
contents. The tables here cover only the eight additional task runs.
The original folder still contains all the other results, including RF1.

Check the copy
--------------
Open a terminal inside this folder and run

    python3 VERIFY_PACKAGE.py

Wait for PASS. If it says FAIL, send Dave the message before using the
files. The check needs Python 3 and no additional software packages.
A pass confirms file integrity and coverage. Review image quality and
motion before deciding which runs belong in your analysis.

Which runs are here?
--------------------
Monetary (doors)       1240, 3186, 3210, 3223
Social (socialdoors)   1300, 3186, 3218, 3223

Open istart/maps.tsv as a tab-separated table. Filter by participant_id,
task and model. Choose ppi for connectivity and activation for task
responses. The file column gives the location relative to istart/.
Each run has one mask and 56 maps. There are four contrasts (win, loss,
decision, winMinusLoss) for activation and each of six PPI seeds. The
left and right mPFC seeds are primary. The others are exploratory.
Use cope (stat-effect) for effect estimates. The matching zstat (stat-z)
files show unthresholded statistical evidence.

Why these are separate
-----------------------
Six runs originally had too few saved noise components. fMRIPrep 25.2.5
was rerun saving all available components. The model still uses the
first six combined-mask aCompCor components and the same motion, drift
and initial-volume terms. The BOLD image, mask and confounds for each
run come from the same new preprocessing attempt.

Both sub-3186 runs lacked the GRE scans used for distortion correction
in the other participants. They use anatomy-based SyN correction instead.
Review alignment and consider checking whether conclusions change when
you leave out sub-3186. No new inclusion or exclusion decision was made.

Open istart/run_quality.tsv for motion, signal quality, correction method
and review status by run. Check motion carefully for these runs. The
columns beginning mriqc_ are the original MRIQC summaries from the raw
scans. The separate fd_mean and tsnr columns describe the new processing.
See run_quality.json for definitions. The MRIQC values are also listed
in mriqc_metrics.tsv. Match by participant, task and run. Count each scan
only once even if its MRIQC record also appears in the original package.
