"""Explicit revision-bound review and authenticated read-only task catalogue.

No application, connection, payment or hiring routes. A changed draft or
company name is never disclosed under an older approval.
"""
from __future__ import annotations

from typing import Literal

from fastapi import Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import Field, StrictBool, field_validator

from .community import CommunityModel, _active_account, _check_version, _committed, _is_published, _lock_actors, _now, _public_text
from .community_feed import _private
from .community_pages import _asset
from .employer_tasks import CONTENT_FIELDS, URL, _owned, _dto

CATALOG = "/api/community/task-catalog"
REVIEWS = "/api/admin/community/employer-task-reviews"
PAGE_SIZE = 12
FORMAT = Literal["online", "offline", "hybrid"]
COMMITMENT = Literal["one_off", "regular", "flexible"]
REVIEW_FIELDS = ("task_id", "task_version", "version", "company_name", "status", "consent_at",
                 "updated_at", "reviewed_at", "reason")
# One fixed, parameterized statement for every reader. Keep revision, consent,
# account and privacy predicates shared between moderation and the catalogue.
VISIBLE_CARD_QUERY = """
SELECT t.id,t.title,t.skills,t.problem,t.expected_result,t.meeting_format,
       t.commitment,t.city,t.terms,r.company_name,r.task_version,
       r.version AS review_version,r.status,r.reviewed_at
FROM community_employer_task_reviews r
JOIN community_employer_tasks t ON t.id=r.task_id
JOIN users u ON u.id=t.employer_id AND u.role='employer'
JOIN employer_profiles e ON e.user_id=t.employer_id
LEFT JOIN account_controls ac ON ac.user_id=t.employer_id
WHERE t.state='draft' AND t.version=r.task_version
  AND e.company_name=r.company_name AND r.consent_at<>''
  AND COALESCE(ac.status,'active')='active'
  AND NOT EXISTS (SELECT 1 FROM privacy_rights_requests p
      WHERE p.user_id=t.employer_id AND p.kind IN ('deletion','stop_processing')
        AND p.status IN ('received','in_review','completed'))
  AND (?='' OR t.id=?)
  AND (?='' OR r.status=?)
  AND (?=0 OR (
      r.reviewed_at IS NOT NULL
      AND NOT EXISTS (SELECT 1 FROM community_connections c WHERE c.status='blocked' AND
          ((c.sender_id=? AND c.recipient_id=t.employer_id) OR
           (c.recipient_id=? AND c.sender_id=t.employer_id)))))
  AND (?='' OR instr(unicode_fold(t.title),?)>0 OR instr(unicode_fold(t.skills),?)>0
            OR instr(unicode_fold(t.problem),?)>0 OR instr(unicode_fold(t.expected_result),?)>0)
  AND (?='' OR unicode_fold(t.city)=?)
  AND (?='' OR t.meeting_format=?)
  AND (?='' OR t.commitment=?)
ORDER BY CASE WHEN ?=1 THEN r.reviewed_at END DESC,
         CASE WHEN ?=1 THEN t.id END DESC,
         r.updated_at,t.id
LIMIT ? OFFSET ?
"""
CARD_FIELDS = ("id", *CONTENT_FIELDS, "company_name", "task_version", "review_version", "status", "reviewed_at")


class ReviewVersion(CommunityModel):
    expected_version: int = Field(ge=1)
    expected_review_version: int = Field(ge=0)


class SubmitReview(ReviewVersion):
    company_name: str = Field(min_length=1, max_length=240)
    publish_consent: StrictBool = False


class ReviewDecision(ReviewVersion):
    decision: Literal["approve", "reject", "hide"]
    reason: str = Field(default="", max_length=500)
    _safe = field_validator("reason")(_public_text)


def company_name(db, owner):
    row = db.execute("SELECT company_name FROM employer_profiles WHERE user_id=?", (owner,)).fetchone()
    return str(row["company_name"] or "") if row else ""


def _review(db, task_id):
    return db.execute("SELECT * FROM community_employer_task_reviews WHERE task_id=?", (task_id,)).fetchone()


def _review_dto(row):
    return {key: row[key] for key in REVIEW_FIELDS}


def owner_reviews(db, owner):
    rows = db.execute("""SELECT r.* FROM community_employer_task_reviews r
                         JOIN community_employer_tasks t ON t.id=r.task_id WHERE t.employer_id=?""",
                      (owner,)).fetchall()
    return {row["task_id"]: _review_dto(row) for row in rows}


def _expect(row, expected):
    if (int(row["version"]) if row else 0) != expected:
        raise HTTPException(409, "Решение уже изменилось. Обновите список")


def _visible_cards(db, *, task_id="", status="", candidate_id=None, query="",
                   place="", fmt="", term="", limit=1, offset=0):
    candidate_mode = int(candidate_id is not None)
    actor = int(candidate_id) if candidate_mode else 0
    return db.execute(VISIBLE_CARD_QUERY, (
        task_id, task_id, status, status, candidate_mode, actor, actor,
        query, query, query, query, query, place, place, fmt, fmt, term, term,
        candidate_mode, candidate_mode, limit, offset))


def _current(db, task_id):
    return _visible_cards(db, task_id=task_id).fetchone()


def _card(row):
    return {key: row[key] for key in CARD_FIELDS}


def _market_page(moderation=False):
    title = "Модерация задач компаний" if moderation else "Задачи компаний"
    intro = ("Проверяйте точную редакцию, согласие автора, описание результата и отсутствие контактов. "
             "Одобрение не подтверждает надёжность компании или качество будущего проекта."
             if moderation else
             "Здесь показаны только одобренные текущие редакции задач компаний. Для просмотра нужен "
             "активный опубликованный профессиональный профиль. Предложите свой опыт и дождитесь решения компании. "
             "При взаимном согласии можно обсудить задачу внутри СТАЖНО; личные контакты не передаются автоматически.")
    return HTMLResponse(f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow">
<title>{title} | СТАЖНО</title><link rel="stylesheet" href="{_asset('community.css')}">
<link rel="stylesheet" href="{_asset('employer-tasks.css')}"><script defer src="{_asset('employer-task-market.js')}"></script>
</head><body data-task-market="{'moderation' if moderation else 'catalog'}">
<a class="skip-link" href="#market-main">К основному содержанию</a><header class="community-header"><div class="wrap header-row">
<a href="/" class="brand">стажно<span class="brand-dot">.</span>ру</a><nav aria-label="Навигация">
<a href="/community/projects">Проекты</a><a href="/community/profile">Мой профиль</a><a href="/community/task-interests">Предложения по задачам</a><a href="/#dashboard">Кабинет</a></nav>
<div class="header-actions"><button id="market-reading-mode" type="button" class="text-button" aria-pressed="false">Аа Крупный текст</button></div></div></header>
<main class="wrap task-main" id="market-main"><span class="eyebrow">БИРЖА ПРОФЕССИОНАЛЬНОГО ОПЫТА</span>
<h1>{title}</h1><p>{intro}</p><p class="help">Технический режим: используйте только учебные данные.</p>
<p id="market-status" role="status" aria-live="polite">Проверяем доступ…</p><section id="market-controls"></section>
<div id="market-list" aria-live="polite"></div><div id="market-pager" class="actions"></div>
<noscript>Для защищённого просмотра задач включите JavaScript.</noscript></main></body></html>""",
        headers={"Cache-Control":"no-store","Pragma":"no-cache","X-Robots-Tag":"noindex, nofollow"})


def _interests_page():
    # Only a shell: all account-bound records are loaded after actor checks.
    return HTMLResponse(f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow">
<title>Предложения по задачам | СТАЖНО</title>
<link rel="stylesheet" href="{_asset('community.css')}">
<link rel="stylesheet" href="{_asset('employer-tasks.css')}">
<script defer src="{_asset('employer-task-market.js')}"></script></head><body data-task-market="interests">
<a class="skip-link" href="#market-main">К основному содержанию</a>
<header class="community-header"><div class="wrap header-row"><a href="/" class="brand">стажно<span class="brand-dot">.</span>ру</a>
<nav aria-label="Навигация"><span id="market-role-links"></span><a href="/community/connections">Мои связи</a><a href="/#dashboard">Кабинет</a></nav>
<div class="header-actions"><button id="market-reading-mode" type="button" class="text-button" aria-pressed="false">Аа Крупный текст</button></div></div></header>
<main class="wrap task-main" id="market-main"><span class="eyebrow">БИРЖА ПРОФЕССИОНАЛЬНОГО ОПЫТА</span>
<h1 id="market-heading">Предложения по задачам</h1>
<p>Здесь видны ваши предложения, решения и следующий шаг. Взаимный интерес означает готовность обсудить задачу.</p>
<p class="help">Согласие на разговор не означает трудоустройство, выполнение проекта или оплату. Личные контакты из аккаунта остаются скрыты.</p>
<p id="market-status" role="status" aria-live="polite">Проверяем доступ…</p>
<section id="market-controls"></section><div id="market-list" aria-live="polite"></div><div id="market-pager" class="actions"></div>
<noscript>Для просмотра собственных предложений включите JavaScript.</noscript></main></body></html>""",
        headers={"Cache-Control": "no-store", "Pragma": "no-cache", "X-Robots-Tag": "noindex, nofollow"})


def install_task_review_routes(app, community_user, throttle, get_connection, allowed, audit, editable):
    def actor_guard(request, user):
        if request.headers.get("X-Community-Actor") != str(user["id"]):
            raise HTTPException(409, "Обновите страницу: аккаунт не подтверждён")

    def result(db, task, review, user_id, event):
        audit(db, user_id, event, f"task={task['id']};revision={review['task_version']};review={review['version']}")
        return _private(_committed(db, {"task":_dto(task), "review":_review_dto(review)}))

    @app.get("/community/task-catalog", include_in_schema=False)
    def catalog_page():
        return _market_page()

    @app.get("/community/employer-task-reviews", include_in_schema=False)
    def reviews_page():
        return _market_page(True)

    @app.get("/community/task-interests", include_in_schema=False)
    def interests_page():
        return _interests_page()

    @app.post(URL + "/{task_id}/publication")
    def submit(task_id: str, data: SubmitReview, request: Request,
               user: dict = Depends(community_user), db=Depends(get_connection)):
        owner = editable(user, db, request)
        task = _owned(db, owner, task_id)
        _check_version(task, data.expected_version)
        old = _review(db, task_id)
        _expect(old, data.expected_review_version)
        name = company_name(db, owner)
        if not data.publish_consent:
            raise HTTPException(422, "Подтвердите согласие на показ этой редакции участникам после проверки")
        if task["state"] != "draft" or name != data.company_name:
            raise HTTPException(409, "Черновик или название компании изменились. Обновите список")
        try:
            _public_text(name)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        if old and old["task_version"] == task["version"] and old["company_name"] == name and old["status"] in {"pending","approved"}:
            raise HTTPException(409, "Эта редакция уже отправлена на проверку")
        throttle(db, owner, "employer-task-submit", 30, 3600)
        now = _now()
        db.execute("""INSERT INTO community_employer_task_reviews
                      (task_id,task_version,version,company_name,status,consent_at,updated_at,reviewed_at,reason)
                      VALUES(?,?,?,?,'pending',?,?,NULL,'')
                      ON CONFLICT(task_id) DO UPDATE SET task_version=excluded.task_version,
                      version=excluded.version,company_name=excluded.company_name,status='pending',
                      consent_at=excluded.consent_at,updated_at=excluded.updated_at,reviewed_at=NULL,reason=''""",
                   (task_id, task["version"], data.expected_review_version+1, name, now, now))
        return result(db, task, _review(db,task_id), owner, "employer_task_review_submitted")

    @app.delete(URL + "/{task_id}/publication")
    def withdraw(task_id: str, data: ReviewVersion, request: Request,
                 user: dict = Depends(community_user), db=Depends(get_connection)):
        allowed(user,"employer")
        actor_guard(request,user)
        owner = user["id"]
        _lock_actors(db,owner)
        task = _owned(db,owner,task_id)
        _check_version(task,data.expected_version)
        old = _review(db,task_id)
        _expect(old,data.expected_review_version)
        if old is None or old["status"] not in {"pending","approved"}:
            raise HTTPException(409,"Нет действующей отправки на проверку")
        throttle(db,owner,"employer-task-withdraw",60,3600)
        db.execute("""UPDATE community_employer_task_reviews SET status='withdrawn',
                      version=version+1,updated_at=?,reason='' WHERE task_id=? AND version=?""",
                   (_now(),task_id,data.expected_review_version))
        return result(db,task,_review(db,task_id),owner,"employer_task_review_withdrawn")

    @app.get(REVIEWS)
    def queue(status: Literal["pending","approved"]="pending", page: int=Query(1,ge=1,le=10000),
              user: dict=Depends(community_user), db=Depends(get_connection)):
        allowed(user,"admin")
        rows=_visible_cards(db,status=status,limit=PAGE_SIZE+1,
                            offset=(page-1)*PAGE_SIZE).fetchall()
        return _private({"tasks":[_card(row) for row in rows[:PAGE_SIZE]],
                         "page":page,"has_more":len(rows)>PAGE_SIZE})

    @app.patch(REVIEWS + "/{task_id}")
    def moderate(task_id: str, data: ReviewDecision, request: Request,
                 user: dict=Depends(community_user), db=Depends(get_connection)):
        allowed(user,"admin")
        actor_guard(request,user)
        initial=db.execute("SELECT employer_id FROM community_employer_tasks WHERE id=?",(task_id,)).fetchone()
        if initial is None:
            raise HTTPException(404,"Задача недоступна")
        owner=int(initial["employer_id"])
        _lock_actors(db,owner)
        current=_current(db,task_id)
        if current is None or current["task_version"]!=data.expected_version or current["review_version"]!=data.expected_review_version:
            raise HTTPException(409,"Редакция или доступ изменились. Обновите очередь")
        if data.decision=="approve" and current["status"]=="pending":
            status,reason="approved",""
        elif data.decision=="reject" and current["status"]=="pending":
            status,reason="rejected",data.reason
        elif data.decision=="hide" and current["status"]=="approved":
            status,reason="hidden",data.reason
        else:
            raise HTTPException(409,"Недопустимое решение для текущего статуса")
        if status!="approved" and len(reason)<3:
            raise HTTPException(422,"Укажите причину для автора")
        throttle(db,user["id"],"employer-task-moderation",120,3600)
        now=_now()
        db.execute("""UPDATE community_employer_task_reviews SET status=?,reason=?,version=version+1,
                      updated_at=?,reviewed_at=? WHERE task_id=? AND version=?""",
                   (status,reason,now,now,task_id,data.expected_review_version))
        # Do not return private draft fields beyond the already consented review.
        review=_review(db,task_id)
        audit(db,user["id"],"employer_task_review_"+status,
              f"task={task_id};revision={review['task_version']};review={review['version']}")
        return _private(_committed(db,{"review":_review_dto(review)}))

    @app.get(CATALOG)
    def catalog(q: str=Query("",max_length=100), city: str=Query("",max_length=80),
                meeting_format: FORMAT|None=None, commitment: COMMITMENT|None=None,
                task: str=Query("",max_length=64),
                page: int=Query(1,ge=1,le=10000), user: dict=Depends(community_user),
                db=Depends(get_connection)):
        allowed(user,"candidate")
        if not _active_account(db,user["id"]) or not _is_published(db,user["id"]):
            raise HTTPException(403,"Для каталога нужен активный опубликованный профессиональный профиль")
        query,place=q.strip().casefold(),city.strip().casefold()
        fmt,term=meeting_format or "",commitment or ""
        rows=_visible_cards(db,task_id=task,status="approved",candidate_id=user["id"],query=query,
                            place=place,fmt=fmt,term=term,limit=PAGE_SIZE+1,
                            offset=(page-1)*PAGE_SIZE).fetchall()
        from .employer_task_interests import catalog_interest
        return _private({"tasks":[{**_card(row), "interest":catalog_interest(db,row,user["id"])}
                                  for row in rows[:PAGE_SIZE]],
                         "page":page,"has_more":len(rows)>PAGE_SIZE})
