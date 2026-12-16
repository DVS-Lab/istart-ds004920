"""The helper and the old controllers do not cooperate on locks or shared writes."""
import json
import os
from types import SimpleNamespace

import pytest

from harmonized.common import lock, write_json
import parallel_recovery as helper


@pytest.mark.parametrize("occupied", ["empty", "active", "symlink"])
def test_late_worker_claim_wins_even_with_empty_directory(tmp_path, occupied):
    dest = tmp_path / "unit"
    source = tmp_path / "private/unit"
    write_json(source / "complete.json", {"attempt": "private"})
    if occupied == "symlink":
        dest.symlink_to(tmp_path / "missing")
    else:
        dest.mkdir()
        if occupied == "active":
            (dest / "original").write_text("unchanged")
    inode = dest.lstat().st_ino
    assert not helper.offer(source, dest)
    assert inode == dest.lstat().st_ino
    assert not (dest / "complete.json").exists()
    assert json.loads((source / "complete.json").read_text()) == {"attempt": "private"}
    if occupied == "active":
        assert (dest / "original").read_text() == "unchanged"


def test_selection_requires_active_controller_pending_status_and_absent_unit(tmp_path):
    c = dict(istart_root=str(tmp_path))
    istart = helper.chloe.paths(c)[0]
    rf1 = helper.rf.paths(c)[0]
    items = list(helper.targets())
    current = {f"sub-{s} {task}": "verified fits" for s, task in list(helper.chloe.TARGETS)[:4]}
    current["sub-3223 doors"] = "running"
    write_json(istart / "state.json", dict(status="running", runs=current))
    write_json(rf1 / "state.json", dict(status="running", runs={items[8][1]: "verified fits",
                                                                items[9][1]: "running"}))
    assert not helper.selection(c)
    with lock(istart / "worker.lock"), lock(rf1 / "worker.lock"):
        assert helper.selection(c) == items[5:8] + [items[-1]]
        (istart / items[5][1]).mkdir()
        assert helper.selection(c) == items[6:8] + [items[-1]]
        (rf1 / items[-1][1]).symlink_to(tmp_path / "not-there")
        assert helper.selection(c) == items[6:8]
        write_json(istart / "state.json", dict(status="incomplete", runs=current))
        assert not helper.selection(c)


def test_publisher_and_concurrent_dispatch(tmp_path, monkeypatch):
    c = dict(istart_root=str(tmp_path))
    todo = list(helper.targets())[-4:]
    for mod in helper.STUDIES.values():
        mod.paths(c)[0].mkdir(parents=True)
    folder = tmp_path / helper.FOLDER
    folder.mkdir()
    monkeypatch.setattr(helper, "ROOT", tmp_path)
    (tmp_path / "REVISION").write_text("a" * 40)
    spawned = {}
    payloads = []
    def spawn(args, cwd, **opts):
        assert opts["pass_fds"] == (int(os.environ["HARMONIZED_LOCK_FD"]),)
        assert opts["env"]["OPENBLAS_NUM_THREADS"] == "1"
        unit = args[-1]
        spawned[unit] = cwd
        log = cwd / unit / "attempt-test/fmriprep.log"
        log.parent.mkdir(parents=True)
        log.write_text("sensitive data")
        result = [0, 2, 1, 0][len(spawned) - 1]
        return SimpleNamespace(pid=len(spawned), poll=lambda: result if payloads else None)
    def publish(root, payload):
        assert root == folder and set(payload) == {"parallel-recovery.json"}
        assert len(spawned) == len(set(spawned.values())) == 4
        assert "sensitive" not in str(payload) and str(tmp_path) not in str(payload)
        payloads.append(json.loads(payload[helper.REPORT]))
    monkeypatch.setattr(helper.subprocess, "Popen", spawn)
    monkeypatch.setattr(helper.monitor, "publish", publish)
    with lock(folder / "worker.lock"):
        helper.start(c, folder, todo)
    assert all(row["stage"] == "fmriprep" for row in payloads[0]["runs"])
    assert [r["status"] for r in payloads[1]["runs"]] == [
        "ready for worker", "original worker", "failed", "ready for worker"]
