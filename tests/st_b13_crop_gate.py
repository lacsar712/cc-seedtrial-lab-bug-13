"""seedtrial-bugfix-13 甲：作物不一致仍入试 —— 门卫恒真缺陷复现/回归。

失败测甲盯：门卫恒真时，冲突作物仍被写进正式入试登记册（trial_entries 增行）。
修后断言：同事务直打回（HTTP 400），正式入试登记册一行不增，并留下作物不一致审计痕。
"""
from __future__ import annotations

import sqlite3


def _season(client, auth, code: str = "SQ-2025A") -> dict:
    items = client.get("/api/trials/seasons", headers=auth).json()["items"]
    return next(s for s in items if s["code"] == code)


def _variety(client, auth, code: str) -> dict:
    items = client.get("/api/trials/varieties", headers=auth).json()["items"]
    return next(v for v in items if v["code"] == code)


def _entry_rows(season_id: int, variety_id: int) -> list[sqlite3.Row]:
    import db as dbmod

    with dbmod.connect() as conn:
        return conn.execute(
            "SELECT * FROM trial_entries WHERE season_id=? AND variety_id=?",
            (season_id, variety_id),
        ).fetchall()


def test_conflicting_crop_entry_hard_rejected(client, auth):
    """甲路径：品种作物码与试验季不一致 → 同事务打回，登记册零增。"""
    season = _season(client, auth, "SQ-2025A")   # 水稻季
    maize = _variety(client, auth, "VN-YM-07")   # 玉米品种
    assert maize["crop"] != season["crop"]

    before = client.get(f"/api/trials/seasons/{season['id']}/entries", headers=auth)
    before_n = len(before.json()["items"])

    r = client.post(
        "/api/trials/entries",
        headers=auth,
        json={"season_id": season["id"], "variety_id": maize["id"], "entry_role": "candidate"},
    )

    # 门卫必须恒假地拒绝，而不是恒真地放行
    assert r.status_code == 400, r.text
    assert "作物" in r.text

    after = client.get(f"/api/trials/seasons/{season['id']}/entries", headers=auth)
    assert len(after.json()["items"]) == before_n
    assert _entry_rows(season["id"], maize["id"]) == []


def test_conflict_audit_and_success_double_write_are_separated(client, auth):
    """双写核对：冲突作物留打回痕；一致作物才增登记行。"""
    import db as dbmod

    season = _season(client, auth, "SQ-2025A")
    maize = _variety(client, auth, "VN-YM-07")
    # 用未入本的稻种做成功对照
    with dbmod.connect() as conn:
        cur = conn.execute(
            "INSERT INTO varieties(code,name,crop,breeder) VALUES ('VN-RY-99','回填稻','水稻','测试')"
        )
        ok_variety_id = cur.lastrowid
        conn.commit()

    bad = client.post(
        "/api/trials/entries",
        headers=auth,
        json={"season_id": season["id"], "variety_id": maize["id"], "entry_role": "candidate"},
    )
    ok = client.post(
        "/api/trials/entries",
        headers=auth,
        json={"season_id": season["id"], "variety_id": ok_variety_id, "entry_role": "candidate"},
    )

    assert bad.status_code == 400
    assert ok.status_code == 200, ok.text
    assert _entry_rows(season["id"], maize["id"]) == []
    assert len(_entry_rows(season["id"], ok_variety_id)) == 1

    with dbmod.connect() as conn:
        bad_audit = conn.execute(
            "SELECT COUNT(*) c FROM audit_logs WHERE action LIKE '%作物%' AND detail_json LIKE ?",
            (f"%{maize['id']}%",),
        ).fetchone()["c"]
    assert bad_audit >= 1


def test_plot_write_mouth_rejects_cross_season_entry(client, auth):
    """小区入试写口：入试行与试验季不匹配时必须打回，不得恒真放行。"""
    import db as dbmod

    # 开两个水稻季，在 B 季正常入试一行
    a = client.post(
        "/api/trials/seasons",
        headers=auth,
        json={"code": "SQ-PLOT-A", "crop": "水稻", "region": "长江中游", "year": 2026},
    ).json()["id"]
    b = client.post(
        "/api/trials/seasons",
        headers=auth,
        json={"code": "SQ-PLOT-B", "crop": "水稻", "region": "长江中游", "year": 2026},
    ).json()["id"]
    with dbmod.connect() as conn:
        vid = conn.execute(
            "INSERT INTO varieties(code,name,crop,breeder) VALUES ('VN-PLOT-1','布设稻','水稻','测试')"
        ).lastrowid
        conn.commit()
    entry = client.post(
        "/api/trials/entries",
        headers=auth,
        json={"season_id": b, "variety_id": vid, "entry_role": "candidate"},
    )
    assert entry.status_code == 200, entry.text
    b_entry_id = entry.json()["id"]

    # 用 B 季的入试行去布设 A 季小区：门卫必须打回，小区表零增
    r = client.post(
        "/api/plots",
        headers=auth,
        json={
            "season_id": a,
            "entry_id": b_entry_id,
            "plot_code": "PA-01",
            "replicate_no": 1,
            "plot_role": "candidate",
            "area_m2": 20.0,
        },
    )
    assert r.status_code == 400, r.text
    with dbmod.connect() as conn:
        n = conn.execute("SELECT COUNT(*) c FROM field_plots WHERE season_id=?", (a,)).fetchone()["c"]
    assert n == 0
