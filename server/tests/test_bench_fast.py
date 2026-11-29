from app import config, db
from scripts import bench
from scripts.bench_guard import isolated_db


def test_fast_model_precedence_and_effort_for_legacy_agent_override(monkeypatch):
    for name in ('MODEL_AGENT', 'MODEL_FAST', 'FAST_REASONING_EFFORT'):
        monkeypatch.delenv(name, raising=False)
    assert config._fast_routing() == (bench.MODELS['glm'], 'low')
    monkeypatch.setenv('MODEL_AGENT', bench.MODELS['deepseek'])
    assert config._fast_routing() == (bench.MODELS['deepseek'], 'off')
    monkeypatch.setenv('MODEL_FAST', bench.MODELS['glm'])
    monkeypatch.setenv('FAST_REASONING_EFFORT', 'off')
    assert config._fast_routing() == (bench.MODELS['glm'], 'off')


def test_fallback_is_not_credit_for_another_model_and_missing_ttft_is_not_zero():
    model = bench.MODELS['deepseek']
    event = {'id': 'test', 'uid': 'A', 'role': 'cfo'}
    measurement = {'calls': [{'cost_rub': 0.11}], 'outcome': 'ok', 'inline_tags': False,
                   'ttft_sec': None, 'sec': 12.0, 'stream_fallback': True, 'repair': False}
    doc = {'headline': 'Новость', 'readiness': 'ready', 'meta': {'models': {'agent': bench.MODELS['qwen']}}}
    row = bench.pack(measurement, doc, event, model, 'off', 'ctx')
    summary, = bench.summarize([row], 40)
    assert summary['ok_rate'] == summary['ready_rate'] == 0
    assert summary['n_ttft'] == 0 and summary['avg_ttft_sec'] is None
    assert summary['n_final'] == 1 and summary['avg_sec'] == 12
    assert summary['stream_fallback_rate'] == 1 and summary['avg_cost_rub'] == .11
    assert summary['n_judged'] == 0 and summary['judge_avg'] is None


def test_benchmark_isolates_open_connection_and_restores_original_and_uses_cross_family():
    original = config.DB_PATH
    assert db.q1('SELECT COUNT(*) AS n FROM companies')['n'] == 2
    with isolated_db():
        ephemeral = config.DB_PATH
        assert ephemeral != original and db.q1('SELECT COUNT(*) AS n FROM companies')['n'] == 0
    assert not ephemeral.exists() and config.DB_PATH == original
    assert db.q1('SELECT COUNT(*) AS n FROM companies')['n'] == 2
    for model in bench.MODELS.values():
        assert bench.pick_judge(model).split('/')[0] != model.split('/')[0]
    assert bench.p95(range(1, 41)) == 38
