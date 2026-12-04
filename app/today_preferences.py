"""Voluntary private daily interests, separate from hiring and public profiles."""
from __future__ import annotations

import json
from typing import Literal

from fastapi import Depends, HTTPException, Request
from pydantic import Field, field_validator

from .community import CommunityModel, _active_account, _committed, _key, _lock_actors, _now
from .community_feed import _private

GOALS = ("work", "income", "learning", "mentoring", "communication", "interests")
Goal = Literal["work", "income", "learning", "mentoring", "communication", "interests"]
URL = "/api/community/today/preferences"


class TodayPreferencesInput(CommunityModel):
    goals: list[Goal] = Field(max_length=len(GOALS))
    expected_revision: str | None = Field(min_length=1, max_length=64)

    @field_validator("goals")
    @classmethod
    def canonical_goals(cls, values):
        if len(set(values)) != len(values):
            raise ValueError("Каждый интерес можно выбрать только один раз")
        return [goal for goal in GOALS if goal in values]


def _settings(db, owner):
    row = db.execute(
        "SELECT goals_json,revision,updated_at FROM community_today_preferences WHERE user_id=?",
        (owner,),
    ).fetchone()
    if row is None:
        return {"goals": [], "revision": None, "updated_at": None}
    stored = json.loads(row["goals_json"])
    return {"goals": [goal for goal in GOALS if goal in stored],
            "revision": row["revision"], "updated_at": row["updated_at"]}


def install_today_preferences(app, community_user, throttle, get_connection, allowed):
    def check(user, db, request):
        allowed(user, "candidate")
        if request.headers.get("X-Community-Actor") != str(user["id"]):
            raise HTTPException(409, "Обновите кабинет: аккаунт не подтверждён")
        if not _active_account(db, user["id"]):
            raise HTTPException(403, "Настройки интересов временно недоступны")
        return user["id"]

    @app.get(URL)
    def read_preferences(request: Request, user: dict = Depends(community_user), db=Depends(get_connection)):
        owner = check(user, db, request)
        return _private({"settings": _settings(db, owner)})

    @app.put(URL)
    def write_preferences(data: TodayPreferencesInput, request: Request,
                          user: dict = Depends(community_user), db=Depends(get_connection)):
        owner = check(user, db, request)
        _lock_actors(db, owner)
        check(user, db, request)
        current = _settings(db, owner)
        if current["revision"] != data.expected_revision:
            raise HTTPException(409, "Интересы изменились в другой вкладке. Обновите кабинет")
        if current["goals"] == data.goals:
            return _private(_committed(db, {"settings": current}))
        throttle(db, owner, "today-preferences", 30, 3600)
        if not data.goals:
            db.execute("DELETE FROM community_today_preferences WHERE user_id=?", (owner,))
        else:
            db.execute(
                """INSERT INTO community_today_preferences(user_id,goals_json,revision,updated_at)
                   VALUES(?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET goals_json=excluded.goals_json,
                   revision=excluded.revision,updated_at=excluded.updated_at""",
                (owner, json.dumps(data.goals, separators=(",", ":")), _key(), _now()),
            )
        return _private(_committed(db, {"settings": _settings(db, owner)}))
