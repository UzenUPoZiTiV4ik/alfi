from threading import Event

import pytest

from app import config, db, profile, ranking, search


TRI = {'i': 1, 'headline': 'Проверить поставки', 'why': 'Изменились условия',
       'kind': 'risk', 'urgency': 2, 'relevant': True}
REF = 'bank:grain:t1'
NOTE = 'Банк ждёт роста цен на зерно. Для ваших поставок это повод пересмотреть цену будущих контрактов.'
START_TRIAGE = ranking.start_triage


def seed_chunk():
    db.ex("INSERT INTO kb_docs(id,title,date) VALUES('grain','Цены зерна','2026-09-01')")
    db.ex("""INSERT INTO kb_chunks(id,doc_id,kind,page,text,quote,sectors_json) VALUES(?,'grain','thesis',2,
             'Банк ждёт роста цен на зерно','Рост цен','["agro"]')""", (REF,))


def test_foreign_commodity_not_macro_even_with_exposure(article):
    article('buckwheat', title='Россия на полгода ограничила экспорт гречихи',
            extract={'scope': 'macro', 'event_type': 'решение регулятора', 'materiality': 4,
                     'sectors': ['agro', 'food'], 'factors': [{'id': 'trade', 'strength': 3}]})
    beverage = {**profile.build('AAA'), 'sector': 'beverages', 'sector_weights': {'agro': 0.45, 'food': 0.5},
                'okved_stems': ['напитк']}
    row, = ranking.candidates('AAA')
    score = ranking.score(row, beverage, 'cfo', {})
    assert score['parts']['sector'] >= 0.2  # старый порог пробивался через контрагентов
    assert score['score'] < config.FEED_THRESHOLD
    assert ranking.score(row, profile.build('AAA'), 'cfo', {})['score'] > score['score'] * 5
    row['extract'] = {}
    assert ranking.score(row, beverage, 'cfo', {})['score'] < config.FEED_THRESHOLD


def test_candidate_choice_bound_to_each_news_and_rejection_final(article, monkeypatch):
    seed_chunk()
    ids = [article('grain'), article('foreign', title='Россия ограничила экспорт гречихи'), article('irrelevant')]
    chunk = ranking.fresh_bank_chunk(REF, 'AAA', 'cfo')
    monkeypatch.setattr(search, 'bank_candidates_for', lambda f, s, q, sess, k: [chunk] if 'гречихи' not in q else [])

    def answer(messages, **_):
        assert 'гречихи' in messages[0]['content'] and 'relevant=false' in messages[0]['content']
        assert REF in messages[1]['content'] and 'Кандидаты банка #2: []' in messages[1]['content']
        template = {**TRI, 'bank_ref_id': REF, 'bank_note': NOTE, 'impact': '−10 млн ₽'}
        return {'items': [template, {**template, 'i': 2}, {**template, 'i': 3, 'relevant': False}]}, {}

    monkeypatch.setattr(ranking.llm, 'chat_json', answer)
    assert ranking.triage('AAA', 'cfo', ids) == 3
    saved = {r['news_id']: db.unj(r['data_json']) for r in db.q('SELECT * FROM triage')}
    assert (saved['grain']['bank_ref_id'], saved['grain']['bank_note']) == (REF, NOTE)
    assert (saved['foreign']['bank_ref_id'], saved['foreign']['bank_note']) == ('', '')
    assert not any(saved['irrelevant'][k] for k in ('bank_ref_id', 'bank_note', 'impact'))
    cards = {it['id']: it for it in ranking.feed('AAA', 'cfo', triage_on=False)['items']}
    assert cards['grain']['bank_refs'][0]['note'] == NOTE and not cards['foreign']['bank_refs']
    assert 'irrelevant' not in cards
    db.ex("DELETE FROM news WHERE id != 'irrelevant'")
    assert not ranking.feed('AAA', 'cfo', triage_on=False)['items']


def test_ready_insight_overrides_card_and_acl(article):
    seed_chunk()
    article('grain')
    source = {'id': REF, 'cited': True}
    alt_note = 'Банк связывает рост цен с урожаем.'

    def refs():
        return ranking.feed('AAA', 'cfo', triage_on=False)['items'][0]['bank_refs']

    def insight(view, source=source):
        doc = {'bank_view': view, 'sources': {REF: source}}
        db.ex('INSERT OR REPLACE INTO insights(key,news_id,result_json) VALUES(?,?,?)', ('AAA|cfo', 'grain', db.j(doc)))

    assert not refs()
    db.ex('INSERT INTO triage(key,news_id,data_json) VALUES(?,?,?)',
          ('AAA|cfo', 'grain', db.j({**TRI, 'bank_ref_id': REF, 'bank_note': NOTE})))
    assert refs()[0]['note'] == NOTE
    insight({'coverage': 'none', 'points': [], 'summary': ''})
    assert not refs()
    view = {'coverage': 'partial', 'summary': alt_note, 'points': [{'text': alt_note, 'sources': [REF]}]}
    insight(view, {'id': REF, 'cited': False})
    assert not refs()
    insight(view)
    assert refs()[0]['note'] == NOTE
    db.ex('DELETE FROM triage')
    ref, = refs()
    assert (ref['note'], ref['id'], ref['page'], ref['doc_title']) == (alt_note, REF, 2, 'Цены зерна')
    db.ex("UPDATE kb_docs SET meta_json='{}', stale=1")
    assert not refs()
    db.ex("UPDATE kb_docs SET meta_json=?, stale=0", (db.j({'roles': ['owner']}),))
    assert not refs()


def test_first_feed_reselects_and_cached_feed_skips_llm(article, monkeypatch):
    article('reject', title='Россия ограничила экспорт гречихи')
    article('keep')
    monkeypatch.setattr(config, 'LLM_API_KEY', 'test')
    monkeypatch.setattr(ranking, 'start_triage', START_TRIAGE)
    calls = []

    def answer(messages, **_):
        calls.append(1)
        sections = messages[1]['content'].split('Кандидаты банка')
        items = [{**TRI, 'i': index, 'relevant': 'гречихи' not in section}
                 for index, section in enumerate(sections[:-1], 1)]
        return {'items': items}, {}

    monkeypatch.setattr(ranking.llm, 'chat_json', answer)
    for _ in range(2):
        data = ranking.feed('AAA', 'cfo')
        assert [item['id'] for item in data['items']] == ['keep']
        assert not data['triage_pending']
    assert calls == [1]


@pytest.mark.parametrize('over_budget', [False, True])
def test_safe_first_page_when_llm_is_slow_or_over_budget(article, monkeypatch, over_budget):
    article('slow')
    monkeypatch.setattr(config, 'LLM_API_KEY', 'test')
    monkeypatch.setattr(ranking, 'TRIAGE_WAIT_SECONDS', 0.01)
    monkeypatch.setattr(ranking.llm, 'budget_state', lambda: {'spent_rub': config.BUDGET_HARD_RUB if over_budget else 0,
                                                              'reserved_rub': 0})
    starts = []

    def slow(*args):
        starts.append(args)
        return Event()  # Не завершился в отведённое время

    monkeypatch.setattr(ranking, 'start_triage', slow)
    card, = ranking.feed('AAA', 'cfo')['items']
    assert bool(starts) != over_budget
    assert not card['triaged'] and not card['bank_refs']


@pytest.mark.parametrize('impact, headline, hidden', [
    ('Прямого эффекта нет: событие в другом регионе', 'Обзор рынка: спрос на кофе в Петербурге', True),
    ('Нет прямого влияния на выручку', 'Рост цен на зерно', True),
    ('', 'Рынок кофе растёт без прямого эффекта для компании', True),
    ('≈ −5–10 млн ₽ в год, на экспорт не влияет', 'Пошлины на ввоз кофе', False),
    ('+1–2% к выручке при росте спроса', 'Спрос на кофе растёт', False),
])
def test_relevant_triage_that_denies_effect_is_rejected(impact, headline, hidden):
    item = ranking.validated(ranking.TriageItem, {**TRI, 'impact': impact, 'headline': headline})
    assert item['relevant'] is (not hidden)
    if hidden:
        assert item['impact'] == ''
