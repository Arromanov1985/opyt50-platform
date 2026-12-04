"""Date-scoped editorial recommendations, not an automatic publishing bypass."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from typing import Literal

from fastapi import Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import Field, field_validator

from .community import CommunityModel, _public_text
from .journal_cms import SLUG_PATTERN, now_iso

EDITORIAL_CALENDAR_DDL = (
    """CREATE TABLE IF NOT EXISTS editorial_calendar (
        day TEXT PRIMARY KEY,
        article_slug TEXT NOT NULL DEFAULT '',
        topic TEXT NOT NULL DEFAULT '',
        lesson_ref TEXT NOT NULL DEFAULT '',
        event_slug TEXT NOT NULL DEFAULT '',
        state TEXT NOT NULL DEFAULT 'draft' CHECK(state IN ('draft','approved')),
        revision INTEGER NOT NULL DEFAULT 1 CHECK(revision>=1),
        updated_at TEXT NOT NULL
    )""",
)
WINDOW_DAYS = 31
MOSCOW = timezone(timedelta(hours=3))


def today_moscow() -> date:
    return datetime.now(MOSCOW).date()


def _response(payload):
    return JSONResponse(payload, headers={
        "Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow",
    })


class CalendarVersion(CommunityModel):
    expected_revision: int = Field(ge=0)


class CalendarDraft(CalendarVersion):
    article_slug: str = Field(default="", max_length=90)
    topic: str = Field(default="", max_length=140)
    lesson_ref: str = Field(default="", max_length=201)
    event_slug: str = Field(default="", max_length=90)

    _safe_topic = field_validator("topic")(_public_text)

    @field_validator("article_slug", "event_slug")
    @classmethod
    def article_ref(cls, value):
        if value and not SLUG_PATTERN.fullmatch(value):
            raise ValueError("Выберите материал из журнала")
        return value

    @field_validator("lesson_ref")
    @classmethod
    def lesson_key(cls, value):
        if value:
            parts = value.split("/")
            if len(parts) != 2 or not all(SLUG_PATTERN.fullmatch(part) for part in parts):
                raise ValueError("Выберите опубликованный урок")
        return value


def _options(db):
    # Only editorial-owned published snapshots. A draft edit is never returned.
    articles, lessons, events = {}, {}, {}
    for row in db.execute(
        """SELECT slug,published_json FROM journal_entries
           WHERE status='published' AND published_json IS NOT NULL ORDER BY sort_order,slug"""
    ).fetchall():
        slug = row["slug"]
        item = json.loads(row["published_json"])
        if not SLUG_PATTERN.fullmatch(slug):
            continue
        card = {"slug": slug, "title": item["title"], "description": item["description"],
                "href": "/journal/" + slug}
        if item.get("content_type") == "event":
            try:
                event_day = date.fromisoformat(item.get("event_date") or "")
            except ValueError:
                continue
            events[slug] = {**card, "event_date": event_day.isoformat(),
                            "event_format": item.get("event_format") or "",
                            "organizer": item.get("source_name") or ""}
        else:
            articles[slug] = card
    for row in db.execute(
        """SELECT slug,published_json FROM academy_courses
           WHERE owner_id IS NULL AND published_json IS NOT NULL ORDER BY slug"""
    ).fetchall():
        course = json.loads(row["published_json"])
        slug = row["slug"]
        if not SLUG_PATTERN.fullmatch(slug):
            continue
        for lesson in course.get("lessons", []):
            lesson_slug = lesson["slug"]
            if not SLUG_PATTERN.fullmatch(lesson_slug):
                continue
            key = slug + "/" + lesson_slug
            lessons[key] = {"ref": key, "title": lesson["title"], "course": course["title"],
                            "minutes": lesson["minutes"], "href": "/academy/" + key}
    return articles, lessons, events


def _day(db, day):
    row = db.execute("SELECT * FROM editorial_calendar WHERE day=?", (day,)).fetchone()
    return dict(row) if row else {
        "day": day, "article_slug": "", "topic": "", "lesson_ref": "", "event_slug": "",
        "state": "draft", "revision": 0, "updated_at": None,
    }


def _resolved(row, options):
    articles, lessons, events = options
    event = events.get(row["event_slug"])
    return {
        "article": articles.get(row["article_slug"]),
        "topic": row["topic"] or None,
        "lesson": lessons.get(row["lesson_ref"]),
        "event": event if event and event["event_date"] >= row["day"] else None,
    }


def _validate_references(row, options, *, require_content=False):
    visible = _resolved(row, options)
    for field, key in (("article_slug", "article"), ("lesson_ref", "lesson"), ("event_slug", "event")):
        if row[field] and not visible[key]:
            raise HTTPException(422, "Материал недоступен или мероприятие уже прошло. Выберите другой вариант.")
    if require_content and not any(visible.values()):
        raise HTTPException(422, "Заполните хотя бы одну позицию календаря")


def _editable_day(day: date):
    start = today_moscow()
    if not start <= day < start + timedelta(days=WINDOW_DAYS):
        raise HTTPException(422, "Можно планировать сегодня и следующие 30 дней по московскому времени")
    return day.isoformat()


def install_editorial_calendar(app):
    from .main import BASE, active_user, allowed, get_connection
    from .release02 import record_security_event

    def editor(user):
        allowed(user, "admin")

    def writer(user, request):
        editor(user)
        if request.headers.get("X-Editorial-Actor") != str(user["id"]):
            raise HTTPException(409, "Аккаунт изменился. Обновите календарь.")

    def changed():
        raise HTTPException(409, "План изменён в другой вкладке. Ваши правки не сохранены. Обновите данные.")

    @app.get("/admin/editorial-calendar", include_in_schema=False)
    def page(user: dict = Depends(active_user)):
        editor(user)
        return FileResponse(BASE / "static" / "editorial-calendar.html", headers={
            "Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow",
        })

    @app.get("/api/admin/editorial-calendar")
    def calendar(user: dict = Depends(active_user), db=Depends(get_connection)):
        editor(user)
        start = today_moscow()
        end = start + timedelta(days=WINDOW_DAYS)
        stored = {row["day"]: dict(row) for row in db.execute(
            "SELECT * FROM editorial_calendar WHERE day>=? AND day<? ORDER BY day",
            (start.isoformat(), end.isoformat()),
        ).fetchall()}
        options = _options(db)
        days = []
        for offset in range(WINDOW_DAYS):
            key = (start + timedelta(days=offset)).isoformat()
            row = stored[key] if key in stored else {
                "day": key, "article_slug": "", "topic": "", "lesson_ref": "", "event_slug": "",
                "state": "draft", "revision": 0, "updated_at": None,
            }
            resolved = _resolved(row, options)
            unavailable = any(row[field] and not resolved[name] for field, name in (
                ("article_slug", "article"), ("lesson_ref", "lesson"), ("event_slug", "event"),
            ))
            days.append({**row, "unavailable": unavailable})
        return _response({"today": start.isoformat(), "timezone": "Europe/Moscow",
                          "days": days, "articles": list(options[0].values()),
                          "lessons": list(options[1].values()), "events": list(options[2].values())})

    @app.put("/api/admin/editorial-calendar/{day}")
    def save(day: date, data: CalendarDraft, request: Request,
             user: dict = Depends(active_user), db=Depends(get_connection)):
        writer(user, request)
        key = _editable_day(day)
        row = _day(db, key)
        if row["revision"] != data.expected_revision:
            changed()
        values = data.model_dump(exclude={"expected_revision"})
        _validate_references({**values, "day": key}, _options(db))
        params = (values["article_slug"], values["topic"], values["lesson_ref"], values["event_slug"])
        if data.expected_revision == 0:
            result = db.execute(
                """INSERT INTO editorial_calendar(day,article_slug,topic,lesson_ref,event_slug,state,revision,updated_at)
                   VALUES(?,?,?,?,?,'draft',1,?) ON CONFLICT(day) DO NOTHING""",
                (key, *params, now_iso()),
            )
        else:
            result = db.execute(
                """UPDATE editorial_calendar SET article_slug=?,topic=?,lesson_ref=?,event_slug=?,
                   state='draft',revision=revision+1,updated_at=? WHERE day=? AND revision=?""",
                (*params, now_iso(), key, data.expected_revision),
            )
        if result.rowcount != 1:
            changed()
        record_security_event(db, user["id"], "editorial_calendar_saved", "day=" + key)
        saved = _day(db, key)
        db.commit()
        return _response({"day": saved})

    @app.post("/api/admin/editorial-calendar/{day}/{action}")
    def decision(day: date, action: Literal["approve", "withdraw"], data: CalendarVersion,
                 request: Request, user: dict = Depends(active_user), db=Depends(get_connection)):
        writer(user, request)
        key = _editable_day(day)
        row = _day(db, key)
        expected = "draft" if action == "approve" else "approved"
        target = "approved" if action == "approve" else "draft"
        if row["revision"] < 1 or row["revision"] != data.expected_revision or row["state"] != expected:
            changed()
        if action == "approve":
            _validate_references(row, _options(db), require_content=True)
        result = db.execute(
            """UPDATE editorial_calendar SET state=?,revision=revision+1,updated_at=?
               WHERE day=? AND revision=? AND state=?""",
            (target, now_iso(), key, data.expected_revision, expected),
        )
        if result.rowcount != 1:
            changed()
        record_security_event(db, user["id"], "editorial_calendar_" + action, "day=" + key)
        saved = _day(db, key)
        db.commit()
        return _response({"day": saved})

    @app.get("/api/public/today/editorial", include_in_schema=False)
    def current(db=Depends(get_connection)):
        key = today_moscow().isoformat()
        row = _day(db, key)
        content = _resolved(row, _options(db)) if row["state"] == "approved" else {
            "article": None, "topic": None, "lesson": None, "event": None,
        }
        # The public endpoint accepts no date argument and never returns drafts,
        # future slots, approval metadata, user identifiers or internal records.
        return _response({"day": key, "timezone": "Europe/Moscow", **content})
