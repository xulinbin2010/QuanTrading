"""统一异步回测任务仓储（有界线程池 + 原子磁盘持久化 + 懒加载历史）。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Optional

from core.io_utils import atomic_write_json

_logger = logging.getLogger(__name__)


class AsyncTaskRepository:
    """为回测类后台任务提供统一的任务状态机、有界线程池与磁盘 JSON 持久化。"""

    def __init__(
        self,
        results_dir: str | Path,
        *,
        name: str = 'backtest',
        max_workers: int = 2,
        save_on_error: bool = True,
        init_event_loop: bool = False,
        get_results_dir: Callable[[], str | Path] | None = None,
        get_tasks: Callable[[], dict[str, dict]] | None = None,
        get_loaded: Callable[[], bool] | None = None,
        set_loaded: Callable[[bool], None] | None = None,
    ) -> None:
        self._default_dir = Path(results_dir)
        self.name = name
        self._save_on_error = save_on_error
        self._init_event_loop = init_event_loop
        self._get_results_dir = get_results_dir
        self._get_tasks = get_tasks
        self._get_loaded = get_loaded
        self._set_loaded = set_loaded

        self._tasks: dict[str, dict] = {}
        self._loaded = False
        self.lock = threading.Lock()
        self._executor = ThreadPoolExecutor(
            max_workers=max(1, int(max_workers)),
            thread_name_prefix=f'{name}_worker',
        )

    @property
    def results_dir(self) -> Path:
        return Path(self._get_results_dir()) if self._get_results_dir else self._default_dir

    @property
    def tasks(self) -> dict[str, dict]:
        return self._get_tasks() if self._get_tasks else self._tasks

    def _is_loaded(self) -> bool:
        return self._get_loaded() if self._get_loaded else self._loaded

    def _mark_loaded(self, value: bool) -> None:
        if self._set_loaded:
            self._set_loaded(value)
        else:
            self._loaded = value

    def save_task(self, task_id: str, task: dict) -> None:
        fp = self.results_dir / f'{task_id}.json'
        payload = {
            'task_id': task_id,
            'status': task['status'],
            'created_at': task['created_at'],
            'params': task['params'],
            'result': task.get('result'),
            'error': task.get('error'),
        }
        atomic_write_json(fp, payload, indent=2)

    def load_history(self) -> None:
        with self.lock:
            if self._is_loaded():
                return
            rdir = self.results_dir
            tmap = self.tasks
            if rdir.exists():
                for fp in sorted(rdir.glob('*.json')):
                    try:
                        data = json.loads(fp.read_text(encoding='utf-8'))
                        tid = data['task_id']
                        if tid not in tmap:
                            tmap[tid] = {
                                'status': data['status'],
                                'progress': 1.0 if data['status'] == 'completed' else 0.0,
                                'result': data.get('result'),
                                'error': data.get('error'),
                                'created_at': data['created_at'],
                                'params': data.get('params', {}),
                            }
                    except Exception:
                        pass
            self._mark_loaded(True)

    def submit(
        self,
        params: dict,
        runner: Callable[[str, dict], Any],
        *,
        on_success: Callable[[str, dict, Any], None] | None = None,
    ) -> str:
        task_id = str(uuid.uuid4())
        with self.lock:
            self.tasks[task_id] = {
                'status': 'pending',
                'progress': 0.0,
                'result': None,
                'error': None,
                'created_at': time.strftime('%Y-%m-%d %H:%M:%S'),
                'params': params,
            }
        self._executor.submit(self._execute, task_id, params, runner, on_success)
        return task_id

    def _execute(
        self,
        task_id: str,
        params: dict,
        runner: Callable[[str, dict], Any],
        on_success: Callable[[str, dict, Any], None] | None,
    ) -> None:
        if self._init_event_loop:
            try:
                asyncio.get_event_loop()
            except RuntimeError:
                asyncio.set_event_loop(asyncio.new_event_loop())

        with self.lock:
            task = self.tasks.get(task_id)
            if task is not None:
                task['status'] = 'running'

        try:
            result = runner(task_id, params)
            if on_success is not None:
                on_success(task_id, params, result)
            with self.lock:
                task = self.tasks[task_id]
                task['result'] = result
                task['status'] = 'completed'
                task['progress'] = 1.0
                snapshot = dict(task)
            self.save_task(task_id, snapshot)
        except Exception as exc:
            _logger.exception('[%s %s] 失败: %s', self.name, task_id[:8], exc)
            with self.lock:
                task = self.tasks.get(task_id)
                if task is not None:
                    task['status'] = 'failed'
                    task['error'] = str(exc) or type(exc).__name__
                    snapshot = dict(task)
                else:
                    snapshot = None
            if self._save_on_error and snapshot is not None:
                try:
                    self.save_task(task_id, snapshot)
                except Exception:
                    pass

    def get_status(self, task_id: str) -> Optional[dict]:
        self.load_history()
        with self.lock:
            task = self.tasks.get(task_id)
            if task is None:
                return None
            return {
                'task_id': task_id,
                'status': task['status'],
                'progress': task['progress'],
                'error': task.get('error'),
            }

    def get_result(self, task_id: str) -> Optional[Any]:
        self.load_history()
        with self.lock:
            task = self.tasks.get(task_id)
            if task is None or task['status'] != 'completed':
                return None
            return task.get('result')

    def snapshot_items(self) -> list[tuple[str, dict]]:
        self.load_history()
        with self.lock:
            return list(self.tasks.items())

    def delete_item(self, task_id: str) -> bool:
        self.load_history()
        with self.lock:
            task = self.tasks.get(task_id)
            if task is None or task.get('status') in ('pending', 'running'):
                return False
            self.tasks.pop(task_id, None)
        path = self.results_dir / f'{task_id}.json'
        if path.exists():
            try:
                os.remove(path)
            except OSError:
                pass
        return True

    def clear_finished(self) -> int:
        self.load_history()
        to_remove: list[str] = []
        with self.lock:
            tmap = self.tasks
            for tid, task in list(tmap.items()):
                if task.get('status') not in ('pending', 'running'):
                    tmap.pop(tid, None)
                    to_remove.append(tid)
        for tid in to_remove:
            path = self.results_dir / f'{tid}.json'
            if path.exists():
                try:
                    os.remove(path)
                except OSError:
                    pass
        return len(to_remove)
