import pytest

from app import db, digest, ranking


def test_calendar_digest_uses_inclusive_due_dates_and_all_pages(client, auth, monkeypatch):
    def feed(uid, role, *, triage_on, browse, use_picks):
        assert (uid, role, triage_on, browse, use_picks) == ('AAA', 'cfo', False, True, True)
        dates = ['2026-12-01'] * 25 + ['2026-12-03', '2026-12-04', '2026-11-30']
        return {'items': [{'id': f'n{i}', 'headline': 'Изменение цен', 'title': 'Новость', 'kind': 'risk',
                           'due_date': day, 'published': '2026-11-01', 'why': 'Меняется стоимость закупки',
                           'impact': 'Рост расходов', 'source': 'Тест'} for i, day in enumerate(dates)]}

    monkeypatch.setattr(ranking, 'feed', feed)
    args = {'period': 'range', 'date_from': '2026-12-01', 'date_to': '2026-12-03', 'read': ['n0']}
    result = client.post('/api/digests', headers=auth(), json=args)
    assert result.status_code == 200
    built = result.json()
    assert built['status'] == 'ready'
    url = '/api/digests/' + built['id']
    doc = client.get(url, headers=auth()).json()
    assert doc['period'] == 'range' and doc['stats']['total'] == 25
    assert (doc['window']['from'], doc['window']['to'], doc['window']['stale']) == ('2026-12-01', '2026-12-03', False)
    assert [card['id'] for card in doc['items']] == [f'n{i}' for i in range(1, 26)]
    assert all(card['analysis_source'] == 'card' for card in doc['items'])
    assert client.get(url, headers=auth('BBB', 'cfo')).status_code == 404
    assert client.get(url, headers=auth('AAA', 'ceo')).status_code == 404
    assert client.post('/api/digests', headers=auth(), json=args).json() == {**built, 'status': 'exists'}
    assert not db.q('SELECT id FROM runs') and not db.q('SELECT key FROM insights')
    assert set(digest.get_settings('AAA', 'cfo')) == {'day', 'week'}


@pytest.mark.parametrize('start,end', [('2026-12-03', '2026-12-02'), ('2026-02-30', '2026-03-01'),
                                       ('2026-1-01', '2026-12-01'), ('2026-12-03', None)])
def test_invalid_calendar_range(client, auth, start, end):
    result = client.post('/api/digests', headers=auth(), json={'period': 'range', 'date_from': start, 'date_to': end})
    assert result.status_code == 422


def test_empty_one_day_has_no_fallback_or_schedule(client, auth):
    result = client.post('/api/digests', headers=auth(), json={'period': 'range', 'date_from': '2027-01-02', 'date_to': '2027-01-02'})
    doc = client.get('/api/digests/' + result.json()['id'], headers=auth()).json()
    assert doc['items'] == [] and doc['stats']['total'] == 0
    assert doc['window']['from'] == doc['window']['to'] == '2027-01-02'
