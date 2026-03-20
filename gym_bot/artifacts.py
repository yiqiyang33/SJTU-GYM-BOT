from __future__ import annotations

import json
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from loguru import logger


class ArtifactWriter:
    def __init__(
        self,
        base_dir: str,
        run_id: str,
        cleanup_enabled: bool = True,
        retention_days: int = 7,
        max_runs: int = 120,
    ) -> None:
        self.base_dir = Path(base_dir).expanduser().resolve()
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.run_dir = self.base_dir / run_id
        self.run_dir.mkdir(parents=True, exist_ok=True)
        if cleanup_enabled:
            self._cleanup_old_runs(retention_days=retention_days, max_runs=max_runs)

    def screenshot(self, page: Any, name: str) -> Path:
        path = self.run_dir / f"{self._stamp()}_{name}.png"
        page.screenshot(path=str(path), full_page=True)
        return path

    def html(self, page: Any, name: str) -> Path:
        path = self.run_dir / f"{self._stamp()}_{name}.html"
        content = page.content()
        path.write_text(content, encoding="utf-8")
        return path

    def write_json(self, name: str, data: dict[str, Any]) -> Path:
        path = self.run_dir / f"{self._stamp()}_{name}.json"
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    @staticmethod
    def _stamp() -> str:
        return datetime.now().strftime("%Y%m%d_%H%M%S_%f")

    def _cleanup_old_runs(self, retention_days: int, max_runs: int) -> None:
        run_dirs = [path for path in self.base_dir.iterdir() if path.is_dir() and path != self.run_dir]
        if not run_dirs:
            return

        now = datetime.now()
        cutoff = now - timedelta(days=retention_days)
        to_delete: set[Path] = set()

        for path in run_dirs:
            try:
                modified_at = datetime.fromtimestamp(path.stat().st_mtime)
            except OSError:
                continue
            if modified_at < cutoff:
                to_delete.add(path)

        remaining = [path for path in run_dirs if path not in to_delete]
        remaining.sort(key=lambda path: path.stat().st_mtime, reverse=True)
        keep_count = max(0, max_runs - 1)
        if len(remaining) > keep_count:
            to_delete.update(remaining[keep_count:])

        deleted = 0
        for path in sorted(to_delete):
            try:
                shutil.rmtree(path)
                deleted += 1
            except OSError as exc:
                logger.warning("artifact cleanup failed | path={} | error={}", str(path), repr(exc))

        if deleted > 0:
            logger.info(
                "artifact cleanup done | deleted_runs={} | retention_days={} | max_runs={}",
                deleted,
                retention_days,
                max_runs,
            )
