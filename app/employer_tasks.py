"""Employer task briefs. Review and catalogue are installed separately."""
from __future__ import annotations

from typing import Literal
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import Field, field_validator, model_validator

from .community import (
    CommunityModel, _active_account, _check_version, _committed,
    _key, _lock_actors, _now, _public_text,
)
from .community_feed import _private
from .community_pages import _asset

TASK_LIMIT = 30
URL = "/api/community/employer-tasks"
CONTENT_FIELDS = ("title", "skills", "problem", "expected_result", "meeting_format",
                  "commitment", "city", "terms")
OWN_FIELDS = ("id", *CONTENT_FIELDS, "state", "version", "created_at", "updated_at")


class TaskContent(CommunityModel):
    title: str = Field(min_length=3, max_length=140)
    skills: str = Field(min_length=3, max_length=400)
    problem: str = Field(min_length=10, max_length=2000)
    expected_result: str = Field(min_length=10, max_length=1200)
    meeting_format: Literal["online", "offline", "hybrid"]
    commitment: Literal["one_off", "regular", "flexible"]
    city: str = Field(default="", max_length=80)
    terms: str = Field(default="", max_length=400)

    _safe = field_validator("title", "skills", "problem", "expected_result", "city", "terms")(_public_text)

    @model_validator(mode="after")
    def location(self):
        if self.meeting_format != "online" and not self.city:
            raise ValueError("Для личных и смешанных встреч укажите город")
        return self


class TaskCreate(TaskContent):
    client_key: UUID


class TaskEdit(TaskContent):
    expected_version: int = Field(ge=1)


class TaskState(CommunityModel):
    expected_version: int = Field(ge=1)
    state: Literal["draft", "archived"]


def _dto(row):
    return {field: row[field] for field in OWN_FIELDS}


def _owned(db, employer_id, task_id):
    row = db.execute(
        "SELECT * FROM community_employer_tasks WHERE employer_id=? AND id=?",
        (employer_id, task_id),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "Черновик задачи недоступен")
    return row


def _has_company(db, employer_id):
    row = db.execute("SELECT company_name FROM employer_profiles WHERE user_id=?",
                     (employer_id,)).fetchone()
    return bool(row and str(row["company_name"] or "").strip())


def _page() -> HTMLResponse:
    # A static shell is safe for guests: no account or draft values in HTML.
    markup = f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex, nofollow"><title>Мои проектные задачи | СТАЖНО</title>
<link rel="stylesheet" href="{_asset('community.css')}">
<link rel="stylesheet" href="{_asset('employer-tasks.css')}">
<script src="{_asset('employer-tasks.js')}" defer></script></head><body>
<a class="skip-link" href="#task-main">К основному содержанию</a>
<header class="community-header"><div class="wrap header-row"><a class="brand" href="/" aria-label="СТАЖНО — на главную"><img src="/static/brand-symbol.svg" width="32" height="32" alt=""><span class="brand-word">стажно<span class="brand-dot">.</span>ру</span></a>
<nav aria-label="Основное меню"><a href="/#dashboard">Мой кабинет</a><a href="/community/projects">Проекты</a><a href="/community/task-catalog">Задачи компаний</a><a href="/community">Сообщество</a></nav>
<div class="header-actions"><button type="button" id="task-reading-mode" class="text-button" aria-pressed="false">Аа Крупный текст</button></div></div></header>
<main id="task-main" class="wrap task-main"><div class="section-heading"><div><span class="eyebrow">БИРЖА ПРОФЕССИОНАЛЬНОГО ОПЫТА</span><h1>Мои проектные задачи</h1><p>Опишите конкретный результат, для которого компании нужен опыт специалиста.</p></div></div>
<section class="panel task-intro"><h2>Подготовка задачи</h2><p>Сохранённый черновик виден только вашей компании. Отправка на проверку требует отдельного согласия. Только одобренная редакция доступна участникам с опубликованным профессиональным профилем. Изменение текста или архивирование снимает её с показа. Отклики и платежи пока не подключены.</p><p class="help">В тестовом режиме используйте вымышленные данные. Не добавляйте телефоны, ссылки, личные данные и коммерческие тайны.</p></section>
<p id="task-status" role="status" aria-live="polite">Проверяем аккаунт…</p><div id="task-access"></div><div id="task-workspace" hidden></div>
<noscript><p>Для работы с приватными черновиками включите JavaScript.</p></noscript></main>
<footer class="community-footer wrap"><p><strong>СТАЖНО.</strong> Ваш опыт работает на вас.</p><a href="/#dashboard">Вернуться в кабинет</a></footer></body></html>"""
    return HTMLResponse(markup, headers={"Cache-Control": "no-store", "Pragma": "no-cache",
                                         "X-Robots-Tag": "noindex, nofollow"})


def install_employer_task_routes(app, community_user, throttle, get_connection, allowed, record_security_event):
    from .employer_task_reviews import install_task_review_routes, owner_reviews, company_name
    def editable(user, db, request):
        allowed(user, "employer")
        owner = user["id"]
        # Unlike older optional actor headers, new writes require the exact
        # actor loaded by the editor. Cookies alone cannot move a draft into
        # a different employer's account from a stale tab.
        if request.headers.get("X-Community-Actor") != str(owner):
            raise HTTPException(409, "Обновите страницу: не подтверждён аккаунт редактора")
        _lock_actors(db, owner)
        if not _active_account(db, owner):
            raise HTTPException(409, "Редактирование временно ограничено")
        if not _has_company(db, owner):
            raise HTTPException(409, "Сначала заполните профиль компании")
        return owner

    @app.get("/community/employer-tasks", include_in_schema=False)
    def page():
        return _page()

    @app.get(URL)
    def mine(user: dict = Depends(community_user), db=Depends(get_connection)):
        allowed(user, "employer")
        owner = user["id"]
        rows = db.execute(
            """SELECT * FROM community_employer_tasks WHERE employer_id=?
               ORDER BY updated_at DESC,id DESC LIMIT ?""", (owner, TASK_LIMIT),
        ).fetchall()
        company = _has_company(db, owner)
        return _private({"tasks": [_dto(row) for row in rows],
                         "reviews": owner_reviews(db, owner), "company_name": company_name(db, owner),
                         "can_edit": company and _active_account(db, owner),
                         "has_company": company, "limit": TASK_LIMIT})

    @app.post(URL)
    def create(data: TaskCreate, request: Request, user: dict = Depends(community_user),
               db=Depends(get_connection)):
        owner = editable(user, db, request)
        existing = db.execute(
            "SELECT * FROM community_employer_tasks WHERE employer_id=? AND client_key=?",
            (owner, str(data.client_key)),
        ).fetchone()
        if existing is not None:
            if existing["state"] != "draft" or any(existing[field] != getattr(data, field)
                                                   for field in CONTENT_FIELDS):
                raise HTTPException(409, "Эта задача уже сохранена или изменена. Обновите список.")
            return _private(_committed(db, {"task": _dto(existing)}))
        count = db.execute("SELECT COUNT(*) FROM community_employer_tasks WHERE employer_id=?",
                           (owner,)).fetchone()[0]
        if count >= TASK_LIMIT:
            raise HTTPException(409, "Достигнут лимит задач, включая архив. Используйте имеющиеся записи.")
        throttle(db, owner, "employer-task-create", 20, 3600)
        task_id, now = _key(), _now()
        db.execute(
            """INSERT INTO community_employer_tasks
               (id,employer_id,client_key,title,skills,problem,expected_result,meeting_format,
                commitment,city,terms,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (task_id, owner, str(data.client_key), *(getattr(data, field) for field in CONTENT_FIELDS), now, now),
        )
        return _private(_committed(db, {"task": _dto(_owned(db, owner, task_id))}))

    @app.put(URL + "/{task_id}")
    def edit(task_id: str, data: TaskEdit, request: Request, user: dict = Depends(community_user),
             db=Depends(get_connection)):
        owner = editable(user, db, request)
        row = _owned(db, owner, task_id)
        if row["state"] != "draft":
            raise HTTPException(409, "Сначала восстановите черновик из архива")
        if all(row[field] == getattr(data, field) for field in CONTENT_FIELDS):
            return _private(_committed(db, {"task": _dto(row)}))
        _check_version(row, data.expected_version)
        throttle(db, owner, "employer-task-edit", 60, 3600)
        db.execute(
            """UPDATE community_employer_tasks SET title=?,skills=?,problem=?,expected_result=?,
               meeting_format=?,commitment=?,city=?,terms=?,version=version+1,updated_at=?
               WHERE employer_id=? AND id=? AND version=? AND state='draft'""",
            (*(getattr(data, field) for field in CONTENT_FIELDS), _now(), owner, task_id, data.expected_version),
        )
        return _private(_committed(db, {"task": _dto(_owned(db, owner, task_id))}))

    @app.put(URL + "/{task_id}/state")
    def change_state(task_id: str, data: TaskState, request: Request,
                     user: dict = Depends(community_user), db=Depends(get_connection)):
        owner = editable(user, db, request)
        row = _owned(db, owner, task_id)
        if row["state"] == data.state:
            return _private(_committed(db, {"task": _dto(row)}))
        _check_version(row, data.expected_version)
        throttle(db, owner, "employer-task-state", 60, 3600)
        db.execute(
            """UPDATE community_employer_tasks SET state=?,version=version+1,updated_at=?
               WHERE employer_id=? AND id=? AND version=?""",
            (data.state, _now(), owner, task_id, data.expected_version),
        )
        return _private(_committed(db, {"task": _dto(_owned(db, owner, task_id))}))

    install_task_review_routes(app, community_user, throttle, get_connection, allowed,
                               record_security_event, editable)
    from .employer_task_interests import install_task_interest_routes
    install_task_interest_routes(app, community_user, throttle, get_connection, allowed,
                                 record_security_event)
