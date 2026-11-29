"""Накопительные подборки: одна готовая карточка на новость, компанию и роль."""
from __future__ import annotations

from . import db


def publication(uid: str, role: str) -> str | None:
    row = db.q1('SELECT prepared FROM demo_feed_picks WHERE uid=? AND role=? AND arrival_floor IS NOT NULL', (uid, role))
    return row['prepared'] if row else None


def cards(uid: str, role: str) -> list[dict]:
    rows = db.q('''SELECT cards.card_json FROM demo_feed_cards cards JOIN news ON news.id=cards.news_id
                   WHERE cards.uid=? AND cards.role=? AND coalesce(news.user_uid,'')='' ORDER BY cards.seq''', (uid, role))
    return [db.unj(row['card_json']) for row in rows]


def publish(results: list, stamp: str, sort_key) -> None:
    with db.transaction() as connection:
        changed = False
        for uid, role, floor, batch in results:
            if not batch:
                continue
            before = connection.total_changes
            for card in batch:
                connection.execute('''INSERT OR IGNORE INTO demo_feed_cards(uid,role,news_id,card_json)
                    SELECT ?,?,n.id,? FROM news n JOIN triage t ON t.news_id=n.id AND t.key=?
                    WHERE n.id=? AND coalesce(n.user_uid,'')='' AND json_extract(t.data_json,'$.relevant')=1''',
                    (uid, role, db.j(card), f'{uid}|{role}', card['id']))
            if before == connection.total_changes:
                continue
            ranked = sorted(cards(uid, role), key=sort_key)
            connection.execute('''INSERT INTO demo_feed_picks(uid,role,ids_json,prepared,arrival_floor) VALUES(?,?,?,?,?)
                ON CONFLICT(uid,role) DO UPDATE SET ids_json=excluded.ids_json, prepared=excluded.prepared,
                arrival_floor=coalesce(demo_feed_picks.arrival_floor,excluded.arrival_floor)''',
                (uid, role, db.j([item['id'] for item in ranked]), stamp, floor))
            changed = True
        if changed:
            connection.execute('UPDATE content_revision SET feed=feed+1 WHERE id=1')
