"""core/tempdir.py: 临时目录被系统清理/RDP 注销删除后, 临时文件与 xlsx 写出必须自愈。"""
from __future__ import annotations

import os
import shutil
import tempfile
import time

import pandas as pd
import pytest

from core import tempdir as td


@pytest.fixture
def restore_tempfile():
    orig_dir = tempfile.tempdir
    orig_get, orig_getb = tempfile.gettempdir, tempfile.gettempdirb
    orig_state = dict(td._state)
    yield
    tempfile.tempdir = orig_dir
    tempfile.gettempdir, tempfile.gettempdirb = orig_get, orig_getb
    td._state.clear()
    td._state.update(orig_state)


def test_install_switches_to_given_dir(tmp_path, restore_tempfile):
    target = tmp_path / "rt" / "tmp"
    got = td.install_tempdir(target)
    assert os.path.normcase(got) == os.path.normcase(str(target))
    assert os.path.normcase(tempfile.gettempdir()) == os.path.normcase(str(target))
    assert target.is_dir()


def test_env_override(tmp_path, monkeypatch, restore_tempfile):
    target = tmp_path / "from_env"
    monkeypatch.setenv(td.ENV_OVERRIDE, str(target))
    got = td.install_tempdir()
    assert os.path.normcase(got) == os.path.normcase(str(target))


def test_deleted_dir_self_heals_for_stdlib_and_openpyxl(tmp_path, restore_tempfile):
    """复现步骤 10 事故: 临时目录中途被整个删掉后, NamedTemporaryFile / xlsx 写出仍成功。"""
    target = tmp_path / "session" / "6"
    td.install_tempdir(target)
    shutil.rmtree(target)                     # 模拟 RDP 注销/存储感知删除 Temp\6
    assert not target.exists()

    with tempfile.NamedTemporaryFile(prefix="openpyxl.", delete=False) as fh:
        fh.write(b"x")
    assert os.path.dirname(fh.name) == str(target)
    os.remove(fh.name)

    shutil.rmtree(target)
    with tempfile.TemporaryDirectory() as d:  # mkdtemp 路径
        assert os.path.isdir(d)

    shutil.rmtree(target)
    from core.io_utils import df_to_excel
    out = tmp_path / "out.xlsx"
    df_to_excel(str(out), {"变体明细": pd.DataFrame({"a": [1, 2]}), "统计": pd.DataFrame({"b": [3]})})
    assert pd.read_excel(out, sheet_name="统计")["b"].tolist() == [3]


def test_bytes_variant_self_heals(tmp_path, restore_tempfile):
    target = tmp_path / "bytes"
    td.install_tempdir(target)
    shutil.rmtree(target)
    fd, name = tempfile.mkstemp(prefix=b"p")
    os.close(fd)
    assert os.path.exists(name)
    os.remove(name)


def test_ensure_rebuilds_system_temp_env(tmp_path, monkeypatch, restore_tempfile):
    sys_tmp = tmp_path / "Temp" / "6"
    monkeypatch.setenv("TEMP", str(sys_tmp))
    monkeypatch.setenv("TMP", str(sys_tmp))
    td.install_tempdir(tmp_path / "own")
    assert sys_tmp.is_dir()
    shutil.rmtree(sys_tmp)
    td.ensure_tempdirs()
    assert sys_tmp.is_dir()


def test_patch_is_idempotent(tmp_path, restore_tempfile):
    td.install_tempdir(tmp_path / "a")
    first = tempfile.gettempdir
    td.install_tempdir(tmp_path / "a")
    td.ensure_tempdirs()
    assert tempfile.gettempdir is first
    assert first.__wrapped__ is not first


def test_cleanup_stale_only_removes_old(tmp_path):
    old_f, new_f, old_d = tmp_path / "old.xml", tmp_path / "new.xml", tmp_path / "olddir"
    old_f.write_text("1")
    new_f.write_text("2")
    old_d.mkdir()
    (old_d / "x").write_text("3")
    past = time.time() - 5 * 86400
    os.utime(old_f, (past, past))
    os.utime(old_d, (past, past))
    assert td.cleanup_stale(tmp_path, days=3) == 2
    assert new_f.exists() and not old_f.exists() and not old_d.exists()


def test_unwritable_falls_back_to_system(tmp_path, monkeypatch, restore_tempfile):
    monkeypatch.setattr(td, "_writable", lambda p: False)
    got = td.install_tempdir(tmp_path / "nope")
    assert td._state["own_dir"] is False
    assert os.path.isdir(got)
