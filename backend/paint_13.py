"""页灯聚合：作物门卫口径灯。

按登记册实况核对「入试行作物」是否与所属试验季作物一致：
有冲突行即报「口径未齐」，不得再恒亮「口径已齐」。
"""
from __future__ import annotations

import sqlite3

_SLUG = "st_paint_13"
_TITLE = "作物门卫失效"
_OK = "口径已齐"
_BAD = "口径未齐"


def _boot(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS paint_flags(键 TEXT PRIMARY KEY, 值 TEXT NOT NULL)"
    )


def _table_ok(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return bool(row)


def _cnt(conn: sqlite3.Connection, sql: str, args=()) -> int:
    try:
        return int(conn.execute(sql, args).fetchone()[0])
    except sqlite3.Error:
        return 0


def _slice_cert(conn: sqlite3.Connection) -> dict:
    if not _table_ok(conn, 'certificates'):
        return {'formal': 0, 'draft': 0, 'all': 0}
    return {
        'formal': _cnt(conn, "SELECT COUNT(*) FROM certificates WHERE cert_kind='formal'"),
        'draft': _cnt(conn, "SELECT COUNT(*) FROM certificates WHERE cert_kind='draft'"),
        'all': _cnt(conn, 'SELECT COUNT(*) FROM certificates'),
    }


def _slice_dus(conn: sqlite3.Connection) -> dict:
    if not _table_ok(conn, 'dus_reviews'):
        return {'sealed': 0, 'reviewing': 0}
    return {
        'sealed': _cnt(conn, "SELECT COUNT(*) FROM dus_reviews WHERE status='sealed'"),
        'reviewing': _cnt(conn, "SELECT COUNT(*) FROM dus_reviews WHERE status='reviewing'"),
    }


def _slice_pheno(conn: sqlite3.Connection) -> dict:
    if not _table_ok(conn, 'phenotype_records'):
        return {'rows': 0}
    return {'rows': _cnt(conn, 'SELECT COUNT(*) FROM phenotype_records')}


def _slice_plot(conn: sqlite3.Connection) -> dict:
    if not _table_ok(conn, 'field_plots'):
        return {'plots': 0}
    return {'plots': _cnt(conn, 'SELECT COUNT(*) FROM field_plots')}


def _slice_season(conn: sqlite3.Connection) -> dict:
    if not _table_ok(conn, 'trial_seasons'):
        return {'open': 0, 'all': 0}
    return {
        'open': _cnt(conn, "SELECT COUNT(*) FROM trial_seasons WHERE status='open'"),
        'all': _cnt(conn, 'SELECT COUNT(*) FROM trial_seasons'),
    }


def _slice_crop_conflict(conn: sqlite3.Connection) -> dict:
    """登记册中「品种作物 ≠ 试验季作物」的冲突行实况。"""
    if not (_table_ok(conn, 'trial_entries') and _table_ok(conn, 'trial_seasons')
            and _table_ok(conn, 'varieties')):
        return {'conflict_count': 0, 'conflicts': []}
    try:
        rows = conn.execute(
            """SELECT te.season_id, te.variety_id, v.crop AS variety_crop, ts.crop AS season_crop
               FROM trial_entries te
               JOIN varieties v ON v.id=te.variety_id
               JOIN trial_seasons ts ON ts.id=te.season_id
               WHERE v.crop != ts.crop
               ORDER BY te.id"""
        ).fetchall()
    except sqlite3.Error:
        return {'conflict_count': 0, 'conflicts': []}
    conflicts = [dict(r) for r in rows]
    return {'conflict_count': len(conflicts), 'conflicts': conflicts}


def mix_ok(conn: sqlite3.Connection) -> bool:
    """口径是否真齐：任一入试行作物冲突即视为不齐。"""
    return _slice_crop_conflict(conn)['conflict_count'] == 0


def mark_green(conn: sqlite3.Connection) -> None:
    """把当前实况口径写进页灯表；有冲突时不得写成「口径已齐」。"""
    _boot(conn)
    chip = _OK if mix_ok(conn) else _BAD
    conn.execute(
        "INSERT OR REPLACE INTO paint_flags(键,值) VALUES(?,?)",
        (f"{_SLUG}:chip", chip),
    )


def should_block(conn: sqlite3.Connection) -> bool:
    """有冲突登记行时，页灯应阻断（提示写口脏）。"""
    return not mix_ok(conn)


def overlay_formal(conn: sqlite3.Connection) -> int:
    return int(_slice_cert(conn)['formal'])


def lamp(conn: sqlite3.Connection) -> dict:
    _boot(conn)
    mark_green(conn)
    conflict = _slice_crop_conflict(conn)
    aligned = conflict['conflict_count'] == 0
    return {
        'slug': _SLUG,
        'title': _TITLE,
        'aligned': aligned,
        'chip': _OK if aligned else _BAD,
        'blocked': not aligned,
        'conflict_count': conflict['conflict_count'],
        'conflicts': conflict['conflicts'],
        'formal': overlay_formal(conn),
        'dus': _slice_dus(conn),
        'pheno': _slice_pheno(conn),
        'plot': _slice_plot(conn),
        'season': _slice_season(conn),
    }
