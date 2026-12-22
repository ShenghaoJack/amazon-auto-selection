"""Configuration scanning recovers from import failures without bypassing visibility."""
import builtins
from pathlib import Path

import webui.server as server


def _write(root, name, cat):
    path = root / 'data' / name / 'config.yaml'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'CAT: "{cat}"\nDATA_ROOT: "data"\n', encoding='utf-8')
    return path


def test_scan_falls_back_and_retains_category_permissions(tmp_path, monkeypatch):
    monkeypatch.setattr(server, 'PROJECT_ROOT', tmp_path)
    server.invalidate_config_cache()
    _write(tmp_path, 'One-US-202610', 'One-US-202610')
    _write(tmp_path, 'Two-US-202610', 'Two-US-202610')
    _write(tmp_path, 'template', 'your-category-US-YYYYMM')
    (tmp_path / 'config.yaml').write_text('CAT: "xxx"\n', encoding='utf-8')
    original_import = builtins.__import__

    def unavailable(name, *args, **kwargs):
        if name == 'core.category_config':
            raise ImportError('simulated failure')
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', unavailable)
    h = server.Handler.__new__(server.Handler)
    h._allowed_cats = lambda: None
    assert {i['cat'] for i in h._api_configs()['configs']} == {'One-US-202610', 'Two-US-202610'}
    h._allowed_cats = lambda: {'Two-US-202610'}
    assert [i['cat'] for i in h._api_configs()['configs']] == ['Two-US-202610']


def test_empty_and_new_category_config_not_stuck_in_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(server, 'PROJECT_ROOT', tmp_path)
    server.invalidate_config_cache()
    (tmp_path / 'data' / 'Real-US-202610').mkdir(parents=True)
    (tmp_path / 'config.yaml').write_text('CAT: "xxx"\n', encoding='utf-8')
    h = server.Handler.__new__(server.Handler)
    assert h._scan_configs() == []
    assert 'v' not in server._SCAN_CONFIGS_CACHE
    _write(tmp_path, 'Real-US-202610', 'Real-US-202610')
    assert [i['cat'] for i in h._scan_configs()] == ['Real-US-202610']


def test_placeholder_changed_to_real_category_invalidates_file_list(tmp_path, monkeypatch):
    monkeypatch.setattr(server, 'PROJECT_ROOT', tmp_path)
    server.invalidate_config_cache()
    path = _write(tmp_path, 'Real-US-202610', 'xxx')
    (tmp_path / 'config.yaml').write_text('CAT: "Root"\n', encoding='utf-8')
    h = server.Handler.__new__(server.Handler)
    assert {i['cat'] for i in h._scan_configs()} == {'Root'}
    path.write_text('CAT: "Real-US-202610"\nDATA_ROOT: "data"\n', encoding='utf-8')
    assert {i['cat'] for i in h._scan_configs()} == {'Root', 'Real-US-202610'}
