import asyncio
import logging
import sqlite3
import types

import cogs.gift_redemption as gr
import cogs.gift_redemption_results as results
import cogs.gift_views as gv


def _interaction(sent):
    async def send_message(*args, **kwargs):
        sent.append((args, kwargs))
        return types.SimpleNamespace()

    async def original_response():
        return types.SimpleNamespace()

    return types.SimpleNamespace(
        user=types.SimpleNamespace(id=123),
        guild_id=456,
        response=types.SimpleNamespace(send_message=send_message),
        original_response=original_response,
    )


def test_list_shows_active_and_invalid_history_with_counts(monkeypatch):
    mc = sqlite3.connect(":memory:")
    mc.execute("CREATE TABLE gift_codes (giftcode TEXT PRIMARY KEY, date TEXT, validation_status TEXT)")
    mc.execute("CREATE TABLE user_giftcodes (fid INTEGER, giftcode TEXT, status TEXT, PRIMARY KEY (fid, giftcode))")
    mc.executemany("INSERT INTO gift_codes VALUES (?, ?, ?)", [
        ("ACTIVE1", "2026-12-01", "validated"),
        ("VIP1219", "2026-12-19", "invalid"),
        ("WINTER1219", "2026-12-19", "invalid"),
    ])
    mc.executemany("INSERT INTO user_giftcodes VALUES (?, ?, ?)", [
        (1, "ACTIVE1", "SUCCESS"),
        (2, "ACTIVE1", "RECEIVED"),
        (3, "ACTIVE1", "TOO_POOR_SPEND_MORE"),
    ])
    mc.commit()
    monkeypatch.setattr(gv.PermissionManager, "is_admin", staticmethod(lambda user_id: (False, False)))

    sent = []
    asyncio.run(gv.list_gift_codes(types.SimpleNamespace(cursor=mc.cursor()), _interaction(sent)))
    embed = sent[0][1]["embed"]
    fields = {field.name: field.value for field in embed.fields}
    assert "Used by: 2 users (redeemed 1, already 1, failed 1)" in fields["Active: ACTIVE1"]
    assert "Status: invalid" in fields["History: VIP1219"]
    assert "No redemption attempts recorded." in fields["History: VIP1219"]
    assert "History: WINTER1219" in fields


def test_detail_merges_registry_missing_and_failed_reasons():
    rows = results._load_results(
        "VIP1219",
        [(1, "SUCCESS", None), (2, "RECEIVED", None), (3, "TOO_POOR_SPEND_MORE", None)],
        users_rows=[
            (1, "Ana", "10"),
            (2, "Beto", "10"),
            (3, "Carmen", "10"),
            (4, "Diego", "10"),
        ],
    )
    assert [(row["nickname"], row["bucket"], row["status"]) for row in rows] == [
        ("Ana", "success", "SUCCESS"),
        ("Beto", "already", "RECEIVED"),
        ("Carmen", "failed", "TOO_POOR_SPEND_MORE"),
        ("Diego", "missing", "NOT_ATTEMPTED"),
    ]


def test_detail_no_attempts_still_shows_registry():
    rows = results._load_results(
        "WINTER1219", [], users_rows=[(1, "Ana", "10"), (2, "Beto", "10")])
    assert [row["bucket"] for row in rows] == ["missing", "missing"]


def test_history_schema_migration_is_additive_and_preserves_rows():
    mc = sqlite3.connect(":memory:")
    mc.execute("CREATE TABLE user_giftcodes (fid INTEGER, giftcode TEXT, status TEXT, PRIMARY KEY (fid, giftcode))")
    mc.execute("INSERT INTO user_giftcodes VALUES (1, 'OLD', 'SUCCESS')")
    cog = types.SimpleNamespace(cursor=mc.cursor(), conn=mc, logger=logging.getLogger("test"))

    gr.batch_insert_user_giftcodes(cog, [(2, "VIP1219", "TOO_POOR_SPEND_MORE")])

    assert mc.execute("SELECT fid, giftcode, status FROM user_giftcodes ORDER BY fid").fetchall() == [
        (1, "OLD", "SUCCESS"),
        (2, "VIP1219", "TOO_POOR_SPEND_MORE"),
    ]
    columns = {row[1] for row in mc.execute("PRAGMA table_info(user_giftcodes)")}
    assert "last_attempt_at" in columns


def test_error_breakdown_groups_reason_and_names():
    text = gr.error_breakdown({
        "TOO_POOR_SPEND_MORE": [("Ana", 1), ("Beto", 2)],
        "TIME_ERROR": [("Carmen", 3)],
    }, 4000)
    assert "TOO_POOR_SPEND_MORE" in text
    assert "Ana" in text and "Beto" in text
    assert "TIME_ERROR" in text and "Carmen" in text
