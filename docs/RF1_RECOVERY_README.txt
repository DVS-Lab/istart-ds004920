RF1/SRA supplement for Chloe and Johanna

Keep this folder beside the original release and the iSTART supplement.
Do not merge their tables. This folder contains only the three additional
RF1 task runs. The original 735 RF1 task runs stay in the first package.

Check the copy
--------------
Open a terminal inside this folder and run

    python3 VERIFY_PACKAGE.py

Wait for PASS before using the files. If the check fails, send Dave the
error message. Both Python files are needed. The check verifies the copy
and expected contents. Scientific review is still needed.

Which scans are included?
-------------------------
sub-10866   session 02   Social (socialdoors)
sub-11881   session 01   Monetary (doors)
sub-11881   session 01   Social (socialdoors)

Open rf1/maps.tsv as a tab-separated table. Match participant_id,
session, task and run. The file column gives the location under rf1/.
Choose ppi for connectivity or activation for task responses. The two
mPFC seeds are primary. The four other seeds are exploratory. Each run
has one brain mask and 56 maps for win, loss, decision and winMinusLoss.
Use cope (stat-effect) for effect estimates and zstat (stat-z) for
unthresholded statistical evidence. Keep the visits separate.

Why this is a separate supplement
---------------------------------
The original confounds tables were missing the sixth combined-mask
aCompCor component. A new fMRIPrep 25.2.5 attempt retained all available
components. Only the first six combined-mask components entered the model.
Each run uses its own new four-echo preprocessing, WarpKit fieldmap,
combined image, brain mask and confounds. The model uses the original
motion, drift and initial-volume terms and no TEDANA regressors.
The freesurfer_staging column identifies whether the attempt began with
a private copy of existing anatomy or a fresh private reconstruction.

Open rf1/run_quality.tsv for the quality checks. The mriqc_ columns
describe the original echo-2 scan and also appear in mriqc_metrics.tsv.
Count each scan once even if the first release lists its MRIQC values.
The separate fd_mean and tsnr columns describe the new preprocessing.
See run_quality.json for definitions. The original_qc_status and
original_qc_flags columns preserve earlier screening results. Review
coverage for both sub-11881 runs. A historical TEDANA flag refers to
earlier processing. Check alignment and motion before deciding which
runs to include. No new exclusion or inclusion was assigned.
