"""Moderated, free community meetings with private voluntary RSVPs.

The service never discloses a participant roster, addresses from user records,
direct contact information, attendance history or online meeting credentials.
"""
from datetime import datetime, timedelta, timezone
from typing import Literal
import re

from fastapi import Depends, HTTPException, Query, Request
from pydantic import Field, StrictBool, field_validator, model_validator

from .community import (
    CommunityModel, PAGE_SIZE, _active_account,
    _is_published, _key, _lock_actors, _now, _public_text,
)
from .community_feed import _private

Category = Literal["walk", "culture", "books", "learning", "volunteer", "hobby", "other"]
MeetingFormat = Literal["offline", "online"]
MOSCOW = timezone(timedelta(hours=3))
FIELDS = ("title", "description", "category", "format", "city", "venue", "capacity")


class MeetingContent(CommunityModel):
    title: str = Field(min_length=5, max_length=100)
    description: str = Field(min_length=20, max_length=1800)
    category: Category
    format: MeetingFormat
    city: str = Field(default="", max_length=80)
    venue: str = Field(default="", max_length=160)
    start_local: str = Field(min_length=16, max_length=16)
    capacity: int = Field(default=10, ge=2, le=50)

    _safe_text = field_validator("title", "description", "city", "venue")(_public_text)

    @field_validator("start_local")
    @classmethod
    def validate_date(cls, value):
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}", value):
            raise ValueError("Укажите дату и время по Москве")
        try:
            datetime.fromisoformat(value)
        except ValueError as exc:
            raise ValueError("Некорректная дата встречи") from exc
        return value

    @model_validator(mode="after")
    def check_place(self):
        if self.format == "offline" and (not self.city or not self.venue):
            raise ValueError("Для очной встречи укажите город и общедоступное место")
        if self.format == "online" and (self.city or self.venue):
            raise ValueError("Для онлайн-встречи очистите город и место")
        return self

    def start_utc(self):
        return datetime.fromisoformat(self.start_local).replace(tzinfo=MOSCOW).astimezone(
            timezone.utc
        ).isoformat(timespec="microseconds")


class CreateMeeting(MeetingContent):
    client_key: str = Field(min_length=16, max_length=64, pattern=r"^[a-zA-Z0-9-]+$")


class MeetingVersion(CommunityModel):
    expected_version: int = Field(ge=1)


class EditMeeting(MeetingContent):
    expected_version: int = Field(ge=1)


class SubmitMeeting(MeetingVersion):
    publish_consent: StrictBool
    safety_confirmed: StrictBool


class ReviewMeeting(MeetingVersion):
    decision: Literal["approve", "reject", "hide"]
    reason: str = Field(default="", max_length=500)


class JoinMeeting(CommunityModel):
    join_consent: StrictBool
    expected_version: int = Field(ge=1)


class ReportMeeting(CommunityModel):
    reason: Literal["spam", "fraud", "harassment", "personal_data", "other"]
    details: str = Field(default="", max_length=900)


# One visibility predicate serves the catalogue and the private Today summary.
# The summary can check whether an owner's future RSVP became unavailable, but
# never projects that row's content. Both ownership and visibility precede LIMIT.
_VISIBLE_SQL = """
WITH viewer AS (SELECT CAST(? AS INTEGER) AS owner),
meeting_visibility AS (
SELECT m.*,p.public_id,p.public_name,
  CASE WHEN p.status='published' AND p.consent_at IS NOT NULL
      AND p.consent_content_version=p.content_version
      AND p.reviewed_content_version=p.content_version
      AND u.role='candidate' AND COALESCE(ac.status,'active')='active'
      AND NOT EXISTS (
          SELECT 1 FROM privacy_rights_requests pr
          WHERE pr.user_id=p.user_id
            AND pr.kind IN ('deletion','stop_processing')
            AND pr.status IN ('received','in_review','completed')
      )
      AND m.status='published' AND m.consent_at IS NOT NULL
      AND NOT EXISTS (
          SELECT 1 FROM community_connections c
          WHERE c.status='blocked' AND
          ((c.sender_id=v.owner AND c.recipient_id=m.organizer_id) OR
           (c.recipient_id=v.owner AND c.sender_id=m.organizer_id))
      )
    THEN 1 ELSE 0 END AS visible
FROM community_meetings m
    LEFT JOIN community_profiles p ON p.user_id=m.organizer_id
    LEFT JOIN users u ON u.id=p.user_id
    LEFT JOIN account_controls ac ON ac.user_id=p.user_id
CROSS JOIN viewer v
WHERE m.starts_at>?
  AND (?=0 OR EXISTS (
      SELECT 1 FROM community_meeting_rsvps r
      WHERE r.meeting_id=m.id AND r.user_id=v.owner
  ))
)
SELECT * FROM meeting_visibility m
WHERE m.visible=?
  AND (?='' OR m.id=?)
  AND (?='' OR m.category=?)
  AND (?='' OR m.format=?)
  AND (?='' OR unicode_fold(m.city)=?)
  AND (?='' OR instr(unicode_fold(m.title),?)>0 OR instr(unicode_fold(m.description),?)>0)
ORDER BY m.starts_at,m.id LIMIT ? OFFSET ?
"""

# Restrictions affect visibility and new actions, but do not delete an RSVP.
# Reserve its seat until withdrawal/disposal actually removes the row so that
# restoring an account or changing a restriction cannot overbook the meeting.
_COUNT_SQL = "SELECT COUNT(*) FROM community_meeting_rsvps WHERE meeting_id=?"


def _future(starts_at):
    value = datetime.fromisoformat(starts_at)
    now = datetime.now(timezone.utc)
    if not now < value <= now + timedelta(days=180):
        raise HTTPException(422, "Выберите будущее время встречи в пределах 180 дней")


def _row(db, meeting_id):
    row = db.execute("SELECT * FROM community_meetings WHERE id=?", (meeting_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Встреча недоступна")
    return row


def _owned(db, meeting_id, owner):
    row = _row(db, meeting_id)
    if int(row["organizer_id"]) != owner:
        raise HTTPException(404, "Встреча недоступна")
    return row


def _version(row, expected):
    if row["version"] != expected:
        raise HTTPException(409, "Встреча изменилась. Обновите список перед действием")


def _meeting_rows(db, owner, *, meeting_id="", category="", fmt="", city="", q="",
                  page=1, joined_only=False, available=True, limit=PAGE_SIZE + 1,
                  now=None):
    return db.execute(_VISIBLE_SQL, (
        owner, now if now is not None else _now(), int(joined_only), int(available),
        meeting_id, meeting_id, category, category, fmt, fmt,
        city, city, q, q, q, limit, (page - 1) * PAGE_SIZE,
    )).fetchall()


def _visible(db, owner, *, meeting_id="", category="", fmt="", city="", q="", page=1):
    return _meeting_rows(db, owner, meeting_id=meeting_id, category=category,
                         fmt=fmt, city=city, q=q, page=page)


def today_meetings(db, owner):
    """Bounded private view of existing RSVPs; reading does not change them."""
    limit, now = 3, _now()
    visible = _meeting_rows(db, owner, joined_only=True, limit=limit + 1, now=now)
    unavailable = _meeting_rows(db, owner, joined_only=True, available=False,
                                limit=1, now=now)
    return {
        "entries": [{key: row[key] for key in ("id", "title", "starts_at", "format", "city")}
                    for row in visible[:limit]],
        "has_more": len(visible) > limit,
        "has_unavailable": bool(unavailable),
    }


def _member(db, meeting_id, owner):
    return db.execute(
        "SELECT 1 FROM community_meeting_rsvps WHERE meeting_id=? AND user_id=?",
        (meeting_id, owner),
    ).fetchone() is not None


def _count(db, meeting_id):
    return int(db.execute(_COUNT_SQL, (meeting_id,)).fetchone()[0])


def _card(db, row, owner, *, private=False):
    item = {key: row[key] for key in (*FIELDS, "id", "status", "version", "starts_at")}
    item["start_local"] = datetime.fromisoformat(row["starts_at"]).astimezone(MOSCOW).strftime("%Y-%m-%dT%H:%M")
    item["past"] = row["starts_at"] <= _now()
    item["own"] = int(row["organizer_id"]) == owner
    if private:
        item.update(moderation_reason=row["moderation_reason"], consent_at=row["consent_at"])
        if item["own"]:
            item["places_left"] = max(0, int(row["capacity"]) - _count(db, row["id"]))
    else:
        item.update(organizer={"public_id": row["public_id"], "public_name": row["public_name"]},
                    joined=_member(db, row["id"], owner),
                    places_left=max(0, int(row["capacity"]) - _count(db, row["id"])))
    return item


def _done(db, payload):
    db.commit()
    return _private(payload)


def install_meeting_routes(app, community_user, throttle, get_connection, allowed, record_security_event):
    def actor(request, user):
        if request.headers.get("X-Community-Actor") != str(user["id"]):
            raise HTTPException(409, "Аккаунт изменился. Обновите страницу")

    def personal(request, user):
        allowed(user, "candidate")
        actor(request, user)

    def active(user, db):
        if not _active_account(db, user["id"]):
            raise HTTPException(403, "Действия в сообществе приостановлены")

    def organizer(user, db):
        active(user, db)
        if not _is_published(db, user["id"]):
            raise HTTPException(403, "Сначала представьтесь сообществу и дождитесь одобрения профиля")

    def visible_one(db, owner, meeting_id):
        rows = _visible(db, owner, meeting_id=meeting_id)
        if not rows:
            raise HTTPException(404, "Встреча недоступна или уже прошла")
        return rows[0]

    @app.get("/api/community/meetings")
    def listing(request: Request, view: Literal["catalog", "mine", "joined"] = "catalog",
                category: Category | None = None, format: MeetingFormat | None = None,
                city: str = Query(default="", max_length=80), q: str = Query(default="", max_length=100),
                page: int = Query(default=1, ge=1, le=10000),
                user: dict = Depends(community_user), db=Depends(get_connection)):
        personal(request, user)
        owner = user["id"]
        is_active = _active_account(db, owner)
        if view == "catalog":
            active(user, db)
            rows = _visible(db, owner, category=category or "", fmt=format or "",
                            city=city.strip().casefold(), q=q.strip().casefold(), page=page)
            entries = [_card(db, row, owner) for row in rows[:PAGE_SIZE]]
        elif view == "mine":
            rows = db.execute(
                """SELECT * FROM community_meetings WHERE organizer_id=?
                   ORDER BY updated_at DESC,id LIMIT ? OFFSET ?""",
                (owner, PAGE_SIZE + 1, (page - 1) * PAGE_SIZE),
            ).fetchall()
            entries = [_card(db, row, owner, private=True) for row in rows[:PAGE_SIZE]]
        else:
            rows = db.execute(
                """SELECT r.meeting_id,m.status FROM community_meeting_rsvps r
                   JOIN community_meetings m ON m.id=r.meeting_id WHERE r.user_id=?
                   ORDER BY r.created_at DESC,r.meeting_id LIMIT ? OFFSET ?""",
                (owner, PAGE_SIZE + 1, (page - 1) * PAGE_SIZE),
            ).fetchall()
            entries = []
            for row in rows[:PAGE_SIZE]:
                visible = _visible(db, owner, meeting_id=row["meeting_id"]) if is_active else []
                entries.append(_card(db, visible[0], owner) if visible else {
                    "id": row["meeting_id"], "unavailable": True, "joined": True,
                    "status": "cancelled" if row["status"] == "cancelled" else "unavailable",
                })
        return _private({"entries": entries, "page": page, "has_more": len(rows) > PAGE_SIZE,
                         "can_create": is_active and _is_published(db, owner), "active": is_active})

    @app.post("/api/community/meetings")
    def create(data: CreateMeeting, request: Request,
               user: dict = Depends(community_user), db=Depends(get_connection)):
        personal(request, user)
        owner = user["id"]
        _lock_actors(db, owner)
        organizer(user, db)
        previous = db.execute(
            "SELECT * FROM community_meetings WHERE organizer_id=? AND client_key=?",
            (owner, data.client_key),
        ).fetchone()
        if previous is not None:
            return _done(db, {"meeting": _card(db, previous, owner, private=True)})
        _future(data.start_utc())
        throttle(db, owner, "community-meeting-create", 8, 86400)
        meeting_id, now = _key(), _now()
        db.execute(
            """INSERT INTO community_meetings(id,organizer_id,client_key,title,description,category,
               format,city,venue,capacity,starts_at,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (meeting_id, owner, data.client_key, *(getattr(data, key) for key in FIELDS),
             data.start_utc(), now, now),
        )
        return _done(db, {"meeting": _card(db, _row(db, meeting_id), owner, private=True)})

    @app.put("/api/community/meetings/{meeting_id}")
    def edit(meeting_id: str, data: EditMeeting, request: Request,
             user: dict = Depends(community_user), db=Depends(get_connection)):
        personal(request, user)
        owner = user["id"]
        _lock_actors(db, owner)
        organizer(user, db)
        row = _owned(db, meeting_id, owner)
        _version(row, data.expected_version)
        if row["status"] not in {"draft", "rejected"}:
            raise HTTPException(409, "Изменять можно только черновик или отклонённую встречу")
        _future(data.start_utc())
        db.execute(
            """UPDATE community_meetings SET title=?,description=?,category=?,format=?,city=?,venue=?,
               capacity=?,starts_at=?,status='draft',consent_at=NULL,moderation_reason='',
               version=version+1,updated_at=? WHERE id=?""",
            (*(getattr(data, key) for key in FIELDS), data.start_utc(), _now(), meeting_id),
        )
        return _done(db, {"meeting": _card(db, _row(db, meeting_id), owner, private=True)})

    @app.post("/api/community/meetings/{meeting_id}/submit")
    def submit(meeting_id: str, data: SubmitMeeting, request: Request,
               user: dict = Depends(community_user), db=Depends(get_connection)):
        personal(request, user)
        owner = user["id"]
        _lock_actors(db, owner)
        organizer(user, db)
        row = _owned(db, meeting_id, owner)
        _version(row, data.expected_version)
        if row["status"] not in {"draft", "rejected"}:
            raise HTTPException(409, "Встреча уже отправлена или закрыта")
        if not data.publish_consent or not data.safety_confirmed:
            raise HTTPException(422, "Подтвердите размещение и правила безопасности")
        _future(row["starts_at"])
        db.execute(
            """UPDATE community_meetings SET status='pending',consent_at=?,moderation_reason='',
               version=version+1,updated_at=? WHERE id=?""", (_now(), _now(), meeting_id),
        )
        return _done(db, {"meeting": _card(db, _row(db, meeting_id), owner, private=True)})

    @app.post("/api/community/meetings/{meeting_id}/cancel")
    def cancel(meeting_id: str, data: MeetingVersion, request: Request,
               user: dict = Depends(community_user), db=Depends(get_connection)):
        personal(request, user)
        owner = user["id"]
        _lock_actors(db, owner)
        row = _owned(db, meeting_id, owner)
        _version(row, data.expected_version)
        if row["status"] == "cancelled":
            raise HTTPException(409, "Встреча уже отменена")
        db.execute(
            """UPDATE community_meetings SET status='cancelled',consent_at=NULL,
               version=version+1,updated_at=? WHERE id=?""", (_now(), meeting_id),
        )
        return _done(db, {"meeting": _card(db, _row(db, meeting_id), owner, private=True)})

    @app.put("/api/community/meetings/{meeting_id}/rsvp")
    def join(meeting_id: str, data: JoinMeeting, request: Request,
             user: dict = Depends(community_user), db=Depends(get_connection)):
        personal(request, user)
        owner = user["id"]
        active(user, db)
        row = visible_one(db, owner, meeting_id)
        host = int(row["organizer_id"])
        _lock_actors(db, owner, host)
        active(user, db)
        row = visible_one(db, owner, meeting_id)
        _version(row, data.expected_version)
        if owner == host:
            raise HTTPException(422, "Вы организатор этой встречи")
        if not data.join_consent:
            raise HTTPException(422, "Подтвердите добровольную запись")
        if not _member(db, meeting_id, owner):
            if _count(db, meeting_id) >= int(row["capacity"]):
                raise HTTPException(409, "Свободных мест больше нет")
            throttle(db, owner, "community-meeting-join", 30, 86400)
            db.execute(
                """INSERT INTO community_meeting_rsvps(meeting_id,user_id,created_at)
                   VALUES(?,?,?) ON CONFLICT(meeting_id,user_id) DO NOTHING""",
                (meeting_id, owner, _now()),
            )
        return _done(db, {"meeting": _card(db, row, owner)})

    @app.delete("/api/community/meetings/{meeting_id}/rsvp")
    def leave(meeting_id: str, request: Request,
              user: dict = Depends(community_user), db=Depends(get_connection)):
        personal(request, user)
        owner = user["id"]
        # Leaving remains possible even when processing is restricted or a
        # meeting is cancelled. Do not reveal whether someone else's ID exists.
        row = db.execute(
            """SELECT m.organizer_id FROM community_meeting_rsvps r
               JOIN community_meetings m ON m.id=r.meeting_id
               WHERE r.meeting_id=? AND r.user_id=?""", (meeting_id, owner),
        ).fetchone()
        _lock_actors(db, owner, *([int(row["organizer_id"])] if row else []))
        db.execute("DELETE FROM community_meeting_rsvps WHERE meeting_id=? AND user_id=?", (meeting_id, owner))
        return _done(db, {"joined": False})

    @app.post("/api/community/meetings/{meeting_id}/report")
    def report(meeting_id: str, data: ReportMeeting, request: Request,
               user: dict = Depends(community_user), db=Depends(get_connection)):
        personal(request, user)
        owner = user["id"]
        active(user, db)
        row = visible_one(db, owner, meeting_id)
        _lock_actors(db, owner, int(row["organizer_id"]))
        active(user, db)
        row = visible_one(db, owner, meeting_id)
        if int(row["organizer_id"]) == owner:
            raise HTTPException(422, "Свою встречу можно отменить")
        target = "meeting:" + meeting_id
        existing = db.execute(
            "SELECT id,status FROM community_reports WHERE reporter_id=? AND target_key=?", (owner, target),
        ).fetchone()
        if existing:
            return _done(db, {"report": dict(existing)})
        throttle(db, owner, "community-reports", 10, 86400)
        report_id = _key()
        db.execute(
            """INSERT INTO community_reports(id,reporter_id,public_id,target_key,reason,details,created_at)
               VALUES(?,?,?,?,?,?,?)""",
            (report_id, owner, row["public_id"], target, data.reason,
             "Встреча " + meeting_id + ": " + data.details, _now()),
        )
        return _done(db, {"report": {"id": report_id, "status": "new"}})

    @app.get("/api/admin/community/meetings")
    def moderation(request: Request, status: Literal["pending", "published", "rejected", "hidden", "cancelled"] = "pending",
                   page: int = Query(default=1, ge=1, le=10000),
                   user: dict = Depends(community_user), db=Depends(get_connection)):
        allowed(user, "admin")
        actor(request, user)
        rows = db.execute(
            """SELECT m.*,p.public_id,p.public_name FROM community_meetings m
               LEFT JOIN community_profiles p ON p.user_id=m.organizer_id
               WHERE m.status=? ORDER BY m.updated_at DESC,m.id LIMIT ? OFFSET ?""",
            (status, PAGE_SIZE + 1, (page - 1) * PAGE_SIZE),
        ).fetchall()
        entries = []
        for row in rows[:PAGE_SIZE]:
            item = _card(db, row, user["id"], private=True)
            item["organizer"] = {"public_id": row["public_id"], "public_name": row["public_name"]}
            entries.append(item)
        return _private({"entries": entries, "page": page, "has_more": len(rows) > PAGE_SIZE})

    @app.patch("/api/admin/community/meetings/{meeting_id}")
    def review(meeting_id: str, data: ReviewMeeting, request: Request,
               user: dict = Depends(community_user), db=Depends(get_connection)):
        allowed(user, "admin")
        actor(request, user)
        row = _row(db, meeting_id)
        _lock_actors(db, int(row["organizer_id"]), user["id"])
        row = _row(db, meeting_id)
        _version(row, data.expected_version)
        expected = "published" if data.decision == "hide" else "pending"
        if row["status"] != expected:
            raise HTTPException(409, "Статус встречи изменился")
        if data.decision == "approve":
            _future(row["starts_at"])
            if not row["consent_at"] or not _is_published(db, int(row["organizer_id"])):
                raise HTTPException(409, "Профиль организатора или согласие недоступны")
        status = {"approve": "published", "reject": "rejected", "hide": "hidden"}[data.decision]
        db.execute(
            """UPDATE community_meetings SET status=?,moderation_reason=?,
               version=version+1,updated_at=? WHERE id=?""",
            (status, data.reason, _now(), meeting_id),
        )
        record_security_event(db, user["id"], "community_meeting_reviewed", "meeting=" + meeting_id + " status=" + status)
        return _done(db, {"meeting": _card(db, _row(db, meeting_id), user["id"], private=True)})
