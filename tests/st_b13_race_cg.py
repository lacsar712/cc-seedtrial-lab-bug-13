"""seedtrial-bugfix-13 争用：占位键「作物入试互斥」。

失败测：两路抢同一入试占位键时，缺持锁仍双成（both 200、登记册两行）必须红。
修后：未持「作物入试互斥」的会话只记入试争用痕（入试争用失败），冲突/争用作物禁登记。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from auth import issue_token


def _login(client) -> str:
    r = client.post("/api/auth/login", json={"username": "dispatcher", "password": "seedtrial"})
    assert r.status_code == 200
    return r.json()["token"]


def _make_season(client, auth, code: str) -> int:
    r = client.post(
        "/api/trials/seasons",
        headers=auth,
        json={"code": code, "crop": "水稻", "region": "长江中游", "year": 2026},
    )
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _make_rice_varieties(n: int) -> list[int]:
    import db as dbmod

    ids: list[int] = []
    with dbmod.connect() as conn:
        for i in range(n):
            cur = conn.execute(
                "INSERT INTO varieties(code,name,crop,breeder) VALUES (?,?,?,?)",
                (f"RACE-R-{i:04d}", f"争用稻{i:04d}", "水稻", "race"),
            )
            ids.append(cur.lastrowid)
        conn.commit()
    return ids


def _acquire_holder(client, auth, key: str = "作物入试互斥") -> None:
    r = client.post("/api/locks/acquire", headers=auth, json={"lock_key": key, "ttl_seconds": 300})
    assert r.status_code == 200, r.text


def _entry(client, token: str, season_id: int, variety_id: int):
    return client.post(
        "/api/trials/entries",
        headers={"Authorization": f"Bearer {token}"},
        json={"season_id": season_id, "variety_id": variety_id, "entry_role": "candidate"},
    )


def _rows(season_id: int) -> int:
    import db as dbmod

    with dbmod.connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) c FROM trial_entries WHERE season_id=?", (season_id,)
        ).fetchone()["c"]


def test_two_way_contention_without_lock_would_double_succeed(client):
    """两路会话抢「作物入试互斥」：缺持锁仍双成须红；修后恰一路成功。"""
    dispatcher = _login(client)
    auth = {"Authorization": f"Bearer {dispatcher}"}
    season_id = _make_season(client, auth, "SQ-RACE-A")
    v1, v2 = _make_rice_varieties(2)

    token_b = issue_token("dispatcher_b", "dispatcher")
    token_c = issue_token("dispatcher_c", "dispatcher")

    # 外部先占住入试互斥键，B/C 两路都不是持有人
    _acquire_holder(client, auth)

    with ThreadPoolExecutor(max_workers=2) as pool:
        rb = pool.submit(_entry, client, token_b, season_id, v1)
        rc = pool.submit(_entry, client, token_c, season_id, v2)
        b, c = rb.result(), rc.result()

    codes = sorted([b.status_code, c.status_code])
    # 修后必须恰一路被拒（409），登记册最多一行；缺锁时双 200/双行 → 红
    assert codes == [409, 409], (b.status_code, b.text, c.status_code, c.text)
    assert _rows(season_id) == 0

    import db as dbmod

    with dbmod.connect() as conn:
        trace = conn.execute(
            "SELECT COUNT(*) c FROM audit_logs WHERE action='入试争用失败'"
        ).fetchone()["c"]
    assert trace == 2


def test_p6_pressure_over_110_attempts_all_blocked(client):
    """P6 压迫：>110 路争用尝试，未持锁者一律禁登记，登记册零增。"""
    dispatcher = _login(client)
    auth = {"Authorization": f"Bearer {dispatcher}"}
    season_id = _make_season(client, auth, "SQ-RACE-P6")

    attempts = 120
    assert attempts > 110
    variety_ids = _make_rice_varieties(attempts)
    token_b = issue_token("dispatcher_b", "dispatcher")
    _acquire_holder(client, auth)

    ok = 0
    rejected = 0
    for vid in variety_ids:
        r = _entry(client, token_b, season_id, vid)
        if r.status_code == 200:
            ok += 1
        elif r.status_code == 409:
            rejected += 1
    assert ok == 0
    assert rejected == attempts
    assert _rows(season_id) == 0

    # 持有人释放后，方可正常入试
    rel = client.post("/api/locks/release", headers=auth, json={"lock_key": "作物入试互斥"})
    assert rel.status_code == 200
    ok_after = _entry(client, dispatcher, season_id, variety_ids[0])
    assert ok_after.status_code == 200, ok_after.text
    assert _rows(season_id) == 1
