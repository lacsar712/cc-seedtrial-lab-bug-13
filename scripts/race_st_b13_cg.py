"""并发双请求脚本 race_st_b13_cg。

P6 压迫目标 > 110：在外部占住「作物入试互斥」后，120 路并发请求同时尝试登记不同稻种。
修后不变量：成功 0、登记册 0 行、争用痕 120 条。
用法：python3 scripts/race_st_b13_cg.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

TMP = tempfile.mkdtemp(prefix="seedtrial_race_")
os.environ["SEEDTRIAL_DB"] = str(Path(TMP) / "race.db")
os.environ["SEEDTRIAL_STATIC"] = str(ROOT / "frontend")

from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
import db as dbmod  # noqa: E402
from auth import issue_token  # noqa: E402

ATTEMPTS = 120
KEY = "作物入试互斥"


def main() -> int:
    dbmod.init_db(force=True)
    with TestClient(appmod.app) as client:
        login = client.post(
            "/api/auth/login", json={"username": "dispatcher", "password": "seedtrial"}
        )
        assert login.status_code == 200, login.text
        dispatcher = login.json()["token"]
        auth = {"Authorization": f"Bearer {dispatcher}"}

        season = client.post(
            "/api/trials/seasons",
            headers=auth,
            json={"code": "SQ-RACE-SCRIPT", "crop": "水稻", "region": "长江中游", "year": 2026},
        )
        assert season.status_code == 200, season.text
        season_id = season.json()["id"]

        with dbmod.connect() as conn:
            vids = []
            for i in range(ATTEMPTS):
                cur = conn.execute(
                    "INSERT INTO varieties(code,name,crop,breeder) VALUES (?,?,?,?)",
                    (f"SCR-R-{i:04d}", f"脚本稻{i:04d}", "水稻", "race"),
                )
                vids.append(cur.lastrowid)
            conn.commit()

        holder = client.post("/api/locks/acquire", headers=auth, json={"lock_key": KEY, "ttl_seconds": 300})
        assert holder.status_code == 200, holder.text

        tokens = [issue_token(f"session_{i}", "dispatcher") for i in range(ATTEMPTS)]

        def fire(pair):
            tok, vid = pair
            try:
                return client.post(
                    "/api/trials/entries",
                    headers={"Authorization": f"Bearer {tok}"},
                    json={"season_id": season_id, "variety_id": vid, "entry_role": "candidate"},
                ).status_code
            except Exception as e:  # 并发放大下不应再有裸异常
                return f"ERR:{type(e).__name__}"

        with ThreadPoolExecutor(max_workers=8) as pool:
            statuses = list(pool.map(fire, zip(tokens, vids)))

        with dbmod.connect() as conn:
            rows = conn.execute(
                "SELECT COUNT(*) c FROM trial_entries WHERE season_id=?", (season_id,)
            ).fetchone()["c"]
            traces = conn.execute(
                "SELECT COUNT(*) c FROM audit_logs WHERE action='入试争用失败'"
            ).fetchone()["c"]

    ok = sum(1 for s in statuses if s == 200)
    print(f"attempts={ATTEMPTS} ok={ok} rows={rows} traces={traces} statuses={sorted(set(map(str, statuses)))}")
    if ATTEMPTS <= 110:
        print("P6 pressure target must be >110")
        return 2
    if ok != 0 or rows != 0 or traces != ATTEMPTS:
        print("RACE INVARIANT BROKEN")
        return 1
    print("RACE INVARIANT OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
