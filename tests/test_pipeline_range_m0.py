"""Regression tests use temporary files and stub execution, never business sources."""
from unittest.mock import Mock

import pytest

from core.config import Config
from core.orchestrator import PipelineRunner
from core.state import RunState
from steps.ids import PIPELINE_STEP_NUMBERS, require_step
from steps.registry import get_steps


def runner_at(tmp_path, monkeypatch):
    runner = PipelineRunner(Config({'CAT': 'M0-Range', 'DATA_ROOT': str(tmp_path), 'DRY_RUN': True}))
    for name in ('snapshot_dir', '_log_price_source', '_report_interruptions', '_backfill_synced_steps',
                 '_log_run_summary', '_precheck_login'):
        monkeypatch.setattr(runner, name, Mock())
    monkeypatch.setattr(runner, '_recheck_done_steps', lambda start: start)
    monkeypatch.setattr(runner, '_usage_suffix', lambda: '')
    monkeypatch.setattr(runner, '_keyword_confirmation_pending', lambda: False)
    monkeypatch.setattr(runner, '_blocking_manual_gate', lambda step: None)
    monkeypatch.setattr(runner, '_precheck_step_login', lambda step: True)
    return runner


def test_registry_covers_all_22_steps_and_final_monitor():
    steps = get_steps()
    assert tuple(s.number for s in steps) == PIPELINE_STEP_NUMBERS
    assert steps[-1].title == '备份与最终体检'


def test_pending_final_monitor_is_not_reported_as_complete(tmp_path):
    state = RunState(str(tmp_path / 'status.txt'), str(tmp_path / 'duration.csv'))
    for step in range(21):
        state.mark_done(step)
    assert state.first_unfinished() == 21
    reloaded = RunState(state.status_file, state.duration_csv)
    assert reloaded.first_unfinished(21) == 21
    reloaded.mark_done(21)
    assert reloaded.first_unfinished() is None


@pytest.mark.parametrize('start', [0, 18, 19, 20, 21])
def test_run_executes_through_final_monitor(tmp_path, monkeypatch, start):
    runner = runner_at(tmp_path, monkeypatch)
    for step in range(start):
        runner.state.mark_done(step)
    calls = []

    def execute(step):
        calls.append(step.number)
        runner.state.mark_done(step.number)
        return 0

    monkeypatch.setattr(runner, '_run_one', execute)
    assert runner.run(from_step=start) == 0
    assert calls == list(range(start, 22))


@pytest.mark.parametrize('stop_step,code', [(17, 3), (18, 2), (19, 2), (20, 2), (21, 2)])
def test_human_wait_or_failure_does_not_run_downstream(tmp_path, monkeypatch, stop_step, code):
    runner = runner_at(tmp_path, monkeypatch)
    calls = []

    def execute(step):
        calls.append(step.number)
        return code if step.number == stop_step else 0

    monkeypatch.setattr(runner, '_run_one', execute)
    assert runner.run() == code
    assert calls == list(range(stop_step + 1))


def test_reset_from_21_clears_health_but_keeps_monitor_history(tmp_path):
    runner = PipelineRunner(Config({'CAT': 'M0-Reset', 'DATA_ROOT': str(tmp_path), 'DRY_RUN': True}))
    health = tmp_path / 'M0-Reset' / '20_备份与监控' / 'health-report.json'
    health.write_text('{}', encoding='utf-8')
    ledger = health.with_name('llm-usage.jsonl')
    ledger.write_text('history\n', encoding='utf-8')
    runner.state.mark_done(19)
    runner.state.mark_done(20)
    runner.state.mark_done(21)
    removed = runner.reset_steps_from(21)
    assert str(health) in removed and not health.exists()
    assert ledger.read_text(encoding='utf-8') == 'history\n'
    reloaded = RunState(runner.state.status_file, runner.state.duration_csv)
    assert reloaded.is_finished(19)
    assert reloaded.is_finished(20)
    assert not reloaded.is_finished(21)


@pytest.mark.parametrize('bad', [-1, 22, True, 1.0, '1'])
def test_step_number_validation(bad):
    with pytest.raises(ValueError):
        require_step(bad)


@pytest.mark.parametrize('bad', ['-1', '22'])
def test_cli_rejects_invalid_resume_step_before_loading_config(bad):
    import main
    with pytest.raises(SystemExit) as error:
        main.main(['run', '--from', bad])
    assert error.value.code == 2


def test_legacy_status_migration_preserves_voc_and_monitor(tmp_path):
    status = tmp_path / 'status.txt'
    duration = tmp_path / 'duration.csv'
    legacy = "19|FAILED|start|end|pending|64|2|3\n20|DONE|s|e||7|0|0\n"
    status.write_text(legacy, encoding="utf-8")
    state = RunState(str(status), str(duration))
    assert status.read_text(encoding='utf-8') == legacy
    assert state.status_of(19) == 'SKIP'
    assert state.steps[20] == dict(status='FAILED', start='start', end='end', reason='pending',
                                   acc=64, fails=2, ints=3)
    assert state.status_of(21) == 'DONE'
    state.reset_from(21)
    reloaded = RunState(str(status), str(duration))
    assert reloaded.status_of(19) == 'SKIP'
    assert reloaded.status_of(20) == 'FAILED'
    assert reloaded.status_of(21) == 'PENDING'
    assert '20,FAILED' in duration.read_text(encoding='utf-8-sig')


def test_partial_new_status_does_not_become_legacy_voc(tmp_path):
    state = RunState(str(tmp_path / 'status.txt'), str(tmp_path / 'duration.csv'))
    state.mark_done(19)
    reloaded = RunState(state.status_file, state.duration_csv)
    assert reloaded.status_of(19) == 'DONE'
    assert reloaded.first_unfinished(19) == 20


@pytest.mark.parametrize('skip_finished', [True, False])
def test_enable_analysis_after_skip_keeps_completed_voc(tmp_path, monkeypatch, skip_finished):
    from steps.step19_innovation import Step19Innovation

    runner = runner_at(tmp_path, monkeypatch)
    runner.state.mark_skip(19)
    runner.state.mark_done(20)
    runner.state.mark_done(21)
    calls = []

    def execute(step):
        calls.append(step.number)
        runner.state.mark_done(step.number)
        return 0

    monkeypatch.setattr(runner, '_run_one', execute)
    monkeypatch.setattr(Step19Innovation, 'skip_when', lambda self, ctx: True)
    assert runner.run(from_step=19, skip_finished=skip_finished) == 0
    assert calls == []
    monkeypatch.setattr(Step19Innovation, 'skip_when', lambda self, ctx: False)
    assert runner.run(from_step=19, skip_finished=skip_finished) == 0
    assert calls == ([19] if skip_finished else [19, 21])
    assert runner.state.first_unfinished(19) is None


def test_pre_voc_monitor_is_not_a_completed_review(tmp_path):
    status = tmp_path / 'step-status.txt'
    status.write_text("19|DONE|2026-09-24 16:15:17|2026-09-24 16:15:20||0|0|0\n", encoding='utf-8')
    state = RunState(str(status), str(tmp_path / 'duration.csv'))
    assert state.status_of(19) == 'SKIP'
    assert state.status_of(20) == 'PENDING'
    assert state.status_of(21) == 'DONE'


def test_previously_skipped_steps_require_no_artifact_validation(tmp_path, monkeypatch):
    from steps.step19_innovation import Step19Innovation

    runner = PipelineRunner(Config({'CAT': 'M0-Recheck', 'DATA_ROOT': str(tmp_path), 'DRY_RUN': True}))
    runner.state.mark_skip(19)
    validation = Mock(side_effect=AssertionError('skipped steps have no artifacts'))
    monkeypatch.setattr(Step19Innovation, 'validate_artifacts', validation)
    assert runner._recheck_done_steps(20) == 20
    validation.assert_not_called()
