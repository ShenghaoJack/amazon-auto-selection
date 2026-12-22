"""Shared pytest fixtures for workspace tests."""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolate_amz_crawl_lock_dir(tmp_path, monkeypatch):
    """隔离测试期亚马逊并发锁目录，避免与本机正在运行的实测/生产任务互斥。"""
    monkeypatch.setenv("PIPELINE_AMZ_LOCK_DIR", str(tmp_path / "amz_locks"))


@pytest.fixture
def ws_tmp(tmp_path):
    """兼容两仓共有的配置与看板回归用例。"""
    return str(tmp_path)
