import asyncio
import json

import httpx
import pytest

from app import agent, config, db, llm, main


@pytest.mark.parametrize(('tail', 'expected'), [
    ('"обры', 'обры'), ('"а\\', 'а'), (r'"а\u04', 'а'), (r'"а\"б', 'а"б'),
    (r'"а\\б\n', 'а\\б\n'), ('-12', -12), ('true', True), ('false', False), ('null', None),
])
def test_partial_values(tail, expected):
    assert llm.parse_partial_json('```json\n{"ключ":' + tail) == {'ключ': expected}


@pytest.mark.parametrize('tail', ['"клю', '"ключ":', '"a":tru', '"b":nu', '"c":1e'])
def test_partial_preserves_completed_fields(tail):
    assert llm.parse_partial_json('{"текст":"готов",' + tail) == {'текст': 'готов'}


def mock_gateway(monkeypatch, transport):
    monkeypatch.setattr(config, 'LLM_API_KEY', 'test')
    monkeypatch.setattr(llm, '_client', httpx.Client(transport=httpx.MockTransport(transport)))


def test_stream_usage_and_options_retry(monkeypatch):
    calls = []
    partials = []
    usage = {'prompt_tokens': 80, 'completion_tokens': 20, 'cost': 0.02}

    def gateway(request):
        body = json.loads(request.content)
        calls.append(body)
        if 'stream_options' in body:
            return httpx.Response(422)
        chunks = [{'choices': [{'delta': {'content': part}}]} for part in ['{"headline":"Но', 'вость"', '}']]
        chunks.append({'choices': [], 'usage': usage})
        sse = ''.join('data: ' + json.dumps(chunk, ensure_ascii=False) + '\n\n' for chunk in chunks) + 'data: [DONE]\n\n'
        return httpx.Response(200, text=sse)

    def consume(obj):
        partials.append(obj)
        raise RuntimeError('client disconnected')

    mock_gateway(monkeypatch, gateway)
    obj, meta = llm.chat_json_stream([], on_partial=consume, throttle_ms=0)
    assert obj == {'headline': 'Новость'} and meta['usage'] == usage and meta['cost'] == usage['cost']
    assert partials == [{'headline': 'Но'}, obj]
    assert len(calls) == 2 and all(body['stream'] for body in calls)
    assert [r['ok'] for r in db.q('SELECT ok FROM llm_calls ORDER BY id')] == [0, 1]
    assert not db.q('SELECT * FROM llm_reservations')


def test_broken_stream_releases_budget_before_fallback(monkeypatch):
    def gateway(request):
        if json.loads(request.content).get('stream'):
            return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"{\\"a\\":"}}]}\n\n')
        assert db.q1('SELECT count(*) n FROM llm_reservations')['n'] == 1
        return httpx.Response(200, json={'choices': [{'message': {'content': '{"a":1}'}}], 'usage': {'cost': 0.01}})

    mock_gateway(monkeypatch, gateway)
    fallback_events = []
    obj, meta = llm.chat_json_stream([], on_stream_fallback=lambda: fallback_events.append('fallback'))
    assert fallback_events == ['fallback']
    assert meta['stream_fallback'] and obj == {'a': 1}
    assert meta['cost'] == pytest.approx(llm.spent_today())
    monkeypatch.setattr(config, 'BUDGET_HARD_RUB', 0)
    with pytest.raises(llm.BudgetExceeded):
        llm.chat_json_stream([])
    assert len(db.q('SELECT * FROM llm_calls')) == 2


def test_smoke_does_not_retry_non_streaming_and_low_uses_configured_model(monkeypatch):
    requests = []

    def gateway(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, text='data: [DONE]\n\n')

    mock_gateway(monkeypatch, gateway)
    monkeypatch.setitem(config.MODELS, 'agent', 'z-ai/glm-5.3-flash')
    with pytest.raises(llm.LLMError):
        llm.chat_json_stream([], stream_only=True, role='agent', reasoning=True, reasoning_effort='low')
    assert len(requests) == 1
    assert requests[0]['model'] == 'z-ai/glm-5.3-flash'
    assert requests[0]['reasoning'] == {'enabled': True, 'effort': 'low'}


def test_critic_can_recover_when_its_primary_is_the_general_fallback(monkeypatch):
    reviewer = 'qwen/qwen3.6-35b-a3b'
    backup = 'z-ai/glm-5.3-flash'
    monkeypatch.setitem(config.MODELS, 'critic', reviewer)
    monkeypatch.setitem(config.MODELS, 'fallback', reviewer)
    monkeypatch.setitem(config.MODELS, 'critic_fallback', backup)
    calls = []

    def gateway(request):
        body = json.loads(request.content)
        calls.append(body)
        if body['model'] == reviewer:
            return httpx.Response(404)
        return httpx.Response(200, json={'choices': [{'message': {'content': 'ok'}}], 'usage': {'cost': 0.01}})

    mock_gateway(monkeypatch, gateway)
    reply = llm.chat([], role='critic', reasoning=True)
    assert [body['model'] for body in calls] == [reviewer, backup]
    assert not calls[-1]['reasoning']['enabled'] and reply['fallback']


def test_ephemeral_sse_and_reconnect(monkeypatch):
    monkeypatch.setattr(agent, 'STREAM_POLL', 30)
    run = agent.Run('insight', 'AAA', 'cfo', 'a')
    run.emit('context', 'контекст')

    async def read_stream():
        stream = main.sse(run.id, after_seq=1).body_iterator
        assert 'event: start' in await anext(stream)
        waiting = asyncio.create_task(anext(stream))
        await asyncio.sleep(0.01)
        run.emit('partial', '', {'result': {'headline': 'Но'}})
        packet = await asyncio.wait_for(waiting, 1)
        assert 'event: partial' in packet and '"seq"' not in packet and 'id:' not in packet
        resumed = agent.events(run.id, after_seq=1)
        assert (await anext(resumed))['type'] == 'partial'
        run.emit('final', 'готов')
        run.finish('ok')
        assert (await anext(resumed))['seq'] == 2
        assert [ev['type'] async for ev in resumed] == ['done']
        await stream.aclose()

    asyncio.run(read_stream())
    assert run.id not in agent._listeners and run.id not in agent._snapshots
    assert [step['type'] for step in agent.trace(run.id)['steps']] == ['context', 'final']
