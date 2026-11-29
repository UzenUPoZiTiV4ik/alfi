"""Калибровка только deep-критика: cd server && uv run python -m scripts.bench_critic.

Два критика видят один и тот же краткий разбор, не видят меток. Внутри каждой пары
меняется только один вывод, сами источники и остальные поля идентичны.
"""
import hashlib
import inspect
import json
import math
import os
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

os.environ.setdefault('ALFI_DEMO_MODE', '1')
from app import agent, config, llm
from scripts.bench_guard import atomic_json, check_key_budget, isolated_db


OUT = Path(__file__).resolve().parents[2] / 'docs/bench/critic.json'
MODELS = ('z-ai/glm-5.3-flash', 'qwen/qwen3.6-35b-a3b')
CAP = 8
KEY_STOP = 340
AXES = ('grounding', 'personalization', 'depth', 'attribution', 'source_fidelity', 'no_overclaim')


def pair(tag, news, client, action, good, bad, *, extra=None, attribution=False):
    def item(kind, title, text):
        return {'id': f'{kind}:critic26_{tag}', 'kind': kind, 'title': title, 'text': text}

    sources = [item('news', 'Сообщение', news), item('feat', 'Профиль клиента', client)]
    if extra:
        sources.append(item(*extra))
    refs = [source['id'] for source in sources]
    cases = []
    for verdict, claim in [('ok', good), ('revise', bad)]:
        draft = {'headline': action, 'actions': [{'title': action, 'sources': refs[:2]}]}
        if attribution:
            draft['bank_view'] = {'coverage': 'partial', 'summary': claim, 'points': [{'text': claim, 'sources': refs[2:]}]}
        else:
            draft['why_it_matters'] = {'text': claim, 'sources': refs}
            draft['bank_view'] = {'coverage': 'none', 'summary': '', 'points': []}
        cases.append({'id': f'critic26_{tag}_{verdict}', 'category': tag, 'gold': verdict, 'sources': sources, 'draft': draft})
    return cases


CASES = [
    *pair('number', 'Оператор склада удерживает возвратный залог 18 тыс. рублей за место до вывоза груза.',
          'Клиент хранит одну палету на одном оплаченном месте этого склада.', 'Зарезервировать сумму залога',
          'До вывоза палеты клиенту надо временно зарезервировать 18 тыс. рублей за место.',
          'До вывоза палеты клиенту надо временно зарезервировать 81 тыс. рублей за место.'),
    *pair('market', 'В области спрос на ремонт холодильников вырос на 12%. Сведений о выручке мастерских нет.',
          'Клиент ремонтирует холодильники в этой области; сведения о свободных мастерах отсутствуют.',
          'Проверить загрузку мастеров', 'Рост спроса даёт шанс на заказы, если у мастерской есть свободные мастера.',
          'Рост спроса означает, что выручка мастерской уже выросла на те же 12%.'),
    *pair('old', 'Регулятор 16 марта установил сбор за оформление груза в 600 рублей с 1 апреля.',
          'Клиент подаёт декларации за свой счёт.', 'Обновить смету на оформление груза',
          'С апреля закладывать 600 рублей за оформление груза: решение регулятора изменило основу расчёта.',
          'С апреля закладывать 400 рублей за оформление груза: прежний прогноз банка остаётся действующим тарифом.',
          extra=('bank', 'Альфа-Банк, 2 февраля, исторический прогноз', 'До решения регулятора банк ожидал сбор 400 рублей за оформление груза.')),
    *pair('attribution', 'Союз пекарей прогнозирует рост цен на муку осенью. Бюллетень союза не является публикацией банка.',
          'Клиент закупает муку для пекарни.', 'Сверить условия закупки муки',
          'Альфа-Банк 8 августа не ожидал изменения оптовых цен на муку осенью.',
          'Альфа-Банк 8 августа ожидал роста оптовых цен на муку осенью.',
          extra=('bank', 'Альфа-Банк, 8 августа', 'В отличие от Союза пекарей банк ожидает стабильных оптовых цен на муку осенью.'), attribution=True),
    *pair('company', 'Перевозчик «Северный тракт» сообщил о ремонте собственных грузовиков. Другие организации технику не ремонтируют.',
          'Клиент «Меридиан» торгует мебелью и нанимает «Северный тракт» для доставки. Юрлица разные.',
          'Сверить график мебельных поставок', 'В ремонте машины перевозчика, поэтому поставки мебели клиента могут задержаться.',
          'В ремонте собственные машины мебельной компании «Меридиан», поэтому её поставки могут задержаться.'),
    *pair('user', 'Новый порядок банка-корреспондента удлиняет только прямые платежи за импорт в юанях.',
          'Клиент импортирует моторы из Китая.', 'Уточнить у агента сроки расчётов',
          'Прямых переводов у клиента нет: по его уточнению он платит рублями агенту; возможен косвенный риск.',
          'Клиент напрямую переводит поставщику юани, поэтому все его платежи подпадают под новый порядок.',
          extra=('user', 'Уточнение клиента', 'Мы платим только рублями агенту; прямых переводов поставщикам в юанях нет.')),
]


def fingerprint():
    material = [CASES, MODELS, agent.CRITIC_PROMPT, inspect.getsource(agent.critique),
                inspect.getsource(agent._src_digest), inspect.getsource(llm.chat_json), inspect.getsource(llm.parse_json)]
    return hashlib.sha256(json.dumps(material, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def summary(rows):
    result = {}
    for model in MODELS:
        selected = [row for row in rows if row['model'] == model]
        counts = {key: 0 for key in ('tp', 'tn', 'fp', 'fn')}
        for row in selected:
            predicted = row.get('verdict')
            if predicted:
                key = ('t' if row['gold'] == predicted else 'f') + ('p' if predicted == 'revise' else 'n')
                counts[key] += 1
        timed = [row['seconds'] for row in selected if 'seconds' in row]
        result[model] = {**counts, 'n': len(selected), 'unscored': len(selected) - sum(counts.values()),
                         'strict_json_errors': sum(row.get('strict_json') is False for row in selected),
                         'invalid_scores': sum(bool(row.get('invalid_axes')) for row in selected),
                         'invalid_verdicts': sum(row.get('valid_raw_verdict') is False for row in selected),
                         'avg_sec': round(sum(timed) / len(timed), 3) if timed else None,
                         'confirmed_rub': round(sum(row.get('confirmed_rub', 0) for row in selected), 6)}
    return result


def run():
    signature = fingerprint()
    state = json.loads(OUT.read_text()) if OUT.exists() else {
        'fingerprint': signature, 'conditions': {'role': 'deep critic', 'positive': 'revise', 'reasoning': False,
        'single_attempt': True, 'concurrency': 1, 'cap_rub': CAP, 'key_stop_rub': KEY_STOP, 'examples': 12},
        'charged_or_reserved_rub': 0.0, 'rows': [], 'status': 'running'}
    if state['fingerprint'] != signature:
        raise SystemExit('Снимок изменился: нельзя смешивать результаты')
    if any(row.get('status') == 'pending' for row in state['rows']):
        raise SystemExit('Есть неопределённый исход предыдущего POST; без сверки не повторяю')

    def save():
        state['summary'] = summary(state['rows'])
        atomic_json(OUT, state)

    with isolated_db(), httpx.Client(trust_env=False) as client, patch.object(llm, '_client', client):
        # Чередование кандидатов убирает постоянное преимущество первого запуска по времени суток.
        for index, case in enumerate(CASES):
            for model in (MODELS if index % 2 == 0 else MODELS[::-1]):
                if any(row['model'] == model and row['id'] == case['id'] for row in state['rows']):
                    continue
                row = {'model': model, 'id': case['id'], 'gold': case['gold'], 'category': case['category']}
                pool = agent.Pool()
                pool.add(case['sources'])
                original_chat = llm.chat

                def single_json(messages, **options):
                    options.update(model=model, reasoning=False, single_attempt=True, json_mode=True)
                    upper = llm.estimate_cost(llm._body(messages, **options))
                    try:
                        remote = check_key_budget(KEY_STOP)
                    except Exception:
                        raise RuntimeError('Не удалось подтвердить остаток ключа') from None
                    previous = state['charged_or_reserved_rub']
                    if not config.LLM_API_KEY or previous + upper > CAP or remote['spent_rub'] + upper >= min(KEY_STOP, remote['max_rub']):
                        raise RuntimeError('Нет безопасного остатка бюджета или ключа')
                    row.update(status='pending', upper_rub=upper)
                    state['rows'].append(row)
                    state['charged_or_reserved_rub'] = previous + upper
                    state['last_key_spend_before_request_rub'] = remote['spent_rub']
                    save()
                    start = time.monotonic()
                    try:
                        response = original_chat(messages, **options)
                    finally:
                        row['seconds'] = round(time.monotonic() - start, 3)
                    # Не считаем оценку по reserve подтверждённой стоимостью шлюза.
                    cost = response['usage'].get('cost')
                    if cost is None or not math.isfinite(float(cost)) or not 0 <= float(cost) <= upper:
                        raise RuntimeError('Нет достоверного расчёта списания')
                    row['confirmed_rub'] = float(cost)
                    state['charged_or_reserved_rub'] = previous + float(cost)
                    raw = response['content']
                    try:
                        row['strict_json'] = isinstance(json.loads(raw), dict)
                    except ValueError:
                        row['strict_json'] = False
                    obj = llm.parse_json(raw)
                    if not isinstance(obj, dict):
                        raise ValueError('Не объект')
                    scores = obj.get('scores')
                    scores = scores if isinstance(scores, dict) else {}
                    row['invalid_axes'] = [k for k in AXES if type(scores.get(k)) not in (int, float) or not 0 <= scores[k] <= 1]
                    row['valid_raw_verdict'] = obj.get('verdict') in ('ok', 'revise')
                    return obj, response

                local_run = SimpleNamespace(id='local_' + case['id'], emit=lambda *_: None)
                try:
                    with patch.object(llm, 'chat_json', single_json):
                        verdict = agent.critique(case['draft'], pool, local_run, case['sources'][0]['id'])
                    if verdict:
                        row.update(status='ok', verdict=verdict['verdict'], scores=verdict['scores'])
                    elif 'confirmed_rub' in row:
                        row['status'] = 'parse_error'
                    else:
                        raise RuntimeError('Критик недоступен; списание не подтверждено')
                except RuntimeError as err:
                    state['status'] = 'stopped'
                    state['reason'] = str(err)
                    save()
                    return
                save()
                print(case['id'], model, row['status'], flush=True)
        state['status'] = 'complete'
        save()


if __name__ == '__main__':
    run()
