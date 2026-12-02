"""试验季与品种入试。

入试落库边界（择甲，禁双轨）：作物码比对失败即同事务打回，正式入试登记册一行不增；
入试口以「作物入试互斥」占位键串行化并发写，落败会话只记争用痕，不得登记。
"""
from __future__ import annotations

import sqlite3
import time

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from auth import AuthHeader, require_dispatcher, require_user
from db import connect, now_iso, write_audit
from models import season_label
from policies import entry_mutex_key, require_crop_match

router = APIRouter(tags=["trial"])


class SeasonIn(BaseModel):
    code: str = Field(min_length=4, max_length=32)
    crop: str
    region: str
    year: int = Field(ge=2000, le=2100)


class EntryIn(BaseModel):
    season_id: int
    variety_id: int
    entry_role: str = "candidate"


@router.get("/api/trials/seasons")
def list_seasons(authorization: AuthHeader):
    require_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            """SELECT ts.*,
                      (SELECT COUNT(*) FROM trial_entries te WHERE te.season_id=ts.id) AS entry_count,
                      (SELECT COUNT(*) FROM field_plots fp WHERE fp.season_id=ts.id) AS plot_count
               FROM trial_seasons ts ORDER BY ts.year DESC, ts.id DESC"""
        ).fetchall()
    items = []
    for r in rows:
        d = dict(r)
        d["label"] = season_label(d["year"], d["crop"], d["region"])
        items.append(d)
    return {"items": items}


@router.post("/api/trials/seasons")
def create_season(body: SeasonIn, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    with connect() as conn:
        if conn.execute("SELECT id FROM trial_seasons WHERE code=?", (body.code,)).fetchone():
            raise HTTPException(409, "试验季编号已存在")
        cur = conn.execute(
            """INSERT INTO trial_seasons(code,crop,region,year,status,created_at)
               VALUES (?,?,?,?,?,?)""",
            (body.code, body.crop, body.region, body.year, "open", now_iso()),
        )
        write_audit(conn, user, "开试验季", body.code, {"crop": body.crop})
        conn.commit()
    return {"id": cur.lastrowid, "code": body.code}


@router.get("/api/trials/varieties")
def list_varieties(authorization: AuthHeader, crop: str | None = None):
    require_user(authorization)
    with connect() as conn:
        if crop:
            rows = conn.execute("SELECT * FROM varieties WHERE crop=? ORDER BY id", (crop,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM varieties ORDER BY crop, id").fetchall()
    return {"items": [dict(r) for r in rows]}


@router.get("/api/trials/seasons/{season_id}/eligible_varieties")
def eligible_varieties(season_id: int, authorization: AuthHeader):
    """试验季页的数据源：逐品种给出是否可登记，冲突作物一律不可登记。

    门卫口径与入试写口同源（crop 比对 + 是否已入试 + 关季），前端不得自造可登记态。
    """
    require_user(authorization)
    with connect() as conn:
        season = conn.execute("SELECT * FROM trial_seasons WHERE id=?", (season_id,)).fetchone()
        if not season:
            raise HTTPException(404, "试验季不存在")
        varieties = conn.execute("SELECT * FROM varieties ORDER BY crop, code").fetchall()
        entered = {
            r["variety_id"]
            for r in conn.execute(
                "SELECT variety_id FROM trial_entries WHERE season_id=?", (season_id,)
            ).fetchall()
        }
    items = []
    for v in varieties:
        if v["crop"] != season["crop"]:
            registrable, reason = False, f"作物不一致：{v['crop']} ≠ 试验季{season['crop']}"
        elif season["status"] != "open":
            registrable, reason = False, "试验季非开放态"
        elif v["id"] in entered:
            registrable, reason = False, "已在本季入试"
        else:
            registrable, reason = True, ""
        items.append(
            {
                "variety_id": v["id"],
                "variety_code": v["code"],
                "variety_name": v["name"],
                "crop": v["crop"],
                "season_crop": season["crop"],
                "already_entered": v["id"] in entered,
                "registrable": registrable,
                "reason": reason,
            }
        )
    return {"season_id": season_id, "season_crop": season["crop"], "items": items}


def _acquire_entry_mutex(conn, actor: str) -> bool:
    """原子抢占位键；仅在空闲或过期时可抢，同持有者可续。

    用条件 UPSERT 让「读-判断-写」落在同一条语句里；rowcount=0 即代表争用落败。
    """
    cur = conn.execute(
        """INSERT INTO row_locks(lock_key,holder,acquired_at,ttl_seconds)
           VALUES (?,?,?,?)
           ON CONFLICT(lock_key) DO UPDATE SET holder=excluded.holder,
             acquired_at=excluded.acquired_at, ttl_seconds=excluded.ttl_seconds
           WHERE row_locks.holder=excluded.holder
              OR (julianday('now')-julianday(row_locks.acquired_at))*86400 > row_locks.ttl_seconds""",
        (entry_mutex_key(), actor, now_iso(), 300),
    )
    return cur.rowcount == 1


def _begin_immediate(conn, tries: int = 60) -> None:
    """开写事务；并发下 SQLITE_BUSY 立即返回（不等 busy_timeout），此处显式退避重试。"""
    for i in range(tries):
        try:
            conn.execute("BEGIN IMMEDIATE")
            return
        except sqlite3.OperationalError as e:
            if "locked" not in str(e).lower() and "busy" not in str(e).lower():
                raise
            time.sleep(min(0.02 * (i + 1), 0.25))
    conn.execute("BEGIN IMMEDIATE")


@router.post("/api/trials/entries")
def add_entry(body: EntryIn, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    with connect() as conn:
        # 入试口整段串行化：抢锁、作物门卫、落行在同一事务边界内，
        # 并发会话退避等写锁，旁门无绕路。落败方只留争用痕。
        _begin_immediate(conn)
        try:
            if not _acquire_entry_mutex(conn, user):
                holder = conn.execute(
                    "SELECT holder FROM row_locks WHERE lock_key=?", (entry_mutex_key(),)
                ).fetchone()
                write_audit(
                    conn,
                    user,
                    "入试争用失败",
                    f"season:{body.season_id}",
                    {
                        "variety_id": body.variety_id,
                        "lock_key": entry_mutex_key(),
                        "holder": holder["holder"] if holder else None,
                    },
                )
                conn.commit()
                raise HTTPException(409, "作物入试互斥被他人持有，禁止登记")

            season = conn.execute("SELECT * FROM trial_seasons WHERE id=?", (body.season_id,)).fetchone()
            if not season:
                raise HTTPException(404, "试验季不存在")
            if season["status"] != "open":
                raise HTTPException(409, "试验季已关闭，禁止入试")
            variety = conn.execute("SELECT * FROM varieties WHERE id=?", (body.variety_id,)).fetchone()
            if not variety:
                raise HTTPException(404, "品种不存在")

            # 甲路径：作物不一致同事务打回，登记册零增，仅留打回痕。
            if variety["crop"] != season["crop"]:
                write_audit(
                    conn,
                    user,
                    "作物不一致打回",
                    f"season:{body.season_id}",
                    {
                        "variety_id": body.variety_id,
                        "variety_crop": variety["crop"],
                        "season_crop": season["crop"],
                    },
                )
                conn.commit()
                require_crop_match(season["crop"], variety["crop"])

            try:
                cur = conn.execute(
                    """INSERT INTO trial_entries(season_id,variety_id,entry_role,created_at)
                       VALUES (?,?,?,?)""",
                    (body.season_id, body.variety_id, body.entry_role, now_iso()),
                )
            except Exception as e:
                conn.rollback()
                raise HTTPException(409, "该品种已在本季入试") from e
            write_audit(conn, user, "品种入试", f"season:{body.season_id}", {"variety_id": body.variety_id})
            conn.commit()
        except HTTPException:
            raise
        except Exception:
            conn.rollback()
            raise
    return {"id": cur.lastrowid}


@router.get("/api/trials/seasons/{season_id}/entries")
def list_entries(season_id: int, authorization: AuthHeader):
    require_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            """SELECT te.*, v.code AS variety_code, v.name AS variety_name, v.breeder
               FROM trial_entries te JOIN varieties v ON v.id=te.variety_id
               WHERE te.season_id=? ORDER BY te.id""",
            (season_id,),
        ).fetchall()
    return {"items": [dict(r) for r in rows]}


@router.post("/api/trials/seasons/{season_id}/close")
def close_season(season_id: int, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    with connect() as conn:
        row = conn.execute("SELECT * FROM trial_seasons WHERE id=?", (season_id,)).fetchone()
        if not row:
            raise HTTPException(404, "试验季不存在")
        if row["status"] == "closed":
            raise HTTPException(409, "试验季已关闭")
        conn.execute("UPDATE trial_seasons SET status='closed' WHERE id=?", (season_id,))
        write_audit(conn, user, "关闭试验季", row["code"], {})
        conn.commit()
    return {"id": season_id, "status": "closed"}
