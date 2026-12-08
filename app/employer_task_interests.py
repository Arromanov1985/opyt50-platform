"""Revision-bound, private proposals for employer tasks.

A proposal is not an application for employment or a completed project. Both
parties explicitly agree to discussion; an existing unrelated request is never
accepted here and a terminated connection is never reopened.
"""
from __future__ import annotations

from typing import Literal

from fastapi import Depends, HTTPException, Query, Request
from pydantic import Field, StrictBool, field_validator

from .community import (
    CommunityModel, _active_account, _committed, _counterpart, _is_published,
    _key, _lock_actors, _now, _public_text,
)
from .community_feed import _private
from .employer_task_reviews import CATALOG, _card, _visible_cards

URL = "/api/community/task-interests"
PAGE_SIZE = 12
STATUS = Literal["pending", "accepted", "declined", "cancelled"]
TERMINAL_CONNECTIONS = frozenset({"declined", "cancelled", "blocked"})


class InterestCreate(CommunityModel):
    expected_version: int = Field(ge=1)
    expected_review_version: int = Field(ge=1)
    note: str = Field(default="", max_length=500)
    discussion_consent: StrictBool = False
    _safe = field_validator("note")(_public_text)


class InterestVersion(CommunityModel):
    expected_version: int = Field(ge=1)


class InterestDecision(InterestVersion):
    decision: Literal["accept", "decline"]
    discussion_consent: StrictBool = False


def _actor(request, user):
    if request.headers.get("X-Community-Actor") != str(user["id"]):
        raise HTTPException(409, "Обновите страницу: аккаунт не подтверждён")


def _pair(db, candidate_id, employer_id):
    low, high = sorted((candidate_id, employer_id))
    return db.execute(
        "SELECT * FROM community_connections WHERE pair_low=? AND pair_high=?",
        (low, high),
    ).fetchone()


def _owned(db, interest_id, user_id):
    row = db.execute(
        """SELECT i.*,t.employer_id FROM community_employer_task_interests i
           JOIN community_employer_tasks t ON t.id=i.task_id
           WHERE i.id=? AND (i.candidate_id=? OR t.employer_id=?)""",
        (interest_id, user_id, user_id),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "Предложение недоступно")
    return row


def _current_card(db, row):
    if not _is_published(db, int(row["candidate_id"])):
        return None
    card = _visible_cards(db, task_id=row["task_id"], status="approved",
                          candidate_id=int(row["candidate_id"])).fetchone()
    if (card is None or card["task_version"] != row["task_version"]
            or card["review_version"] != row["review_version"]):
        return None
    return card


def interest_dto(db, row, viewer_id):
    """Keep own history while redacting unavailable third-party content."""
    outgoing = int(row["candidate_id"]) == viewer_id
    own_active = _active_account(db, viewer_id)
    card = _current_card(db, row)
    available = card is not None
    connection = _pair(db, int(row["candidate_id"]), int(row["employer_id"]))
    pair_open = connection is None or connection["status"] not in TERMINAL_CONNECTIONS
    counterpart_id = int(row["employer_id"] if outgoing else row["candidate_id"])
    counterpart = (_counterpart(db, counterpart_id) if available else
                   {"public_name": "Участник недоступен", "headline": "", "public_id": None,
                    "role": "employer" if outgoing else "candidate"})
    linked = (connection is not None and row["connection_id"] == connection["id"]
              and available and own_active and connection["status"] in {"pending", "accepted"})
    result = {key: row[key] for key in (
        "id", "task_id", "task_version", "review_version", "version", "status",
        "created_at", "updated_at",
    )}
    result.update(
        note=row["note"] if outgoing or available else "",
        direction="outgoing" if outgoing else "incoming",
        task=_card(card) if available else None,
        counterpart=counterpart, available=available,
        can_respond=bool(not outgoing and row["status"] == "pending" and available
                         and own_active and pair_open),
        can_decline=bool(not outgoing and row["status"] == "pending" and own_active),
        can_cancel=bool(outgoing and row["status"] in {"pending", "accepted"}),
        connection_id=connection["id"] if linked else None,
        connection_status=connection["status"] if linked else None,
        can_message=bool(linked and row["status"] == "accepted" and connection["status"] == "accepted"),
    )
    return result


def catalog_interest(db, card, candidate_id):
    row = db.execute(
        """SELECT i.*,t.employer_id FROM community_employer_task_interests i
           JOIN community_employer_tasks t ON t.id=i.task_id
           WHERE i.task_id=? AND i.candidate_id=? AND i.task_version=? AND i.review_version=?""",
        (card["id"], candidate_id, card["task_version"], card["review_version"]),
    ).fetchone()
    return interest_dto(db, row, candidate_id) if row is not None else None


def install_task_interest_routes(app, community_user, throttle, get_connection, allowed, audit):
    def finish(db, row, user_id, event):
        audit(db, user_id, event, f"interest={row['id']};task={row['task_id']};revision={row['task_version']}")
        return _private(_committed(db, {"interest": interest_dto(db, row, user_id)}))

    @app.get(URL)
    def history(request: Request, status: STATUS | None = None,
                page: int = Query(1, ge=1, le=10000),
                task: str = Query("", max_length=64),
                user: dict = Depends(community_user), db=Depends(get_connection)):
        if user["role"] not in {"candidate", "employer"}:
            raise HTTPException(403, "Раздел доступен специалистам и работодателям")
        _actor(request, user)
        # Ownership, requested state and task filters precede pagination. Each
        # authorized history row survives, with unavailable content redacted.
        rows = db.execute(
            """SELECT i.*,t.employer_id FROM community_employer_task_interests i
               JOIN community_employer_tasks t ON t.id=i.task_id
               WHERE (i.candidate_id=? OR t.employer_id=?)
                 AND (?='' OR i.status=?) AND (?='' OR i.task_id=?)
               ORDER BY i.updated_at DESC,i.id DESC LIMIT ? OFFSET ?""",
            (user["id"], user["id"], status or "", status or "", task, task,
             PAGE_SIZE + 1, (page - 1) * PAGE_SIZE),
        ).fetchall()
        return _private({"interests": [interest_dto(db, row, user["id"]) for row in rows[:PAGE_SIZE]],
                         "page": page, "has_more": len(rows) > PAGE_SIZE, "page_size": PAGE_SIZE})

    @app.post(CATALOG + "/{task_id}/interest")
    def propose(task_id: str, data: InterestCreate, request: Request,
                user: dict = Depends(community_user), db=Depends(get_connection)):
        allowed(user, "candidate")
        _actor(request, user)
        initial = db.execute("SELECT employer_id FROM community_employer_tasks WHERE id=?",
                             (task_id,)).fetchone()
        if initial is None:
            raise HTTPException(404, "Задача недоступна")
        candidate, employer = user["id"], int(initial["employer_id"])
        _lock_actors(db, candidate, employer)
        if not _active_account(db, candidate) or not _is_published(db, candidate):
            raise HTTPException(403, "Сначала опубликуйте профессиональный профиль после проверки")
        card = _visible_cards(db, task_id=task_id, status="approved", candidate_id=candidate).fetchone()
        if card is None:
            raise HTTPException(404, "Задача больше недоступна")
        if (card["task_version"] != data.expected_version
                or card["review_version"] != data.expected_review_version):
            raise HTTPException(409, "Условия задачи изменились. Прочитайте текущую редакцию")
        if not data.discussion_consent:
            raise HTTPException(422, "Подтвердите согласие на обсуждение этой задачи с компанией")
        connection = _pair(db, candidate, employer)
        if connection is not None and connection["status"] in TERMINAL_CONNECTIONS:
            raise HTTPException(409, "Знакомство с этой компанией завершено. Новый запрос недоступен")
        existing = db.execute(
            """SELECT id FROM community_employer_task_interests WHERE task_id=? AND candidate_id=?
               AND task_version=? AND review_version=?""",
            (task_id, candidate, data.expected_version, data.expected_review_version),
        ).fetchone()
        if existing is not None:
            row = _owned(db, existing["id"], candidate)
            if row["status"] in {"pending", "accepted"} and row["note"] == data.note:
                return _private(_committed(db, {"interest": interest_dto(db, row, candidate)}))
            raise HTTPException(409, "Предложение по этой редакции уже сохранено. Проверьте историю")
        throttle(db, candidate, "task-interest-create", 20, 86400)
        identity, now = _key(), _now()
        db.execute(
            """INSERT INTO community_employer_task_interests
               (id,task_id,candidate_id,task_version,review_version,note,discussion_consent_at,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (identity, task_id, candidate, data.expected_version, data.expected_review_version,
             data.note, now, now, now),
        )
        return finish(db, _owned(db, identity, candidate), candidate, "task_interest_created")

    @app.post(URL + "/{interest_id}/respond")
    def respond(interest_id: str, data: InterestDecision, request: Request,
                user: dict = Depends(community_user), db=Depends(get_connection)):
        allowed(user, "employer")
        _actor(request, user)
        initial = _owned(db, interest_id, user["id"])
        if int(initial["employer_id"]) != user["id"]:
            raise HTTPException(404, "Предложение недоступно")
        candidate, employer = int(initial["candidate_id"]), user["id"]
        _lock_actors(db, candidate, employer)
        row = _owned(db, interest_id, employer)
        target = "accepted" if data.decision == "accept" else "declined"
        if target == "accepted" and not data.discussion_consent:
            raise HTTPException(422, "Подтвердите согласие на обсуждение задачи со специалистом")
        if row["status"] == target and row["version"] in {data.expected_version, data.expected_version + 1}:
            return _private(_committed(db, {"interest": interest_dto(db, row, employer)}))
        if row["status"] != "pending" or row["version"] != data.expected_version:
            raise HTTPException(409, "Предложение уже изменилось. Обновите список")
        if not _active_account(db, employer):
            raise HTTPException(409, "Действие временно ограничено")
        connection_id, consent_at, connection = None, None, None
        if target == "accepted":
            if _current_card(db, row) is None:
                raise HTTPException(409, "Условия задачи или доступ участника изменились. Обновите список")
            connection = _pair(db, candidate, employer)
            if connection is not None and connection["status"] in TERMINAL_CONNECTIONS:
                raise HTTPException(409, "Знакомство уже завершено. Возобновление недоступно")
        # A denied rate-limit check commits its counter. Run it before every
        # business write so it can never commit an orphan accepted connection.
        throttle(db, employer, "task-interest-response", 60, 3600)
        if target == "accepted":
            consent_at = _now()
            if connection is None:
                low, high = sorted((candidate, employer))
                connection_id = _key()
                db.execute(
                    """INSERT INTO community_connections
                       (id,sender_id,recipient_id,pair_low,pair_high,purpose,note,status,created_at,updated_at)
                       VALUES(?,?,?,?,?,'projects',?,'accepted',?,?)""",
                    (connection_id, candidate, employer, low, high, "Согласовано обсуждение проектной задачи.",
                     consent_at, consent_at),
                )
            else:
                # Both an accepted relationship and an unrelated pending one
                # are preserved as-is. The ordinary recipient alone decides a
                # pending request through the existing explicit consent UI.
                connection_id = connection["id"]
        db.execute(
            """UPDATE community_employer_task_interests SET status=?,version=version+1,
               employer_consent_at=?,connection_id=?,updated_at=? WHERE id=? AND version=? AND status='pending'""",
            (target, consent_at, connection_id, _now(), interest_id, data.expected_version),
        )
        return finish(db, _owned(db, interest_id, employer), employer, "task_interest_" + target)

    @app.post(URL + "/{interest_id}/cancel")
    def cancel(interest_id: str, data: InterestVersion, request: Request,
               user: dict = Depends(community_user), db=Depends(get_connection)):
        allowed(user, "candidate")
        _actor(request, user)
        initial = _owned(db, interest_id, user["id"])
        if int(initial["candidate_id"]) != user["id"]:
            raise HTTPException(404, "Предложение недоступно")
        _lock_actors(db, user["id"], int(initial["employer_id"]))
        row = _owned(db, interest_id, user["id"])
        if row["status"] == "cancelled" and row["version"] in {data.expected_version, data.expected_version + 1}:
            return _private(_committed(db, {"interest": interest_dto(db, row, user["id"])}))
        if row["status"] not in {"pending", "accepted"} or row["version"] != data.expected_version:
            raise HTTPException(409, "Предложение уже изменилось. Обновите список")
        throttle(db, user["id"], "task-interest-cancel", 60, 3600)
        db.execute(
            """UPDATE community_employer_task_interests SET status='cancelled',version=version+1,
               updated_at=? WHERE id=? AND version=? AND status IN ('pending','accepted')""",
            (_now(), interest_id, data.expected_version),
        )
        # A relationship may cover several tasks and separate mutual consents.
        # Withdrawing this proposal must not silently cancel that relationship.
        return finish(db, _owned(db, interest_id, user["id"]), user["id"], "task_interest_cancelled")
