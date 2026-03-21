from __future__ import annotations

import os
import time
from pathlib import Path

from gym_bot.artifacts import ArtifactWriter


class DummyPage:
    def screenshot(self, path: str, full_page: bool = True) -> None:
        Path(path).write_bytes(b"png")

    def content(self) -> str:
        return "<html>ok</html>"


def test_artifact_writer_outputs_files(tmp_path: Path) -> None:
    writer = ArtifactWriter(base_dir=str(tmp_path), run_id="run_1", cleanup_enabled=False)
    page = DummyPage()
    png = writer.screenshot(page, "snap")
    html = writer.html(page, "dom")
    js = writer.write_json("meta", {"a": 1})
    assert png.exists()
    assert html.exists()
    assert js.exists()


def test_artifact_cleanup_removes_old_runs(tmp_path: Path) -> None:
    old_run = tmp_path / "old_run"
    old_run.mkdir(parents=True)
    keep_run = tmp_path / "keep_run"
    keep_run.mkdir(parents=True)

    old_ts = time.time() - 10 * 24 * 3600
    os.utime(old_run, (old_ts, old_ts))

    writer = ArtifactWriter(
        base_dir=str(tmp_path),
        run_id="new_run",
        cleanup_enabled=True,
        retention_days=7,
        max_runs=50,
    )
    assert writer.run_dir.exists()
    assert not old_run.exists()
    assert keep_run.exists()


def test_artifact_cleanup_respects_max_runs(tmp_path: Path) -> None:
    for idx in range(5):
        d = tmp_path / f"run_{idx}"
        d.mkdir(parents=True)
        ts = time.time() - idx
        os.utime(d, (ts, ts))

    ArtifactWriter(
        base_dir=str(tmp_path),
        run_id="active_run",
        cleanup_enabled=True,
        retention_days=365,
        max_runs=3,
    )

    dirs = [p for p in tmp_path.iterdir() if p.is_dir()]
    # max_runs includes active_run, so at most 3 dirs should remain.
    assert len(dirs) <= 3
