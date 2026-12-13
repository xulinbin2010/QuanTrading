"""原子文件写入工具：确保 Parquet / JSON / 文本落盘不会留下半写损坏文件。"""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

import pandas as pd


def atomic_write_bytes(path: Path | str, data: bytes) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with NamedTemporaryFile(
            mode='wb',
            dir=target.parent,
            prefix=f'.{target.name}.',
            suffix='.tmp',
            delete=False,
        ) as tf:
            tmp_path = Path(tf.name)
            tf.write(data)
        tmp_path.replace(target)
        return target
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def atomic_write_text(path: Path | str, text: str, encoding: str = 'utf-8') -> Path:
    return atomic_write_bytes(path, text.encode(encoding))


def atomic_write_json(
    path: Path | str,
    obj: Any,
    *,
    indent: int | None = None,
    ensure_ascii: bool = False,
) -> Path:
    payload = json.dumps(obj, ensure_ascii=ensure_ascii, indent=indent)
    return atomic_write_text(path, payload, encoding='utf-8')


def atomic_write_parquet(path: Path | str, df: pd.DataFrame) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with NamedTemporaryFile(
            dir=target.parent,
            prefix=f'.{target.name}.',
            suffix='.parquet.tmp',
            delete=False,
        ) as tf:
            tmp_path = Path(tf.name)
        df.to_parquet(tmp_path)
        tmp_path.replace(target)
        return target
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
