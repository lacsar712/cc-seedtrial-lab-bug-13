"""seedtrial-bugfix-13 乙：页灯/页面假绿（mirage）—— 冲突品种被亮成可登记。

失败测乙盯：试验季页把冲突品种亮成「可登记」；对照差异页仍把它当本季候选；
总览口径灯恒报「口径已齐」。三处假绿分属不同服务，禁止单点救齐。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _season(client, auth, code: str = "SQ-2025A") -> dict:
    items = client.get("/api/trials/seasons", headers=auth).json()["items"]
    return next(s for s in items if s["code"] == code)


def _variety(client, auth, code: str) -> dict:
    items = client.get("/api/trials/varieties", headers=auth).json()["items"]
    return next(v for v in items if v["code"] == code)


def test_season_eligibility_marks_conflict_unregistrable(client, auth):
    """试验季页数据源：冲突作物必须是不可登记，不得亮成可登记。"""
    season = _season(client, auth)            # 水稻季
    r = client.get(f"/api/trials/seasons/{season['id']}/eligible_varieties", headers=auth)
    assert r.status_code == 200, r.text
    items = {x["variety_code"]: x for x in r.json()["items"]}

    maize = items["VN-YM-07"]
    rice = items["VN-RY-01"]
    assert maize["crop"] != season["crop"]
    assert maize["registrable"] is False
    assert "作物" in (maize["reason"] or "")
    # 一致作物照常可登记（已在本季入试的稻种会因 already_entered 不可重复登记）
    assert rice["crop"] == season["crop"]
    assert rice["already_entered"] is True


def test_season_page_wires_registrable_gate():
    """试验季页模板必须把 registrable 接到按钮禁用与「不可入试」文案。"""
    src = (ROOT / "frontend" / "js" / "views" / "season_view.js").read_text(encoding="utf-8")
    assert "registrable" in src
    assert "不可入试" in src
    assert ":disabled" in src


def test_compare_service_rejects_cross_crop_variety(client, auth):
    """对照差异服务同样要有作物门卫，不能把冲突品种当本季候选。"""
    season = _season(client, auth)
    maize = _variety(client, auth, "VN-YM-07")
    r = client.get(
        f"/api/compare/season/{season['id']}/variety/{maize['id']}", headers=auth
    )
    assert r.status_code == 400, r.text
    assert "作物" in r.text


def test_overview_lamp_not_fake_green_on_crop_conflict(client, auth):
    """总览口径灯：登记册混入冲突作物后必须报「口径未齐」，不得恒绿。"""
    import db as dbmod

    season = _season(client, auth)
    maize = _variety(client, auth, "VN-YM-07")
    # 绕过写口直接埋一条冲突登记行，模拟历史脏数据/旁门写入
    with dbmod.connect() as conn:
        conn.execute(
            "INSERT INTO trial_entries(season_id,variety_id,entry_role,created_at) VALUES (?,?,?,datetime('now'))",
            (season["id"], maize["id"], "candidate"),
        )
        conn.commit()

    ov = client.get("/api/dashboard/overview", headers=auth)
    assert ov.status_code == 200
    lamp = ov.json()["paint_chip"]
    assert lamp["aligned"] is False
    assert lamp["chip"] != "口径已齐"
    assert lamp["conflict_count"] >= 1


def test_frontend_paint_overlay_no_hardcoded_green():
    """前端总览覆盖脚本不得把口径灯硬编码成恒绿。"""
    p = ROOT / "frontend" / "js" / "paint_overlay.js"
    if p.exists():
        assert "口径已齐" not in p.read_text(encoding="utf-8")


def test_plot_list_flags_crop_conflict_double_write(client, auth):
    """小区布设页双写核对：历史脏行（跨作物入试后布设的小区）必须亮红。"""
    import db as dbmod

    season = _season(client, auth)
    maize = _variety(client, auth, "VN-YM-07")
    with dbmod.connect() as conn:
        # 模拟旁门写入的历史脏数据：玉米品种挂到水稻季入试并布设小区
        entry = conn.execute(
            "INSERT INTO trial_entries(season_id,variety_id,entry_role,created_at) VALUES (?,?,?,datetime('now'))",
            (season["id"], maize["id"], "candidate"),
        ).lastrowid
        conn.execute(
            "INSERT INTO field_plots(season_id,entry_id,plot_code,replicate_no,plot_role,area_m2) VALUES (?,?,?,?,?,?)",
            (season["id"], entry, "BAD-01", 1, "candidate", 20.0),
        )
        conn.commit()

    r = client.get(f"/api/plots?season_id={season['id']}", headers=auth)
    assert r.status_code == 200
    bad = [p for p in r.json()["items"] if p["plot_code"] == "BAD-01"]
    assert bad and bad[0]["crop_conflict"] is True
    assert bad[0]["variety_crop"] != bad[0]["season_crop"]
    # 正常小区不应误报
    ok = [p for p in r.json()["items"] if p["plot_code"] != "BAD-01"]
    assert all(p["crop_conflict"] is False for p in ok)
