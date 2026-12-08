"""Professional community: opt-in, moderation, isolation and durable consent."""
from contextlib import ExitStack
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.community import COMMUNITY_DDL, CONSENT_VERSION, PUBLIC_FIELDS
from app.db import database
from app.main import create_app
from app.security import make_password_hash


HEADERS = {"X-Requested-With": "OPYT50"}
PASSWORD = "Community test password 2026!"
PROFILE = {
    "public_name": "Коллега с опытом",
    "headline": "Наставник по работе со складом",
    "city": "Подольск",
    "skills": "Управление складом, обучение команды",
    "about": "Помогаю коллегам выстроить понятные процессы и освоить работу со складом.",
    "goal": "mentoring",
}


def mutate(client, method, path, body=None):
    return client.request(method, path, headers=HEADERS, json={} if body is None else body)


def register(client, email, role="candidate"):
    data = {"role": role, "name": "Закрытое имя владельца", "email": email,
            "phone": "+79991234567", "password": PASSWORD}
    if role == "employer":
        data["company_name"] = "Учебная компания"
    result = mutate(client, "POST", "/api/register", data)
    assert result.status_code == 201, result.text
    return result.json()["user"]["id"]


@pytest.fixture
def community(tmp_path):
    app = create_app(str(tmp_path / "community.db"))
    with ExitStack() as stack:
        clients = {key: stack.enter_context(TestClient(app)) for key in
                   ("first", "second", "outsider", "employer", "admin", "visitor")}
        ids = {key: register(clients[key], key + "@community.example.invalid",
                             "employer" if key == "employer" else "candidate")
               for key in ("first", "second", "outsider", "employer")}
        with database(app.state.db_path) as db:
            db.execute("INSERT INTO users(role,email,name,password_hash) VALUES('admin',?,?,?)",
                       ("moderator@community.example.invalid", "Модератор", make_password_hash(PASSWORD)))
        login = mutate(clients["admin"], "POST", "/api/login",
                       {"email": "moderator@community.example.invalid", "password": PASSWORD})
        assert login.status_code == 200, login.text
        with database(app.state.db_path) as db:
            ids["admin"] = db.execute("SELECT id FROM users WHERE email=?",
                                      ("moderator@community.example.invalid",)).fetchone()["id"]
        yield app, clients, ids


def save(client, **changes):
    current = client.get("/api/community/profile").json()["profile"]
    fields = {key: current[key] for key in PROFILE}
    fields.update(changes or PROFILE)
    response = mutate(client, "PUT", "/api/community/profile",
                      {**fields, "expected_version": current["version"]})
    assert response.status_code == 200, response.text
    return response.json()["profile"]


def submit(client, profile=None):
    profile = profile or client.get("/api/community/profile").json()["profile"]
    response = mutate(client, "POST", "/api/community/profile/submit",
                      {"expected_version": profile["version"], "publish_consent": True})
    assert response.status_code == 200, response.text
    return response.json()["profile"]


def approve(admin, profile):
    response = mutate(admin, "PATCH", "/api/admin/community/profiles/" + profile["public_id"],
                      {"expected_version": profile["version"], "decision": "approve"})
    assert response.status_code == 200, response.text
    return response.json()["profile"]


def publish(clients, key="first", **changes):
    profile = save(clients[key], **({**PROFILE, **changes}))
    return approve(clients["admin"], submit(clients[key], profile))


def connect(clients, public_id, sender="first"):
    response = mutate(clients[sender], "POST", "/api/community/connections",
                      {"public_id": public_id, "purpose": "mentoring", "note": "Хотел бы обсудить рабочий проект."})
    assert response.status_code == 200, response.text
    return response.json()["connection"]


def test_profiles_are_separate_private_by_default_and_get_is_read_only(community):
    app, clients, ids = community
    first, visitor = clients["first"], clients["visitor"]
    with database(app.state.db_path) as db:
        db.execute("UPDATE candidate_profiles SET profession='Частное резюме',about='Приватное описание' WHERE user_id=?",
                   (ids["first"],))
    blank = first.get("/api/community/profile")
    assert blank.status_code == 200
    assert blank.json()["profile"]["version"] == 0
    assert blank.json()["profile"]["public_id"] is None
    assert blank.json()["profile"]["about"] == ""
    assert visitor.get("/api/community/people").json()["people"] == []
    with database(app.state.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM community_profiles").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM community_actor_locks").fetchone()[0] == 0
    assert visitor.get("/api/community/profile").status_code == 401
    assert clients["employer"].get("/api/community/profile").status_code == 403
    assert clients["outsider"].get("/api/admin/community/profiles").status_code == 403
    assert first.put("/api/community/profile", json={**PROFILE, "expected_version": 0}).status_code == 403
    draft = save(first)
    assert draft["status"] == "draft"
    assert draft["consent_at"] is None
    assert visitor.get("/api/community/people/" + draft["public_id"]).status_code == 404


def test_publication_requires_separate_consent_and_current_moderator_approval(community):
    app, clients, ids = community
    first, admin, visitor = clients["first"], clients["admin"], clients["visitor"]
    profile = save(first)
    denied = mutate(first, "POST", "/api/community/profile/submit", {"expected_version": profile["version"]})
    assert denied.status_code == 400
    # Strings must not stand in for explicit checkbox consent.
    assert mutate(first, "POST", "/api/community/profile/submit", {
        "expected_version": profile["version"], "publish_consent": "true",
    }).status_code == 422
    assert mutate(admin, "PATCH", "/api/admin/community/profiles/" + profile["public_id"], {
        "expected_version": profile["version"], "decision": "approve",
    }).status_code == 409
    pending = submit(first, profile)
    assert pending["status"] == "pending" and pending["consent_at"]
    assert pending["consent_version"] == CONSENT_VERSION
    assert visitor.get("/api/community/people").json()["total"] == 0
    listed = admin.get("/api/admin/community/profiles").json()
    assert listed["profiles"][0]["public_id"] == profile["public_id"]
    approved = approve(admin, pending)
    public = visitor.get("/api/community/people/" + profile["public_id"])
    assert public.status_code == 200 and public.headers["cache-control"] == "no-store"
    assert set(public.json()["person"]) == set(PUBLIC_FIELDS)
    public_page = visitor.get("/people/" + profile["public_id"])
    assert public_page.status_code == 200 and public_page.headers["cache-control"] == "no-store"
    assert '<dt>Город</dt><dd>Подольск</dd>' in public_page.text
    assert '<dt>Цель знакомства</dt><dd>Наставничество</dd>' in public_page.text
    assert public_page.text.index('person-skills') < public_page.text.index('id="person-next-step"')
    assert public_page.text.index('id="person-next-step"') < public_page.text.index('class="panel person-story"')
    assert 'id="request-connection"' in public_page.text and 'id="report-person"' in public_page.text
    assert "не подтверждает квалификацию" in public_page.text
    assert visitor.get("/api/community/people?q=НАСТАВНИК&city=ПОДОЛЬСК&goal=mentoring").json()["total"] == 1
    assert visitor.get("/api/community/people?q=бухгалтер").json()["people"] == []
    assert visitor.get("/api/community/people?page=0").status_code == 422
    for private in ("Закрытое имя", "+79991234567", "first@community", "user_id", "consent_at", "version"):
        assert private not in public.text
        assert private not in public_page.text
    # Re-saving identical content must not accidentally withdraw a published page.
    unchanged = mutate(first, "PUT", "/api/community/profile", {**PROFILE, "expected_version": approved["version"]})
    assert unchanged.json()["profile"] == approved
    with database(app.state.db_path) as db:
        events = db.execute("SELECT event FROM community_profile_events WHERE user_id=? ORDER BY created_at", (ids["first"],)).fetchall()
    assert [row[0] for row in events] == ["saved", "submitted_with_consent", "moderator_approve"]


def test_withdrawal_and_edits_invalidate_consent_and_stale_tabs(community):
    _, clients, _ = community
    first, admin, visitor = clients["first"], clients["admin"], clients["visitor"]
    original = publish(clients)
    withdrawn = mutate(first, "DELETE", "/api/community/profile/publication",
                       {"expected_version": original["version"]})
    assert withdrawn.status_code == 200
    hidden = withdrawn.json()["profile"]
    assert hidden["status"] == "hidden" and hidden["consent_at"] is None
    assert visitor.get("/api/community/people/" + original["public_id"]).status_code == 404
    assert visitor.get("/api/community/people").json()["total"] == 0
    assert mutate(first, "POST", "/api/community/profile/submit", {
        "expected_version": original["version"], "publish_consent": True,
    }).status_code == 409
    assert mutate(first, "PUT", "/api/community/profile", {**PROFILE, "expected_version": original["version"]}).status_code == 409
    pending = submit(first, hidden)
    changed = save(first, about="Измененная профессиональная информация для проверки новой редакции.")
    assert changed["status"] == "draft" and changed["consent_at"] is None
    assert mutate(admin, "PATCH", "/api/admin/community/profiles/" + pending["public_id"], {
        "decision": "approve", "expected_version": pending["version"],
    }).status_code == 409
    assert mutate(admin, "PATCH", "/api/admin/community/profiles/" + changed["public_id"], {
        "decision": "approve", "expected_version": changed["version"],
    }).status_code == 409
    # Even a currently pending version disappears immediately on withdrawal.
    pending = submit(first, changed)
    assert mutate(first, "DELETE", "/api/community/profile/publication", {"expected_version": pending["version"]}).status_code == 200
    assert mutate(admin, "PATCH", "/api/admin/community/profiles/" + pending["public_id"], {
        "decision": "approve", "expected_version": pending["version"],
    }).status_code == 409


def test_unsent_drafts_are_not_exposed_to_moderation_even_after_withdrawal(community):
    _, clients, _ = community
    owner, admin = clients["first"], clients["admin"]
    draft = save(owner, **{**PROFILE, "about": "Мой приватный черновик, еще не отправленный модератору."})
    assert admin.get("/api/admin/community/profiles?status=draft").status_code == 422
    assert mutate(admin, "PATCH", "/api/admin/community/profiles/" + draft["public_id"], {
        "decision": "hide", "expected_version": draft["version"], "reason": "Проверка",
    }).status_code == 409
    hidden = mutate(owner, "DELETE", "/api/community/profile/publication", {"expected_version": draft["version"]}).json()["profile"]
    assert admin.get("/api/admin/community/profiles?status=hidden").json()["profiles"] == []
    submitted = submit(owner, hidden)
    published = approve(admin, submitted)
    assert admin.get("/api/admin/community/profiles?status=published").json()["total"] == 1
    new_draft = save(owner, about="Новая несогласованная редакция: опыт работы с 2010-2026.")
    assert mutate(admin, "PATCH", "/api/admin/community/profiles/" + published["public_id"], {
        "decision": "hide", "expected_version": new_draft["version"], "reason": "Проверка",
    }).status_code == 409
    mutate(owner, "DELETE", "/api/community/profile/publication", {"expected_version": new_draft["version"]})
    assert admin.get("/api/admin/community/profiles?status=hidden").json()["profiles"] == []


@pytest.mark.parametrize("field,value", [
    ("public_name", "author@example.invalid"),
    ("headline", "Напишите name @ example.invalid"),
    ("about", "Звоните +7 (999) 123-45-67 для обсуждения проекта."),
    ("skills", "https://example.invalid"),
    ("city", "@telegram_user"),
    ("about", "Портфолио example.ru обо мне и рабочем опыте"),
])
def test_public_text_rejects_contacts_and_links(community, field, value):
    _, clients, _ = community
    response = mutate(clients["first"], "PUT", "/api/community/profile",
                      {**PROFILE, field: value, "expected_version": 0})
    assert response.status_code == 422
    assert clients["first"].get("/api/community/profile").json()["profile"]["version"] == 0


def test_moderator_rejection_hiding_and_disabled_accounts_are_not_public(community):
    app, clients, ids = community
    pending = submit(clients["first"], save(clients["first"]))
    path = "/api/admin/community/profiles/" + pending["public_id"]
    assert mutate(clients["admin"], "PATCH", path, {"decision": "reject", "expected_version": pending["version"]}).status_code == 422
    rejected = mutate(clients["admin"], "PATCH", path, {
        "decision": "reject", "expected_version": pending["version"], "reason": "Уточните профессиональный опыт",
    }).json()["profile"]
    assert rejected["status"] == "rejected" and rejected["consent_at"] is None
    assert "Уточните" in rejected["moderation_reason"]
    approved = approve(clients["admin"], submit(clients["first"], rejected))
    with database(app.state.db_path) as db:
        db.execute("INSERT INTO account_controls(user_id,status) VALUES(?,'disabled') ON CONFLICT(user_id) DO UPDATE SET status='disabled'",
                   (ids["first"],))
    assert clients["visitor"].get("/api/community/people/" + approved["public_id"]).status_code == 404
    assert clients["visitor"].get("/api/community/people").json()["total"] == 0
    assert clients["first"].get("/api/community/profile").status_code == 403
    with database(app.state.db_path) as db:
        db.execute("UPDATE account_controls SET status='active' WHERE user_id=?", (ids["first"],))
    hidden = mutate(clients["admin"], "PATCH", path, {
        "decision": "hide", "expected_version": approved["version"], "reason": "Проверка жалобы",
    })
    assert hidden.status_code == 200 and hidden.json()["profile"]["status"] == "hidden"
    assert clients["visitor"].get("/api/community/people/" + approved["public_id"]).status_code == 404


def test_connections_require_opt_in_identity_and_never_auto_accept_reciprocal_requests(community):
    app, clients, ids = community
    second = publish(clients, "second", public_name="Второй коллега")
    request = {"public_id": second["public_id"], "purpose": "exchange"}
    assert mutate(clients["first"], "POST", "/api/community/connections", request).status_code == 403
    first = publish(clients)
    assert mutate(clients["first"], "POST", "/api/community/connections", {
        **request, "note": "Мой телефон +79991234567",
    }).status_code == 422
    assert mutate(clients["second"], "POST", "/api/community/connections", request).status_code == 400
    assert mutate(clients["admin"], "POST", "/api/community/connections", request).status_code == 403
    created = connect(clients, second["public_id"])
    assert created["direction"] == "outgoing" and created["status"] == "pending"
    assert created["can_cancel"] and not created["can_respond"] and not created["can_message"]
    assert connect(clients, second["public_id"])["id"] == created["id"]
    reciprocal = connect(clients, first["public_id"], sender="second")
    assert reciprocal["id"] == created["id"] and reciprocal["status"] == "pending"
    assert reciprocal["direction"] == "incoming" and reciprocal["can_respond"]
    path = "/api/community/connections/" + created["id"]
    assert clients["outsider"].get(path).status_code == 404
    assert clients["admin"].get(path).status_code == 404
    assert mutate(clients["first"], "POST", path + "/respond", {"decision": "accept"}).status_code == 403
    assert clients["second"].get(path + "/messages").status_code == 403
    assert mutate(clients["second"], "POST", path + "/messages", {"body": "До согласия", "client_key": str(uuid4())}).status_code == 403
    for client in (clients["first"], clients["second"]):
        raw = client.get("/api/community/connections").text
        for private in ("Закрытое имя", "+79991234567", "@community.example", "sender_id", "recipient_id"):
            assert private not in raw
    employer = connect(clients, second["public_id"], sender="employer")
    incoming = clients["second"].get("/api/community/connections/" + employer["id"]).json()["connection"]
    assert incoming["counterpart"]["public_name"] == "Учебная компания"
    with database(app.state.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM invitations").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM job_applications").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM community_connections WHERE pair_low=? AND pair_high=?",
                          tuple(sorted((ids["first"], ids["second"])))).fetchone()[0] == 1


def test_private_chat_idempotency_history_withdrawal_and_blocking(community):
    app, clients, ids = community
    first = publish(clients)
    second = publish(clients, "second", public_name="Второй коллега")
    connection = connect(clients, second["public_id"])
    path = "/api/community/connections/" + connection["id"]
    accepted = mutate(clients["second"], "POST", path + "/respond", {"decision": "accept"})
    assert accepted.status_code == 200 and accepted.json()["connection"]["can_message"]
    assert mutate(clients["second"], "POST", path + "/respond", {"decision": "accept"}).status_code == 200
    assert mutate(clients["second"], "POST", path + "/respond", {"decision": "decline"}).status_code == 409
    token = str(uuid4())
    payload = {"body": "Как организовать наставничество в команде? <script>alert(1)</script>", "client_key": token}
    original = mutate(clients["first"], "POST", path + "/messages", payload)
    assert original.status_code == 200, original.text
    duplicate = mutate(clients["first"], "POST", path + "/messages", payload)
    assert original.json() == duplicate.json()
    assert mutate(clients["first"], "POST", path + "/messages", {**payload, "body": "Другое сообщение"}).status_code == 409
    assert mutate(clients["outsider"], "POST", path + "/messages", payload).status_code == 404
    assert clients["outsider"].get(path + "/messages").status_code == 404
    history = clients["second"].get(path + "/messages").json()
    assert len(history["messages"]) == 1 and history["messages"][0]["mine"] is False
    assert set(history["messages"][0]) == {"id", "body", "mine", "created_at"}
    # Several equal timestamps retain a stable cursor/tie-break order.
    with database(app.state.db_path) as db:
        for index in range(55):
            db.execute("INSERT INTO community_messages(id,connection_id,sender_id,client_key,body,created_at) VALUES(?,?,?,?,?,?)",
                       (f"seed-{index:03}", connection["id"], ids["first"], str(uuid4()), f"История {index}", "2026-01-01T12:00:00.000000+00:00"))
    newest = clients["first"].get(path + "/messages").json()
    older = clients["first"].get(path + "/messages", params={"before": newest["next_before"]}).json()
    assert len(newest["messages"]) == 50 and newest["has_more"]
    assert len(older["messages"]) == 6 and not older["has_more"]
    assert len({item["id"] for item in newest["messages"] + older["messages"]}) == 56
    assert clients["first"].get(path + "/messages?before=unknown").status_code == 400
    assert mutate(clients["first"], "DELETE", "/api/community/profile/publication", {"expected_version": first["version"]}).status_code == 200
    counterpart = clients["second"].get(path).json()["connection"]["counterpart"]
    assert counterpart["public_name"] == "Участник СТАЖНО" and counterpart["public_id"] is None
    # Withdrawing the public page does not silently destroy a mutually accepted private conversation.
    assert mutate(clients["first"], "POST", path + "/messages", {"body": "Продолжим здесь", "client_key": str(uuid4())}).status_code == 200
    blocked = mutate(clients["second"], "POST", path + "/block")
    assert blocked.status_code == 200 and blocked.json()["connection"]["status"] == "blocked"
    assert not blocked.json()["connection"]["can_message"]
    for key in ("first", "second"):
        assert mutate(clients[key], "POST", path + "/messages", {"body": "После блока", "client_key": str(uuid4())}).status_code == 403
        assert clients[key].get(path + "/messages").status_code == 200  # retained read-only history
    assert mutate(clients["first"], "POST", "/api/community/connections", {
        "public_id": second["public_id"], "purpose": "work",
    }).status_code == 409


@pytest.mark.parametrize("decision", ["decline", "cancel"])
def test_finished_requests_cannot_be_reopened_or_used_for_messages(community, decision):
    _, clients, _ = community
    publish(clients)
    second = publish(clients, "second")
    connection = connect(clients, second["public_id"])
    path = "/api/community/connections/" + connection["id"]
    if decision == "cancel":
        assert mutate(clients["second"], "POST", path + "/cancel").status_code == 403
        result = mutate(clients["first"], "POST", path + "/cancel")
    else:
        result = mutate(clients["second"], "POST", path + "/respond", {"decision": decision})
    assert result.status_code == 200
    assert mutate(clients["second"], "POST", path + "/respond", {"decision": "accept"}).status_code == 409
    assert clients["first"].get(path + "/messages").status_code == 403
    assert mutate(clients["first"], "POST", "/api/community/connections", {
        "public_id": second["public_id"], "purpose": "projects",
    }).status_code == 409


def test_disabled_peer_prevents_new_messages_and_acceptance(community):
    app, clients, ids = community
    publish(clients)
    second = publish(clients, "second")
    connection = connect(clients, second["public_id"])
    path = "/api/community/connections/" + connection["id"]
    with database(app.state.db_path) as db:
        db.execute("INSERT INTO account_controls(user_id,status) VALUES(?,'disabled') ON CONFLICT(user_id) DO UPDATE SET status='disabled'", (ids["first"],))
    assert mutate(clients["second"], "POST", path + "/respond", {"decision": "accept"}).status_code == 409
    assert clients["second"].get(path).json()["connection"]["counterpart"]["public_name"] == "Участник недоступен"
    with database(app.state.db_path) as db:
        db.execute("UPDATE account_controls SET status='active' WHERE user_id=?", (ids["first"],))
    assert mutate(clients["second"], "POST", path + "/respond", {"decision": "accept"}).status_code == 200
    with database(app.state.db_path) as db:
        db.execute("UPDATE account_controls SET status='disabled' WHERE user_id=?", (ids["first"],))
    assert not clients["second"].get(path).json()["connection"]["can_message"]
    assert mutate(clients["second"], "POST", path + "/messages", {"body": "Тест", "client_key": str(uuid4())}).status_code == 403
    # A user can still stop an unwanted/disabled peer's pending or accepted connection.
    assert mutate(clients["second"], "POST", path + "/block").status_code == 200


def test_reports_are_private_unique_and_reviewable(community):
    app, clients, _ = community
    first = publish(clients)
    second = publish(clients, "second")
    connection = connect(clients, second["public_id"])
    report_payload = {"public_id": first["public_id"], "reason": "personal_data", "details": "Проверьте опубликованный текст"}
    response = mutate(clients["outsider"], "POST", "/api/community/reports", report_payload)
    assert response.status_code == 200, response.text
    assert mutate(clients["outsider"], "POST", "/api/community/reports", report_payload).json() == response.json()
    report_id = response.json()["report"]["id"]
    assert mutate(clients["outsider"], "POST", "/api/community/reports", {
        "connection_id": connection["id"], "reason": "spam",
    }).status_code == 404
    assert mutate(clients["first"], "POST", "/api/community/reports", {
        "connection_id": connection["id"], "reason": "harassment",
    }).status_code == 200
    assert mutate(clients["first"], "POST", "/api/community/reports", {
        "public_id": first["public_id"], "connection_id": connection["id"], "reason": "spam",
    }).status_code == 422
    assert clients["first"].get("/api/admin/community/reports").status_code == 403
    admin_reports = clients["admin"].get("/api/admin/community/reports").json()
    assert admin_reports["total"] == 2
    assert all("reporter_id" not in item for item in admin_reports["reports"])
    reviewed = mutate(clients["admin"], "PATCH", "/api/admin/community/reports/" + report_id, {"status": "resolved"})
    assert reviewed.status_code == 200
    assert clients["admin"].get("/api/admin/community/reports?status=resolved").json()["total"] == 1
    with database(app.state.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM community_reports").fetchone()[0] == 2
        assert db.execute("SELECT COUNT(*) FROM security_events WHERE event_type='community_report_reviewed'").fetchone()[0] == 1


def test_message_rate_limit_is_persisted_and_retries_do_not_consume_it(community):
    app, clients, _ = community
    publish(clients)
    second = publish(clients, "second")
    connection = connect(clients, second["public_id"])
    path = "/api/community/connections/" + connection["id"]
    assert mutate(clients["second"], "POST", path + "/respond", {"decision": "accept"}).status_code == 200
    first_payload = {"body": "Первое сообщение", "client_key": str(uuid4())}
    assert mutate(clients["first"], "POST", path + "/messages", first_payload).status_code == 200
    for _ in range(4):
        assert mutate(clients["first"], "POST", path + "/messages", first_payload).status_code == 200
    for index in range(29):
        assert mutate(clients["first"], "POST", path + "/messages", {"body": f"Сообщение {index}", "client_key": str(uuid4())}).status_code == 200
    limited = mutate(clients["first"], "POST", path + "/messages", {"body": "Лишнее", "client_key": str(uuid4())})
    assert limited.status_code == 429 and int(limited.headers["retry-after"]) > 0
    with database(app.state.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM community_messages").fetchone()[0] == 30
        assert db.execute("SELECT MAX(count) FROM security_rate_limits").fetchone()[0] >= 31


def test_new_request_limit_and_public_pagination(community):
    app, clients, _ = community
    publish(clients)
    public_ids = []
    # Isolated synthetic rows keep this pagination/limit test fast and do not
    # bypass permission checks on the request-under-test.
    with database(app.state.db_path) as db:
        for index in range(22):
            user_id = db.execute("INSERT INTO users(role,email,name,password_hash) VALUES('candidate',?,'Private fixture','unused')",
                                 (f"fixture-{index}@community.example.invalid",)).lastrowid
            public_id = uuid4().hex
            public_ids.append(public_id)
            db.execute("""INSERT INTO community_profiles(user_id,public_id,public_name,headline,about,status,consent_at,
                       consent_version,consent_content_version,reviewed_content_version,published_at,created_at,updated_at)
                       VALUES(?,?,?,'Наставник','Опыт для тестирования каталога','published',?, ?,1,1,?,?,?)""",
                       (user_id, public_id, f"Коллега {index}", "2026-01-01", CONSENT_VERSION, "2026-01-01", "2026-01-01", "2026-01-01"))
    first_page = clients["visitor"].get("/api/community/people").json()
    second_page = clients["visitor"].get("/api/community/people?page=2").json()
    assert first_page["total"] == 23 and first_page["has_more"] and len(first_page["people"]) == 20
    assert len(second_page["people"]) == 3 and not second_page["has_more"]
    assert not ({item["public_id"] for item in first_page["people"]} & {item["public_id"] for item in second_page["people"]})
    for public_id in public_ids[:10]:
        assert mutate(clients["first"], "POST", "/api/community/connections", {"public_id": public_id, "purpose": "exchange"}).status_code == 200
    limited = mutate(clients["first"], "POST", "/api/community/connections", {"public_id": public_ids[10], "purpose": "exchange"})
    assert limited.status_code == 429
    with database(app.state.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM community_connections").fetchone()[0] == 10
    # Idempotent retry remains available after the daily new-request limit.
    assert mutate(clients["first"], "POST", "/api/community/connections", {"public_id": public_ids[0], "purpose": "exchange"}).status_code == 200


def test_additive_schema_can_run_repeatedly_without_republishing_or_losing_history(community):
    app, clients, _ = community
    original = publish(clients)
    with database(app.state.db_path) as db:
        before = db.execute("SELECT COUNT(*) FROM community_profile_events").fetchone()[0]
        for _ in range(2):
            for statement in COMMUNITY_DDL:
                db.execute(statement)
        assert db.execute("SELECT COUNT(*) FROM community_profile_events").fetchone()[0] == before
    assert clients["first"].get("/api/community/profile").json()["profile"] == original


def test_stale_tab_actor_guard_rejects_reads_saves_and_messages_after_account_change(community):
    app, clients, ids = community
    first = publish(clients, "first", public_name="Первый коллега")
    second = publish(clients, "second", public_name="Второй коллега")
    assert first["version"] == second["version"]  # CAS alone cannot detect an account switch.
    connection = connect(clients, second["public_id"])
    thread = "/api/community/connections/" + connection["id"]
    assert mutate(clients["second"], "POST", thread + "/respond", {"decision": "accept"}).status_code == 200
    browser = clients["first"]
    stale_headers = {**HEADERS, "X-Community-Actor": str(ids["first"])}
    assert browser.get("/api/community/profile", headers=stale_headers).status_code == 200
    # Simulate another tab replacing the shared cookie with user B's session.
    switched = mutate(browser, "POST", "/api/login", {
        "email": "second@community.example.invalid", "password": PASSWORD,
    })
    assert switched.status_code == 200
    paths = ("/api/community/profile", "/api/community/connections", thread, thread + "/messages",
             "/api/admin/community/profiles", "/api/admin/community/reports")
    for path in paths:
        result = browser.get(path, headers=stale_headers)
        assert result.status_code == 409, (path, result.text)
        assert "Аккаунт изменился в другой вкладке" in result.json()["detail"]
    stale_save = browser.put("/api/community/profile", headers=stale_headers, json={
        **PROFILE, "public_name": "Черновик первого человека", "expected_version": first["version"],
    })
    assert stale_save.status_code == 409
    message = {"body": "Личный текст из старой вкладки", "client_key": str(uuid4())}
    assert browser.post(thread + "/messages", headers=stale_headers, json=message).status_code == 409
    with database(app.state.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM community_messages").fetchone()[0] == 0
        assert db.execute("SELECT public_name,version FROM community_profiles WHERE user_id=?", (ids["second"],)).fetchone()["public_name"] == second["public_name"]
        assert db.execute("SELECT COUNT(*) FROM community_profile_events").fetchone()[0] == 6
    matching_headers = {**HEADERS, "X-Community-Actor": str(ids["second"])}
    assert browser.get("/api/community/profile", headers=matching_headers).json()["profile"] == second
    assert browser.put("/api/community/profile", headers=matching_headers, json={
        **{key: second[key] for key in PROFILE}, "expected_version": second["version"],
    }).status_code == 200
    assert browser.post(thread + "/messages", headers=matching_headers, json=message).status_code == 200
    # Public reads and existing API clients remain compatible without the guard.
    assert clients["visitor"].get("/api/community/people", headers=stale_headers).status_code == 200
    assert browser.get("/api/community/profile").status_code == 200


@pytest.mark.parametrize("operation", ["profile", "message"])
def test_commit_failure_never_reports_success_and_rolls_back_business_writes(community, operation):
    from app.main import get_connection

    app, clients, ids = community
    if operation == "message":
        publish(clients)
        second = publish(clients, "second")
        connection = connect(clients, second["public_id"])
        base = "/api/community/connections/" + connection["id"]
        accepted = mutate(clients["second"], "POST", base + "/respond", {"decision": "accept"})
        assert accepted.status_code == 200
        before_updated_at = accepted.json()["connection"]["updated_at"]
        method, path = "POST", base + "/messages"
        payload = {"body": "Сообщение не должно получить успешную квитанцию", "client_key": str(uuid4())}
    else:
        method, path = "PUT", "/api/community/profile"
        payload = {**PROFILE, "expected_version": 0}

    class RefuseCommit:
        def __init__(self, connection):
            self.connection = connection

        def __getattr__(self, name):
            return getattr(self.connection, name)

        def commit(self):
            raise RuntimeError("Synthetic database commit failure")

    def connection_with_failed_commit():
        # The underlying context manager would commit successfully during
        # dependency cleanup. The endpoint must attempt its own commit before
        # producing a success response, and propagate failure to this rollback.
        with database(app.state.db_path) as db:
            yield RefuseCommit(db)

    app.dependency_overrides[get_connection] = connection_with_failed_commit
    try:
        with TestClient(app, raise_server_exceptions=False) as failing_browser:
            failing_browser.cookies.update(clients["first"].cookies)
            response = failing_browser.request(method, path, headers=HEADERS, json=payload)
        assert response.status_code == 500
    finally:
        app.dependency_overrides.pop(get_connection, None)
    with database(app.state.db_path) as db:
        if operation == "message":
            assert db.execute("SELECT COUNT(*) FROM community_messages").fetchone()[0] == 0
            row = db.execute("SELECT updated_at FROM community_connections WHERE id=?", (connection["id"],)).fetchone()
            assert row["updated_at"] == before_updated_at
        else:
            assert db.execute("SELECT COUNT(*) FROM community_profiles WHERE user_id=?", (ids["first"],)).fetchone()[0] == 0
            assert db.execute("SELECT COUNT(*) FROM community_profile_events").fetchone()[0] == 0


def test_privacy_request_hides_public_community_profile_and_stops_new_actions(community):
    """Restriction affects newly merged public community, not just vacancies."""
    app, clients, ids = community
    first = publish(clients)
    second = publish(clients, "second", public_name="Второй коллега")
    visitor = clients["visitor"]
    assert visitor.get("/api/community/people/" + first["public_id"]).status_code == 200
    connection = connect(clients, second["public_id"])
    path = "/api/community/connections/" + connection["id"]
    assert mutate(clients["second"], "POST", path + "/respond",
                  {"decision": "accept"}).status_code == 200
    assert mutate(clients["first"], "POST", path + "/messages",
                  {"body": "До запроса", "client_key": str(uuid4())}).status_code == 200

    request = mutate(clients["first"], "POST", "/api/account/privacy-requests",
                     {"kind": "stop_processing"})
    assert request.status_code == 201, request.text
    assert visitor.get("/api/community/people/" + first["public_id"]).status_code == 404
    assert visitor.get("/people/" + first["public_id"]).status_code == 404
    people = visitor.get("/api/community/people").json()
    assert people["total"] == 1 and people["people"][0]["public_id"] == second["public_id"]
    assert mutate(clients["first"], "PUT", "/api/community/profile",
                  {**PROFILE, "expected_version": first["version"]}).status_code == 409
    assert mutate(clients["first"], "POST", "/api/community/profile/submit",
                  {"expected_version": first["version"], "publish_consent": True}).status_code == 409
    assert mutate(clients["first"], "POST", "/api/community/connections",
                  {"public_id": second["public_id"], "purpose": "mentoring"}).status_code == 409
    assert mutate(clients["first"], "POST", path + "/messages",
                  {"body": "Новое сообщение", "client_key": str(uuid4())}).status_code == 409
    assert mutate(clients["second"], "POST", path + "/messages",
                  {"body": "Ответ после ограничения", "client_key": str(uuid4())}).status_code == 403
    assert clients["first"].get(path + "/messages").status_code == 200
    assert clients["first"].get("/api/account/privacy-requests").status_code == 200
    assert clients["first"].get("/api/account/data-export").status_code == 200
    assert mutate(clients["first"], "POST", path + "/block").status_code == 200
    withdrawn = mutate(clients["first"], "DELETE", "/api/community/profile/publication",
                       {"expected_version": first["version"]})
    assert withdrawn.status_code == 200, withdrawn.text
    assert withdrawn.json()["profile"]["status"] == "hidden"
    with database(app.state.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM community_messages").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM community_profiles WHERE user_id=?",
                          (ids["first"],)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM privacy_rights_requests WHERE user_id=?",
                          (ids["first"],)).fetchone()[0] == 1


def test_community_attention_is_private_monotonic_and_explicit(community):
    app, clients, ids = community
    publish(clients, "first")
    second = publish(clients, "second", public_name="Второй коллега")
    connection = connect(clients, second["public_id"])
    path = "/api/community/connections/" + connection["id"]
    activity = "/api/community/activity"
    inbox = "/api/community/connections?attention=true"
    assert clients["visitor"].get(activity).status_code == 401
    assert clients["admin"].get(activity).status_code == 403
    assert clients["first"].get(activity).json()["pending_requests"] == 0
    assert clients["second"].get(activity).json()["pending_requests"] == 1
    assert clients["second"].get(inbox).json()["total"] == 1
    assert clients["first"].get(inbox).json()["total"] == 0
    assert mutate(clients["second"], "POST", path + "/respond",
                  {"decision": "accept"}).status_code == 200
    assert clients["second"].get(activity).json()["pending_requests"] == 0

    def send(sender, body):
        response = mutate(clients[sender], "POST", path + "/messages",
                          {"body": body, "client_key": str(uuid4())})
        assert response.status_code == 200, response.text
        return response.json()["message"]

    first_message = send("first", "Первое сообщение")
    own_message = send("second", "Ответ получателя")
    shown = clients["second"].get(path + "/messages").json()
    assert shown["unread_count"] == 1
    assert shown["messages"][-1]["id"] == own_message["id"]
    assert clients["first"].get(activity).json()["unread_messages"] == 1
    assert clients["second"].get(path).json()["connection"]["unread_count"] == 1
    assert clients["outsider"].get(activity).json()["unread_messages"] == 0
    assert clients["outsider"].get(path).status_code == 404
    with database(app.state.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM community_read_state").fetchone()[0] == 0

    # A message arrives after the last successful history fetch. Marking that
    # displayed cursor must not hide the message that the recipient has not seen.
    new_message = send("first", "Новое сообщение")
    mark = {"through_message_id": own_message["id"]}
    assert mutate(clients["outsider"], "POST", path + "/read", mark).status_code == 404
    assert mutate(clients["second"], "POST", path + "/read",
                  {"through_message_id": "not-in-thread"}).status_code == 422
    stale = clients["second"].post(path + "/read",
        headers={**HEADERS, "X-Community-Actor": str(ids["first"])}, json=mark)
    assert stale.status_code == 409
    marked = mutate(clients["second"], "POST", path + "/read", mark)
    assert marked.status_code == 200, marked.text
    assert marked.json()["unread_count"] == 1
    assert clients["second"].get(activity).json() == {
        "pending_requests": 0, "unread_messages": 1, "unread_threads": 1, "restricted": False
    }
    assert clients["second"].get(inbox).json()["total"] == 1
    assert clients["first"].get(activity).json()["unread_messages"] == 1
    assert mutate(clients["second"], "POST", path + "/read",
                  {"through_message_id": new_message["id"]}).json()["unread_count"] == 0
    assert mutate(clients["second"], "POST", path + "/read",
                  {"through_message_id": first_message["id"]}).json()["unread_count"] == 0
    assert clients["second"].get(inbox).json()["total"] == 0
    export = clients["second"].get("/api/account/data-export").json()["sections"]["my_community_read_state"]
    assert export[0]["through_message_id"] == new_message["id"]
    assert clients["first"].get("/api/account/data-export").json()["sections"]["my_community_read_state"] == []
    assert "read_at" not in clients["first"].get(path + "/messages").text
    assert "through_message_id" not in clients["first"].get(path).text
    send("first", "До блокировки")
    assert clients["second"].get(activity).json()["unread_messages"] == 1
    assert mutate(clients["second"], "POST", path + "/block").status_code == 200
    assert clients["second"].get(activity).json()["unread_messages"] == 0
    assert clients["second"].get(inbox).json()["total"] == 0
    assert clients["second"].get(path + "/messages").status_code == 200
    assert mutate(clients["second"], "POST", path + "/read", mark).status_code == 409


def test_attention_filter_precedes_pagination_and_respects_privacy(community):
    app, clients, ids = community
    owner = ids["second"]
    pending_id = uuid4().hex
    with database(app.state.db_path) as db:
        db.execute(
            """INSERT INTO community_connections(id,sender_id,recipient_id,pair_low,pair_high,
               purpose,status,created_at,updated_at) VALUES(?,?,?,?,?,'exchange','pending',?,?)""",
            (pending_id, ids["first"], owner, min(ids["first"], owner), max(ids["first"], owner),
             "2026-01-01", "2026-01-01"),
        )
        for index in range(21):
            peer = db.execute(
                "INSERT INTO users(email,password_hash,role,name) VALUES(?,?,'candidate','Test')",
                (f"attention-page-{index}@example.invalid", "test-hash"),
            ).lastrowid
            db.execute(
                """INSERT INTO community_connections(id,sender_id,recipient_id,pair_low,pair_high,
                   purpose,status,created_at,updated_at) VALUES(?,?,?,?,?,'exchange','accepted',?,?)""",
                (uuid4().hex, owner, peer, min(owner, peer), max(owner, peer),
                 "2026-02-01", "2026-02-01"),
            )
    ordinary = clients["second"].get("/api/community/connections").json()
    assert ordinary["total"] == 22
    assert pending_id not in {item["id"] for item in ordinary["connections"]}
    filtered = clients["second"].get("/api/community/connections?attention=true").json()
    assert filtered["total"] == 1
    assert filtered["connections"][0]["id"] == pending_id

    request = mutate(clients["first"], "POST", "/api/account/privacy-requests",
                     {"kind": "stop_processing"})
    assert request.status_code == 201
    assert clients["second"].get("/api/community/activity").json()["pending_requests"] == 0
    assert clients["second"].get("/api/community/connections?attention=true").json()["total"] == 0
    assert clients["first"].get("/api/community/activity").json()["restricted"] is True
    assert clients["first"].get("/api/community/connections").json()["total"] == 1

def feed_payload(**changes):
    return {"client_key": str(uuid4()), "kind": "experience",
            "title": "Передача опыта на складе", "body": "Полезно начать с плана обучения.",
            "publish_consent": True, **changes}


def submit_feed(client, **changes):
    response = mutate(client, "POST", "/api/community/feed", feed_payload(**changes))
    assert response.status_code == 200, response.text
    return response.json()["entry"]


def moderate_feed(admin, entry, decision="approve", reason=""):
    response = mutate(admin, "PATCH", "/api/admin/community/feed/" + entry["id"],
                      {"expected_version": entry["version"], "decision": decision, "reason": reason})
    assert response.status_code == 200, response.text
    return response.json()["entry"]


def test_feed_consent_moderation_ownership_and_discussion(community):
    app, clients, ids = community
    first, second, admin = clients["first"], clients["second"], clients["admin"]
    url = "/api/community/feed"
    assert clients["visitor"].get(url).status_code == 401
    assert clients["outsider"].get("/api/admin/community/feed").status_code == 403
    assert mutate(first, "POST", url, feed_payload()).status_code == 403
    publish(clients, "first", public_name="Автор опыта")
    publish(clients, "second", public_name="Автор ответа")
    assert mutate(first, "POST", url, feed_payload(publish_consent=False)).status_code == 422
    assert mutate(first, "POST", url, feed_payload(body="Пишите на test@example.invalid")).status_code == 422
    assert mutate(clients["employer"], "POST", url, feed_payload()).status_code == 403
    payload = feed_payload()
    response = mutate(first, "POST", url, payload)
    assert response.status_code == 200, response.text
    entry = response.json()["entry"]
    assert entry["status"] == "pending"
    assert mutate(first, "POST", url, payload).json()["entry"] == entry
    assert mutate(first, "POST", url, {**payload, "body": "Другой текст"}).status_code == 409
    assert second.get(url).json()["entries"] == []
    assert second.get(url + "/mine").json()["entries"] == []
    assert second.get(url + "/" + entry["id"] + "/comments").status_code == 404
    assert mutate(second, "DELETE", url + "/" + entry["id"], {"expected_version": entry["version"]}).status_code == 404
    assert first.get(url + "/mine").json()["entries"] == [entry]
    assert admin.get("/api/admin/community/feed").json()["entries"][0]["id"] == entry["id"]
    approved = moderate_feed(admin, entry)
    assert approved["status"] == "published"
    assert mutate(admin, "PATCH", "/api/admin/community/feed/" + entry["id"],
                  {"expected_version": entry["version"], "decision": "approve"}).status_code == 409
    visible = second.get(url + "?kind=experience&q=ОБУЧЕНИЯ")
    assert visible.status_code == 200
    item = visible.json()["entries"][0]
    assert item["id"] == entry["id"] and item["public_name"] == "Автор опыта"
    assert set(item) == {"id", "parent_id", "kind", "title", "body", "created_at", "published_at",
                         "public_id", "public_name", "headline"}
    assert "no-store" in visible.headers["cache-control"]
    assert clients["employer"].get(url).json()["entries"][0]["id"] == entry["id"]
    assert second.get(url + "?kind=projects").json()["entries"] == []

    comment = submit_feed(second, parent_id=entry["id"], kind="comment", title="", body="Согласен с этим подходом.")
    discussion = url + "/" + entry["id"] + "/comments"
    assert first.get(discussion).json()["entries"] == []
    assert mutate(second, "POST", url, feed_payload(parent_id=comment["id"], kind="comment", title="")).status_code == 404
    queued = admin.get("/api/admin/community/feed").json()["entries"][0]
    assert queued["parent_title"] == entry["title"]
    assert queued["parent_body"] == entry["body"]
    moderate_feed(admin, comment)
    assert first.get(discussion).json()["entries"][0]["id"] == comment["id"]
    assert first.get(url).json()["entries"][0]["id"] == entry["id"]
    assert len(first.get(url).json()["entries"]) == 1
    export = second.get("/api/account/data-export").json()["sections"]["my_community_feed"]
    assert [item["id"] for item in export] == [comment["id"]]

    hidden = mutate(first, "DELETE", url + "/" + entry["id"], {"expected_version": approved["version"]})
    assert hidden.status_code == 200, hidden.text
    assert second.get(discussion).status_code == 404
    assert second.get(url).json()["entries"] == []
    assert mutate(second, "POST", url, feed_payload(parent_id=entry["id"], kind="comment", title="")).status_code == 404
    assert second.get(url + "/mine").json()["entries"][0]["id"] == comment["id"]
    with database(app.state.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM community_feed_entries").fetchone()[0] == 2


def test_feed_filters_blocks_and_privacy_before_pagination(community):
    app, clients, ids = community
    first, second, admin = clients["first"], clients["second"], clients["admin"]
    first_profile = publish(clients, "first", public_name="Автор проектов")
    second_profile = publish(clients, "second", public_name="Автор советов")
    first_post = moderate_feed(admin, submit_feed(first, kind="projects"))
    second_post = moderate_feed(admin, submit_feed(second, kind="mentoring"))
    url = "/api/community/feed"
    assert len(clients["outsider"].get(url).json()["entries"]) == 2
    connection = connect(clients, second_profile["public_id"])
    assert mutate(first, "POST", "/api/community/connections/" + connection["id"] + "/block").status_code == 200
    assert [item["id"] for item in first.get(url).json()["entries"]] == [first_post["id"]]
    assert [item["id"] for item in second.get(url).json()["entries"]] == [second_post["id"]]
    assert first.get(url + "/" + second_post["id"] + "/comments").status_code == 404
    assert mutate(first, "POST", url, feed_payload(parent_id=second_post["id"], kind="comment", title="")).status_code == 404
    request = mutate(first, "POST", "/api/account/privacy-requests", {"kind": "stop_processing"})
    assert request.status_code == 201, request.text
    assert [item["id"] for item in clients["outsider"].get(url).json()["entries"]] == [second_post["id"]]
    assert first.get(url).status_code == 403
    assert clients["visitor"].get("/people/" + first_profile["public_id"]).status_code == 404

    with database(app.state.db_path) as db:
        for index in range(21):
            db.execute(
                """INSERT INTO community_feed_entries(
                   id,author_id,client_key,kind,title,body,status,consent_at,consent_version,
                   published_at,created_at,updated_at) VALUES(?,?,?,'experience',?,?,'published',
                   '2026-01-01','test','2026-01-02','2026-01-01','2026-01-02')""",
                (uuid4().hex, ids["second"], str(uuid4()), "Совет", "Профессиональный опыт"),
            )
    page1 = clients["outsider"].get(url + "?kind=experience").json()
    page2 = clients["outsider"].get(url + "?kind=experience&page=2").json()
    assert len(page1["entries"]) == 20 and page1["has_more"]
    assert len(page2["entries"]) == 1 and not page2["has_more"]
    assert page2["entries"][0]["id"] not in {item["id"] for item in page1["entries"]}


def test_feed_privacy_impact_includes_other_authors_comments(community):
    from app.privacy_disposal import impact_preview

    app, clients, ids = community
    first, second, admin = clients["first"], clients["second"], clients["admin"]
    publish(clients, "first")
    publish(clients, "second")
    root = moderate_feed(admin, submit_feed(first))
    moderate_feed(admin, submit_feed(second, parent_id=root["id"], kind="comment", title=""))
    submit_feed(first, parent_id=root["id"], kind="comment", title="")
    response = mutate(first, "POST", "/api/account/privacy-requests", {"kind": "deletion"})
    assert response.status_code == 201, response.text
    with database(app.state.db_path) as db:
        request = db.execute("SELECT request_key FROM privacy_rights_requests WHERE user_id=?",
                             (ids["first"],)).fetchone()
        preview = impact_preview(db, request["request_key"])
        assert preview["counts"]["community_feed_entries"] == 2
        assert preview["counts"]["community_feed_linked_comments"] == 1
        assert any("комментарии других участников" in risk for risk in preview["risk_flags"])
        assert preview["automatic_deletion"] is False


def test_feed_following_is_private_and_filters_before_pagination(community):
    app, clients, ids = community
    first, second, outsider, employer, admin = (clients[key] for key in
        ("first", "second", "outsider", "employer", "admin"))
    p1 = publish(clients, "first", public_name="Первый автор")
    p2 = publish(clients, "second", public_name="Второй автор")
    a = moderate_feed(admin, submit_feed(first, kind="projects"))
    b = moderate_feed(admin, submit_feed(second, kind="mentoring"))
    url = "/api/community/feed"
    follows = url + "/follows"
    assert clients["visitor"].get(follows).status_code == 401
    assert admin.get(follows).status_code == 403
    assert mutate(first, "POST", follows, {"public_id": p1["public_id"]}).status_code == 422
    assert mutate(first, "POST", follows, {"public_id": "unknown"}).status_code == 404
    payload = {"public_id": p2["public_id"]}
    created = mutate(first, "POST", follows, payload)
    assert created.status_code == 200, created.text
    assert mutate(first, "POST", follows, payload).json() == created.json()
    own = first.get(follows).json()["follows"]
    assert len(own) == 1 and own[0]["public_name"] == "Второй автор"
    assert set(own[0]) == {"public_id", "public_name", "headline", "available", "created_at"}
    assert second.get(follows).json()["follows"] == []
    assert outsider.get(follows + "/" + p2["public_id"]).json()["following"] is False
    assert first.get(follows + "/" + p2["public_id"]).json()["following"] is True
    assert mutate(employer, "POST", follows, payload).status_code == 200
    assert [item["id"] for item in first.get(url + "?following=true").json()["entries"]] == [b["id"]]
    assert [item["id"] for item in first.get(url + "?following=true&kind=projects").json()["entries"]] == []
    assert outsider.get(url + "?following=true").json()["entries"] == []
    assert first.get(url).json()["following_public_ids"] == [p2["public_id"]]
    assert second.get(url).json()["following_public_ids"] == []
    export = first.get("/api/account/data-export").json()["sections"]["my_community_follows"]
    assert len(export) == 1 and export[0]["public_id"] == p2["public_id"]

    # A block makes the subscription inactive in the personalized feed, not public.
    connection = connect(clients, p2["public_id"])
    assert mutate(first, "POST", "/api/community/connections/" + connection["id"] + "/block").status_code == 200
    assert first.get(url + "?following=true").json()["entries"] == []
    inactive = first.get(follows).json()["follows"][0]
    assert not inactive["available"] and inactive["public_name"] is None
    assert mutate(first, "POST", follows, payload).status_code == 404
    assert mutate(first, "DELETE", follows + "/" + p2["public_id"]).status_code == 200
    assert mutate(first, "DELETE", follows + "/" + p2["public_id"]).status_code == 200
    assert first.get(follows).json()["follows"] == []
    assert employer.get(follows).json()["follows"][0]["public_id"] == p2["public_id"]
    assert a["id"] in {entry["id"] for entry in first.get(url).json()["entries"]}


def test_feed_alerts_are_explicit_private_and_visibility_aware(community):
    app, clients, ids = community
    first, second, outsider, admin = (clients[key] for key in
        ("first", "second", "outsider", "admin"))
    publish(clients, "first")
    publish(clients, "second")
    root = moderate_feed(admin, submit_feed(first))
    reply = submit_feed(second, parent_id=root["id"], kind="comment", title="")
    url = "/api/community/feed/alerts"
    assert first.get(url).json()["entries"] == []
    moderate_feed(admin, reply)
    assert second.get(url).json()["entries"] == []
    assert outsider.get(url).json()["entries"] == []
    assert mutate(outsider, "POST", url + "/" + reply["id"] + "/read").status_code == 404
    first_alert = first.get(url).json()["entries"][0]
    assert first_alert["id"] == reply["id"] and first_alert["root_title"] == root["title"]
    assert first_alert["parent_id"] == root["id"]
    first.get("/api/community/feed/" + root["id"] + "/comments")
    assert first.get(url).json()["entries"][0]["id"] == reply["id"]
    with database(app.state.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM community_feed_alert_reads").fetchone()[0] == 0
    assert mutate(first, "POST", url + "/" + reply["id"] + "/read").status_code == 200
    assert mutate(first, "POST", url + "/" + reply["id"] + "/read").status_code == 200
    assert first.get(url).json()["entries"] == []
    own_reply = moderate_feed(admin, submit_feed(first, parent_id=root["id"], kind="comment", title=""))
    assert first.get(url).json()["entries"] == []
    assert mutate(first, "POST", url + "/" + own_reply["id"] + "/read").status_code == 404
    another = moderate_feed(admin, submit_feed(second, parent_id=root["id"], kind="comment", title=""))
    assert first.get(url).json()["entries"][0]["id"] == another["id"]
    assert first.get("/api/account/data-export").json()["sections"]["my_community_feed_alert_reads"][0]["entry_id"] == reply["id"]
    assert second.get("/api/account/data-export").json()["sections"]["my_community_feed_alert_reads"] == []
    assert mutate(first, "DELETE", "/api/community/feed/" + root["id"],
                  {"expected_version": root["version"]}).status_code == 200
    assert first.get(url).json()["entries"] == []


def test_feed_reports_are_private_and_require_explicit_moderation(community):
    app, clients, ids = community
    first, second, outsider, admin = (clients[key] for key in
        ("first", "second", "outsider", "admin"))
    publish(clients, "first")
    publish(clients, "second")
    pending = submit_feed(first)
    base = "/api/community/feed"
    review = "/api/admin/community/feed/reports"
    report_url = base + "/" + pending["id"] + "/reports"
    payload = {"reason": "spam", "details": "Проверьте контекст."}
    assert mutate(second, "POST", report_url, payload).status_code == 404
    root = moderate_feed(admin, pending)
    assert mutate(first, "POST", report_url, payload).status_code == 422
    response = mutate(second, "POST", report_url, payload)
    assert response.status_code == 200, response.text
    report = response.json()["report"]
    assert mutate(second, "POST", report_url, payload).json()["report"] == report
    assert outsider.get(base).json()["entries"][0]["id"] == root["id"]
    assert first.get(review).status_code == 403
    queued = admin.get(review).json()["reports"][0]
    assert queued["id"] == report["id"] and queued["entry"]["body"] == root["body"]
    assert "reporter_id" not in queued
    assert first.get("/api/account/data-export").json()["sections"]["my_community_feed_reports"] == []
    assert second.get("/api/account/data-export").json()["sections"]["my_community_feed_reports"][0]["id"] == report["id"]
    assert mutate(admin, "PATCH", review + "/" + report["id"], {"decision": "hide"}).status_code == 422
    result = mutate(admin, "PATCH", review + "/" + report["id"],
                    {"decision": "hide", "reason": "Нарушение правил сообщества"})
    assert result.status_code == 200, result.text
    assert result.json()["report"]["status"] == "resolved"
    assert outsider.get(base).json()["entries"] == []
    assert first.get(base + "/mine").json()["entries"][0]["status"] == "hidden"
    assert mutate(admin, "PATCH", review + "/" + report["id"], {"decision": "dismiss"}).status_code == 409
    assert admin.get(review).json()["reports"] == []
    assert admin.get(review + "?status=resolved").json()["reports"][0]["id"] == report["id"]

    # Individual comments can also be reported; hiding one leaves its root intact.
    root2 = moderate_feed(admin, submit_feed(first))
    reply = moderate_feed(admin, submit_feed(second, parent_id=root2["id"], kind="comment", title=""))
    reported = mutate(first, "POST", base + "/" + reply["id"] + "/reports",
                      {"reason": "other"}).json()["report"]
    assert mutate(admin, "PATCH", review + "/" + reported["id"],
                  {"decision": "dismiss"}).status_code == 200
    assert first.get(base + "/" + root2["id"] + "/comments").json()["entries"][0]["id"] == reply["id"]
    assert first.get(base + "/alerts").json()["entries"][0]["id"] == reply["id"]


def test_structured_opportunities_moderation_filtering_and_safe_connection(community):
    app, clients, ids = community
    first, second, admin = clients["first"], clients["second"], clients["admin"]
    profile = publish(clients, "first", public_name="Опытный наставник")
    peer = publish(clients, "second", public_name="Участник проекта", city="Москва")
    offer = {"intent": "offer", "meeting_format": "online", "commitment": "regular"}
    search = "/api/community/opportunities?kind=mentoring"
    assert clients["visitor"].get(search).status_code == 401
    assert admin.get(search).status_code == 403
    assert first.get(search).json()["can_publish"] is True
    assert clients["employer"].get(search).json()["can_publish"] is False
    assert mutate(first, "POST", "/api/community/feed", feed_payload(
        kind="projects", opportunity=offer)).status_code == 422
    assert mutate(first, "POST", "/api/community/feed", feed_payload(
        kind="mentoring", opportunity=offer, publish_consent=False)).status_code == 422
    payload = feed_payload(kind="mentoring", opportunity=offer,
                           title="Помогу освоить учёт", body="Передача практического опыта")
    response = mutate(first, "POST", "/api/community/feed", payload)
    assert response.status_code == 200, response.text
    pending = response.json()["entry"]
    assert pending["opportunity"] == offer
    assert mutate(first, "POST", "/api/community/feed", payload).json()["entry"] == pending
    assert mutate(first, "POST", "/api/community/feed", {
        **payload, "opportunity": {**offer, "meeting_format": "offline"}
    }).status_code == 409
    assert second.get(search).json()["entries"] == []
    connection_payload = {"public_id": profile["public_id"], "purpose": "mentoring",
                          "opportunity_id": pending["id"], "note": "Хочу обсудить обучение"}
    assert mutate(second, "POST", "/api/community/connections", connection_payload).status_code == 404
    queue = admin.get("/api/admin/community/feed").json()["entries"]
    assert next(row for row in queue if row["id"] == pending["id"])["opportunity"] == offer
    approved = moderate_feed(admin, pending)
    plain = moderate_feed(admin, submit_feed(first, kind="mentoring"))
    project = moderate_feed(admin, submit_feed(second, kind="projects", opportunity={
        "intent": "organize", "meeting_format": "hybrid", "commitment": "flexible"
    }))
    assert second.get(search + "&intent=organize").status_code == 422
    result = second.get(search + "&intent=offer&meeting_format=online&commitment=regular&city=Подольск&q=склад")
    assert result.status_code == 200, result.text
    assert [row["id"] for row in result.json()["entries"]] == [approved["id"]]
    item = result.json()["entries"][0]
    assert item["opportunity"] == {**offer, "city": "Подольск"}
    assert "author_id" not in item and "email" not in item and "phone" not in item
    assert second.get(search + "&city=Москва").json()["entries"] == []
    assert second.get(search + "&meeting_format=offline").json()["entries"] == []
    assert [row["id"] for row in second.get("/api/community/opportunities?kind=projects").json()["entries"]] == [project["id"]]
    assert [row["id"] for row in first.get("/api/community/feed/mine?opportunity_kind=mentoring").json()["entries"]] == [approved["id"]]
    feed = second.get("/api/community/feed?kind=mentoring").json()["entries"]
    assert {row["id"] for row in feed} == {approved["id"], plain["id"]}
    assert "opportunity" not in next(row for row in feed if row["id"] == plain["id"])
    assert mutate(second, "POST", "/api/community/connections", {
        **connection_payload, "purpose": "projects"
    }).status_code == 404
    assert mutate(second, "POST", "/api/community/connections", {
        **connection_payload, "opportunity_id": plain["id"]
    }).status_code == 404
    assert mutate(clients["employer"], "POST", "/api/community/connections", {
        **connection_payload, "public_id": peer["public_id"]
    }).status_code == 404
    connected = mutate(second, "POST", "/api/community/connections", connection_payload)
    assert connected.status_code == 200, connected.text
    connection = connected.json()["connection"]
    assert connection["status"] == "pending" and connection["purpose"] == "mentoring"
    assert mutate(second, "POST", "/api/community/connections", connection_payload).json()["connection"]["id"] == connection["id"]
    assert mutate(first, "DELETE", "/api/community/feed/" + approved["id"],
                  {"expected_version": approved["version"]}).status_code == 200
    assert second.get(search).json()["entries"] == []
    assert mutate(second, "POST", "/api/community/connections", connection_payload).status_code == 404
    assert second.get("/api/community/connections/" + connection["id"]).status_code == 200
    exported = first.get("/api/account/data-export").json()["sections"]["my_community_opportunities"]
    assert exported == [{"entry_id": approved["id"], **offer}]
    with database(app.state.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM community_opportunities").fetchone()[0] == 2


def test_opportunities_follow_profile_privacy_and_pagination(community):
    app, clients, ids = community
    first, second, admin = clients["first"], clients["second"], clients["admin"]
    publish(clients, "first")
    profile = publish(clients, "second", city="Москва")
    project = {"intent": "join", "meeting_format": "offline", "commitment": "one_off"}
    approved = moderate_feed(admin, submit_feed(second, kind="projects", opportunity=project))
    search = "/api/community/opportunities?kind=projects&intent=join"
    with database(app.state.db_path) as db:
        for index in range(21):
            entry = uuid4().hex
            db.execute(
                """INSERT INTO community_feed_entries(
                   id,author_id,client_key,kind,title,body,status,consent_at,consent_version,
                   published_at,created_at,updated_at) VALUES(?,?,?,'projects',?,?,'published',
                   '2026-01-01','test','2026-01-02','2026-01-01','2026-01-02')""",
                (entry, ids["second"], uuid4().hex, "Проект", "Совместная работа"),
            )
            db.execute("INSERT INTO community_opportunities VALUES(?,'join','offline','one_off')", (entry,))
    page1 = first.get(search).json()
    page2 = first.get(search + "&page=2").json()
    assert len(page1["entries"]) == 20 and page1["has_more"]
    assert len(page2["entries"]) == 2 and not page2["has_more"]
    assert not ({row["id"] for row in page1["entries"]} & {row["id"] for row in page2["entries"]})
    connection = connect(clients, profile["public_id"])
    assert mutate(first, "POST", "/api/community/connections/" + connection["id"] + "/block").status_code == 200
    assert first.get(search).json()["entries"] == []
    assert mutate(first, "POST", "/api/community/connections", {
        "public_id": profile["public_id"], "purpose": "projects", "opportunity_id": approved["id"]
    }).status_code == 404
    assert mutate(second, "POST", "/api/account/privacy-requests", {"kind": "stop_processing"}).status_code == 201
    assert clients["outsider"].get(search).json()["entries"] == []


def test_saved_entries_are_private_and_hidden_content_never_reappears(community):
    app, clients, ids = community
    first, second, admin = clients["first"], clients["second"], clients["admin"]
    profile = publish(clients, "first")
    publish(clients, "second")
    pending = submit_feed(first, title="Закрытая тема")
    root = moderate_feed(admin, submit_feed(first, title="Полезный материал"))
    comment = moderate_feed(admin, submit_feed(first, kind="comment", parent_id=root["id"], title=""))
    saved = "/api/community/feed/saved"
    assert clients["visitor"].get(saved).status_code == 401
    assert admin.get(saved).status_code == 403
    assert mutate(second, "PUT", saved + "/" + pending["id"]).status_code == 404
    assert mutate(second, "PUT", saved + "/" + comment["id"]).status_code == 404
    target = saved + "/" + root["id"]
    assert mutate(second, "PUT", target).json() == {"entry_id": root["id"], "saved": True}
    assert mutate(second, "PUT", target).status_code == 200
    record = second.get(saved).json()["records"][0]
    assert record["entry"]["title"] == root["title"]
    assert second.get("/api/community/feed").json()["saved_entry_ids"] == [root["id"]]
    assert first.get(saved).json()["records"] == []
    assert clients["outsider"].get(saved).json()["records"] == []
    assert first.get("/api/community/feed").json()["saved_entry_ids"] == []
    assert len(second.get("/api/account/data-export").json()["sections"]["my_community_saved_entries"]) == 1
    assert first.get("/api/account/data-export").json()["sections"]["my_community_saved_entries"] == []
    assert mutate(clients["outsider"], "DELETE", target).status_code == 200
    assert len(second.get(saved).json()["records"]) == 1
    assert mutate(first, "DELETE", "/api/community/feed/" + root["id"], {
        "expected_version": root["version"]
    }).status_code == 200
    unavailable = second.get(saved).json()["records"][0]
    assert unavailable == {"entry_id": root["id"], "created_at": record["created_at"], "entry": None}
    assert mutate(second, "PUT", target).status_code == 404
    assert mutate(second, "DELETE", target).status_code == 200
    assert mutate(second, "DELETE", target).status_code == 200
    assert second.get(saved).json()["records"] == []
    assert profile["public_id"]


def test_explicit_discovery_preferences_and_matches_respect_privacy(community):
    app, clients, ids = community
    first, second, outsider, admin = (clients[key] for key in
        ("first", "second", "outsider", "admin"))
    profile = publish(clients, "first", headline="Наставник по складскому учёту",
                      city="Подольск", goal="mentoring")
    publish(clients, "second", city="Подольск", headline="Наставник склада")
    publish(clients, "outsider", headline="Специалист по бухгалтерии", skills="Бухгалтерский учёт",
            city="Москва", goal="projects")
    offer = {"intent": "offer", "meeting_format": "online", "commitment": "regular"}
    root = moderate_feed(admin, submit_feed(first, kind="mentoring", opportunity=offer,
                                            title="Передача опыта", body="Практическое обучение"))
    moderate_feed(admin, submit_feed(first, kind="mentoring"))
    moderate_feed(admin, submit_feed(second, kind="mentoring", opportunity=offer))
    url = "/api/community/recommendations"
    prefs = url + "/preferences"
    assert clients["visitor"].get(url).status_code == 401
    assert admin.get(url).status_code == 403
    initial = second.get(url).json()
    assert initial["settings"]["revision"] is None and initial["people"]["people"] == []
    assert initial["feed"]["entries"] == []
    assert mutate(second, "PUT", prefs, {}).status_code == 422
    assert mutate(second, "PUT", prefs, {"keyword": "test@example.invalid"}).status_code == 422
    saved = mutate(second, "PUT", prefs, {"keyword": "СКЛАД", "city": "подольск", "focus": "mentoring"})
    assert saved.status_code == 200, saved.text
    revision = saved.json()["settings"]["revision"]
    result = second.get(url).json()
    assert [row["public_id"] for row in result["people"]["people"]] == [profile["public_id"]]
    assert set(result["people"]["people"][0]) == set(PUBLIC_FIELDS)
    assert [row["id"] for row in result["feed"]["entries"]] == [root["id"]]
    assert result["settings"]["revision"] == revision
    assert first.get(url).json()["settings"]["revision"] is None
    assert outsider.get(url).json()["settings"]["revision"] is None
    assert mutate(second, "PUT", prefs, {"keyword": "другая тема"}).status_code == 409
    assert mutate(second, "DELETE", prefs, {"expected_revision": "stale"}).status_code == 409
    assert second.get("/api/account/data-export").json()["sections"]["my_community_discovery_preferences"][0]["keyword"] == "СКЛАД"
    assert first.get("/api/account/data-export").json()["sections"]["my_community_discovery_preferences"] == []
    saved_path = "/api/community/feed/saved/" + root["id"]
    assert mutate(second, "PUT", saved_path).status_code == 200
    connection = connect(clients, profile["public_id"], sender="second")
    assert mutate(second, "POST", "/api/community/connections/" + connection["id"] + "/block").status_code == 200
    hidden = second.get(url).json()
    assert hidden["people"]["people"] == [] and hidden["feed"]["entries"] == []
    assert second.get("/api/community/feed/saved").json()["records"][0]["entry"] is None
    cleared = mutate(second, "DELETE", prefs, {"expected_revision": revision})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["settings"]["revision"] is None
    assert second.get(url).json()["feed"]["entries"] == []
    assert len(second.get("/api/community/feed/saved").json()["records"]) == 1


def test_saved_pagination_and_linked_privacy_impact(community):
    from app.privacy_disposal import impact_preview

    app, clients, ids = community
    first, second, admin = clients["first"], clients["second"], clients["admin"]
    publish(clients, "first")
    with database(app.state.db_path) as db:
        for index in range(21):
            entry = uuid4().hex
            db.execute(
                """INSERT INTO community_feed_entries(
                   id,author_id,client_key,kind,title,body,status,consent_at,consent_version,
                   published_at,created_at,updated_at) VALUES(?,?,?,'experience',?,?,'published',
                   '2026-01-01','test','2026-01-02','2026-01-01','2026-01-02')""",
                (entry, ids["first"], uuid4().hex, "Совет", "Профессиональный опыт"),
            )
            db.execute("INSERT INTO community_saved_entries VALUES(?,?,?)",
                       (ids["second"], entry, f"2026-01-{index+1:02d}"))
    url = "/api/community/feed/saved"
    page1 = second.get(url).json()
    page2 = second.get(url + "?page=2").json()
    assert len(page1["records"]) == 20 and page1["has_more"]
    assert len(page2["records"]) == 1 and not page2["has_more"]
    assert all(row["entry"] is not None for row in page1["records"] + page2["records"])
    assert not ({row["entry_id"] for row in page1["records"]} & {row["entry_id"] for row in page2["records"]})
    request = mutate(first, "POST", "/api/account/privacy-requests", {"kind": "deletion"})
    assert request.status_code == 201, request.text
    assert all(row["entry"] is None for row in second.get(url).json()["records"])
    with database(app.state.db_path) as db:
        row = db.execute("SELECT request_key FROM privacy_rights_requests WHERE user_id=?", (ids["first"],)).fetchone()
        preview = impact_preview(db, row["request_key"])
        assert preview["counts"]["community_saved_entries_affected"] == 21
        assert preview["automatic_deletion"] is False


def portfolio_payload(**changes):
    return {"client_key": str(uuid4()), "kind": "project", "title": "Внедрение складского учёта",
            "period": "2020–2024", "contribution": "Разработал понятный порядок учёта и обучил коллег.",
            "result": "Снизили количество ошибок.", **changes}


def create_portfolio(client, **changes):
    response = mutate(client, "POST", "/api/community/portfolio", portfolio_payload(**changes))
    assert response.status_code == 200, response.text
    return response.json()["entry"]


def submit_portfolio(client, entry):
    response = mutate(client, "POST", "/api/community/portfolio/" + entry["id"] + "/submit",
                      {"expected_version": entry["version"], "publish_consent": True})
    assert response.status_code == 200, response.text
    return response.json()["entry"]


def approve_portfolio(admin, entry):
    response = mutate(admin, "PATCH", "/api/admin/community/portfolio/" + entry["id"],
                      {"expected_version": entry["version"], "decision": "approve"})
    assert response.status_code == 200, response.text
    return response.json()["entry"]


def test_portfolio_separate_drafts_consent_moderation_and_public_profile(community):
    app, clients, ids = community
    first, second, admin, visitor = (clients[key] for key in ("first", "second", "admin", "visitor"))
    url = "/api/community/portfolio"
    queue = "/api/admin/community/portfolio"
    assert visitor.get(url).status_code == 401
    assert clients["employer"].get(url).status_code == 403
    assert second.get(queue).status_code == 403
    assert first.get(url).json()["has_profile"] is False
    assert mutate(first, "POST", url, portfolio_payload()).status_code == 409
    draft_profile = save(first)
    assert first.get(url).json()["can_publish"] is False
    public_url = "/api/community/people/" + draft_profile["public_id"] + "/portfolio"
    page = "/people/" + draft_profile["public_id"]
    assert visitor.get(public_url).status_code == 404
    assert mutate(first, "POST", url, portfolio_payload(result="Пишите на test@example.invalid")).status_code == 422
    payload = portfolio_payload(contribution="Мой личный вклад. <img src=x onerror=window.portfolioXss=1>")
    response = mutate(first, "POST", url, payload)
    assert response.status_code == 200, response.text
    draft = response.json()["entry"]
    assert draft["status"] == "draft"
    assert mutate(first, "POST", url, payload).json()["entry"] == draft
    assert mutate(first, "POST", url, {**payload, "title": "Другой текст"}).status_code == 409
    assert second.get(url).json()["entries"] == []
    assert admin.get(queue).json()["entries"] == []
    assert mutate(admin, "PATCH", queue + "/" + draft["id"],
                  {"expected_version": draft["version"], "decision": "approve"}).status_code == 409
    assert mutate(first, "POST", url + "/" + draft["id"] + "/submit",
                  {"expected_version": draft["version"], "publish_consent": True}).status_code == 409
    profile = approve(admin, submit(first, draft_profile))
    assert first.get(url).json()["can_publish"] is True
    assert visitor.get(public_url).json()["entries"] == []
    assert draft["title"] not in visitor.get(page).text
    assert mutate(first, "POST", url + "/" + draft["id"] + "/submit",
                  {"expected_version": draft["version"], "publish_consent": False}).status_code == 400
    assert mutate(first, "POST", url + "/" + draft["id"] + "/submit",
                  {"expected_version": draft["version"], "publish_consent": "true"}).status_code == 422
    assert mutate(second, "DELETE", url + "/" + draft["id"] + "/publication",
                  {"expected_version": draft["version"]}).status_code == 404
    pending = submit_portfolio(first, draft)
    assert visitor.get(public_url).json()["entries"] == []
    assert admin.get(queue).json()["entries"][0]["id"] == draft["id"]
    published = approve_portfolio(admin, pending)
    assert published["status"] == "published"
    public = visitor.get(public_url)
    assert public.status_code == 200 and "no-store" in public.headers["cache-control"]
    entry = public.json()["entries"][0]
    assert set(entry) == {"id", "kind", "title", "period", "contribution", "result"}
    assert entry["id"] == draft["id"]
    html = visitor.get(page).text
    assert draft["title"] in html and "&lt;img" in html
    assert "<img src=x onerror=window.portfolioXss=1>" not in html
    assert "first@community.example.invalid" not in html
    assert "share-person" in html
    assert first.get("/api/community/profile").json()["profile"] == profile
    assert first.get("/api/account/data-export").json()["sections"]["my_community_portfolio"][0]["id"] == draft["id"]
    assert second.get("/api/account/data-export").json()["sections"]["my_community_portfolio"] == []
    assert mutate(first, "PUT", url + "/" + draft["id"],
                  {**{k: published[k] for k in ("kind", "title", "period", "contribution", "result")},
                   "expected_version": draft["version"]}).status_code == 409
    fields = {k: published[k] for k in ("kind", "title", "period", "contribution", "result")}
    edited = mutate(first, "PUT", url + "/" + draft["id"], {
        **fields, "result": "Новый результат работы", "expected_version": published["version"]})
    assert edited.status_code == 200, edited.text
    current = edited.json()["entry"]
    assert current["status"] == "draft" and current["consent_at"] is None
    assert visitor.get(public_url).json()["entries"] == []
    assert visitor.get(page).status_code == 200
    assert first.get("/api/community/profile").json()["profile"] == profile
    assert admin.get(queue).json()["entries"] == []
    assert admin.get(queue + "?status=published").json()["entries"] == []


def test_portfolio_parent_withdrawal_privacy_and_no_draft_profile_leak(community):
    app, clients, ids = community
    first, admin, visitor = (clients[key] for key in ("first", "admin", "visitor"))
    profile = publish(clients, "first")
    public_url = "/api/community/people/" + profile["public_id"] + "/portfolio"
    url = "/api/community/portfolio"
    queue = "/api/admin/community/portfolio"
    a = approve_portfolio(admin, submit_portfolio(first, create_portfolio(first)))
    b = submit_portfolio(first, create_portfolio(first, kind="achievement", title="Обучил команду"))
    draft = save(first, public_name="Непубличный черновик имени", headline="Непубличная профессия")
    assert visitor.get(public_url).status_code == 404
    pending = admin.get(queue).json()["entries"][0]
    assert pending["id"] == b["id"]
    assert pending["public_name"] is None and pending["headline"] is None
    assert mutate(admin, "PATCH", queue + "/" + b["id"],
                  {"expected_version": b["version"], "decision": "approve"}).status_code == 409
    profile = approve(admin, submit(first, draft))
    assert visitor.get(public_url).json()["entries"][0]["id"] == a["id"]
    b = approve_portfolio(admin, b)
    assert len(visitor.get(public_url).json()["entries"]) == 2
    response = mutate(first, "DELETE", "/api/community/profile/publication",
                      {"expected_version": profile["version"]})
    assert response.status_code == 200, response.text
    assert visitor.get(public_url).status_code == 404
    entries = first.get(url).json()["entries"]
    assert {entry["status"] for entry in entries} == {"hidden"}
    assert all(entry["consent_at"] is None for entry in entries)
    profile = approve(admin, submit(first, response.json()["profile"]))
    assert visitor.get(public_url).json()["entries"] == []
    a = next(entry for entry in entries if entry["id"] == a["id"])
    a = approve_portfolio(admin, submit_portfolio(first, a))
    assert len(visitor.get(public_url).json()["entries"]) == 1
    request = mutate(first, "POST", "/api/account/privacy-requests", {"kind": "deletion"})
    assert request.status_code == 201, request.text
    assert visitor.get(public_url).status_code == 404
    assert first.get(url).status_code == 200
    assert first.get(url).json()["restricted"] is True
    from app.privacy_disposal import impact_preview
    with database(app.state.db_path) as db:
        row = db.execute("SELECT request_key FROM privacy_rights_requests WHERE user_id=?",
                         (ids["first"],)).fetchone()
        preview = impact_preview(db, row["request_key"])
        assert preview["counts"]["community_portfolio_entries"] == 2
        assert preview["automatic_deletion"] is False


def reputation_payload(connection_id, **changes):
    return {"connection_id": connection_id, "client_key": str(uuid4()),
            "skill": "Обучение команды", "context": "Совместно готовили обучение новых сотрудников",
            "body": "Коллега понятно объясняет процессы и помогает закреплять знания.",
            "publish_consent": True, **changes}


def offer_reputation(client, connection_id, **changes):
    result = mutate(client, "POST", "/api/community/reputation", reputation_payload(connection_id, **changes))
    assert result.status_code == 200, result.text
    return result.json()["entry"]


def accept_reputation(client, entry):
    result = mutate(client, "POST", "/api/community/reputation/" + entry["id"] + "/respond",
                    {"expected_version": entry["version"], "decision": "accept", "publish_consent": True})
    assert result.status_code == 200, result.text
    return result.json()["entry"]


def approve_reputation(admin, entry):
    result = mutate(admin, "PATCH", "/api/admin/community/reputation/" + entry["id"],
                    {"expected_version": entry["version"], "decision": "approve"})
    assert result.status_code == 200, result.text
    return result.json()["entry"]


def test_reputation_requires_accepted_connection_two_consents_and_moderation(community):
    app, clients, ids = community
    first, second, outsider, admin, visitor = (
        clients[key] for key in ("first", "second", "outsider", "admin", "visitor"))
    a = publish(clients, "first", public_name="Автор рекомендации")
    b = publish(clients, "second", public_name="Коллега по проекту")
    publish(clients, "outsider")
    url = "/api/community/reputation"
    queue = "/api/admin/community/reputation"
    public = "/api/community/people/" + b["public_id"] + "/reputation"
    page = "/people/" + b["public_id"]
    connection = connect(clients, b["public_id"])
    cid = connection["id"]
    payload = reputation_payload(cid, body="Работает внимательно. <img src=x onerror=window.reputationXss=1>")
    assert visitor.get(url).status_code == 401
    assert clients["employer"].get(url).status_code == 403
    assert outsider.get(queue).status_code == 403
    assert mutate(first, "POST", url, payload).status_code == 409
    assert mutate(second, "POST", "/api/community/connections/" + cid + "/respond",
                  {"decision": "accept"}).status_code == 200
    assert mutate(outsider, "POST", url, payload).status_code == 404
    assert mutate(first, "POST", url, {**payload, "publish_consent": False}).status_code == 400
    assert mutate(first, "POST", url, {**payload, "publish_consent": "true"}).status_code == 422
    assert mutate(first, "POST", url, {**payload, "body": "Позвоните мне по номеру +79991234567"}).status_code == 422
    response = mutate(first, "POST", url, payload)
    assert response.status_code == 200, response.text
    offer = response.json()["entry"]
    assert offer["status"] == "offered"
    assert mutate(first, "POST", url, payload).json()["entry"] == offer
    assert mutate(first, "POST", url, reputation_payload(cid)).status_code == 409
    assert outsider.get(url).json()["entries"] == []
    assert second.get(url).json()["entries"][0]["id"] == offer["id"]
    assert first.get(url + "?direction=outgoing").json()["entries"][0]["id"] == offer["id"]
    assert admin.get(queue).json()["entries"] == []
    assert visitor.get(public).json()["entries"] == []
    assert offer["skill"] not in visitor.get(page).text
    decision = {"expected_version": offer["version"], "decision": "accept", "publish_consent": True}
    path = url + "/" + offer["id"]
    assert mutate(first, "POST", path + "/respond", decision).status_code == 403
    assert mutate(outsider, "POST", path + "/respond", decision).status_code == 404
    assert mutate(second, "POST", path + "/respond", {**decision, "publish_consent": False}).status_code == 400
    assert mutate(admin, "PATCH", queue + "/" + offer["id"],
                  {"expected_version": offer["version"], "decision": "approve"}).status_code == 409
    pending = accept_reputation(second, offer)
    assert pending["status"] == "pending"
    assert visitor.get(public).json()["entries"] == []
    assert admin.get(queue).json()["entries"][0]["id"] == offer["id"]
    approved = approve_reputation(admin, pending)
    result = visitor.get(public)
    assert result.status_code == 200 and "no-store" in result.headers["cache-control"]
    entry = result.json()["entries"][0]
    assert set(entry) == {"id", "skill", "context", "body", "author_public_id", "author_public_name"}
    assert entry["author_public_id"] == a["public_id"]
    html = visitor.get(page).text
    assert offer["skill"] in html and "&lt;img" in html
    assert "<img src=x onerror=window.reputationXss=1>" not in html
    assert "first@community.example.invalid" not in html
    assert first.get("/api/account/data-export").json()["sections"]["my_written_recommendations"][0]["id"] == offer["id"]
    assert second.get("/api/account/data-export").json()["sections"]["my_received_recommendations"][0]["id"] == offer["id"]
    assert outsider.get("/api/account/data-export").json()["sections"]["my_received_recommendations"] == []
    assert mutate(outsider, "DELETE", path + "/publication",
                  {"expected_version": approved["version"]}).status_code == 404
    assert mutate(first, "DELETE", path + "/publication",
                  {"expected_version": offer["version"]}).status_code == 409
    withdrawn = mutate(first, "DELETE", path + "/publication", {"expected_version": approved["version"]})
    assert withdrawn.status_code == 200, withdrawn.text
    assert withdrawn.json()["entry"]["status"] == "hidden"
    assert visitor.get(public).json()["entries"] == []
    assert mutate(first, "POST", url, reputation_payload(cid)).status_code == 409
    assert visitor.get(page).status_code == 200


def test_reputation_decline_revision_block_and_profile_privacy(community):
    app, clients, ids = community
    first, second, outsider, admin, visitor = (
        clients[key] for key in ("first", "second", "outsider", "admin", "visitor"))
    a = publish(clients, "first", public_name="Автор первой рекомендации")
    b = publish(clients, "second", public_name="Коллега по обмену опытом")
    c = publish(clients, "outsider")
    url = "/api/community/reputation"
    queue = "/api/admin/community/reputation"
    public = "/api/community/people/" + b["public_id"] + "/reputation"
    cid = connect(clients, b["public_id"])["id"]
    assert mutate(second, "POST", "/api/community/connections/" + cid + "/respond",
                  {"decision": "accept"}).status_code == 200
    offered = offer_reputation(first, cid)
    pending = accept_reputation(second, offered)
    rejected = mutate(admin, "PATCH", queue + "/" + pending["id"],
                      {"expected_version": pending["version"], "decision": "reject",
                       "reason": "Уточните описание совместной работы"})
    assert rejected.status_code == 200, rejected.text
    revised = offer_reputation(first, cid, skill="Организация обучения")
    assert revised["id"] == offered["id"] and revised["status"] == "offered"
    assert revised["recipient_consent_at"] is None
    approved = approve_reputation(admin, accept_reputation(second, revised))
    reverse = offer_reputation(second, cid)
    declined = mutate(first, "POST", url + "/" + reverse["id"] + "/respond",
                      {"expected_version": reverse["version"], "decision": "decline"})
    assert declined.status_code == 200, declined.text
    assert mutate(second, "POST", url, reputation_payload(cid)).status_code == 409
    draft = save(first, public_name="Непубличное имя черновика")
    assert visitor.get(public).json()["entries"] == []
    assert second.get(url).json()["entries"][0]["counterpart_public_name"] is None
    assert admin.get(queue + "?status=published").json()["entries"] == []
    a = approve(admin, submit(first, draft))
    assert visitor.get(public).json()["entries"][0]["id"] == approved["id"]
    assert mutate(second, "POST", "/api/community/connections/" + cid + "/block").status_code == 200
    assert visitor.get(public).json()["entries"] == []
    assert second.get(url).json()["entries"][0]["status"] == "hidden"
    other = connect(clients, c["public_id"])["id"]
    assert mutate(outsider, "POST", "/api/community/connections/" + other + "/respond",
                  {"decision": "accept"}).status_code == 200
    second_record = approve_reputation(admin, accept_reputation(outsider, offer_reputation(first, other)))
    other_public = "/api/community/people/" + c["public_id"] + "/reputation"
    assert visitor.get(other_public).json()["entries"][0]["id"] == second_record["id"]
    withdrawn = mutate(first, "DELETE", "/api/community/profile/publication",
                       {"expected_version": a["version"]})
    assert withdrawn.status_code == 200, withdrawn.text
    assert visitor.get(other_public).json()["entries"] == []
    assert outsider.get(url).json()["entries"][0]["status"] == "hidden"
    a = approve(admin, submit(first, withdrawn.json()["profile"]))
    assert visitor.get(other_public).json()["entries"] == []
    request = mutate(first, "POST", "/api/account/privacy-requests", {"kind": "deletion"})
    assert request.status_code == 201, request.text
    assert first.get(url).status_code == 200
    assert first.get(url).json()["restricted"] is True
    from app.privacy_disposal import impact_preview
    with database(app.state.db_path) as db:
        row = db.execute("SELECT request_key FROM privacy_rights_requests WHERE user_id=?",
                         (ids["first"],)).fetchone()
        preview = impact_preview(db, row["request_key"])
        assert preview["counts"]["community_recommendations"] == 3
        assert preview["automatic_deletion"] is False


def test_recommendation_and_portfolio_withdrawal_remain_available_under_privacy_restriction(community):
    app, clients, ids = community
    first, second, admin, visitor = (clients[k] for k in ("first", "second", "admin", "visitor"))
    a = publish(clients, "first")
    b = publish(clients, "second", public_name="Коллега")
    cid = connect(clients, b["public_id"])["id"]
    assert mutate(second, "POST", "/api/community/connections/" + cid + "/respond",
                  {"decision": "accept"}).status_code == 200
    entry = approve_reputation(admin, accept_reputation(second, offer_reputation(first, cid)))
    portfolio = approve_portfolio(admin, submit_portfolio(first, create_portfolio(first)))
    public = "/api/community/people/" + b["public_id"] + "/reputation"
    assert visitor.get(public).json()["entries"][0]["id"] == entry["id"]
    request = mutate(first, "POST", "/api/account/privacy-requests", {"kind": "stop_processing"})
    assert request.status_code == 201, request.text
    assert visitor.get(public).json()["entries"] == []
    assert mutate(first, "POST", "/api/community/reputation", reputation_payload(cid)).status_code == 409
    history = first.get("/api/community/reputation?direction=outgoing")
    assert history.status_code == 200 and history.json()["restricted"] is True
    assert history.json()["entries"][0]["id"] == entry["id"]
    assert history.json()["entries"][0]["version"] == entry["version"]
    own = first.get("/api/community/portfolio")
    assert own.status_code == 200 and own.json()["restricted"] is True
    assert own.json()["entries"][0]["id"] == portfolio["id"]
    withdrawn = mutate(first, "DELETE", "/api/community/reputation/" + entry["id"] + "/publication",
                       {"expected_version": entry["version"]})
    assert withdrawn.status_code == 200, withdrawn.text
    assert withdrawn.json()["entry"]["status"] == "hidden"
    assert withdrawn.json()["entry"]["author_consent_at"] is None
    assert withdrawn.json()["entry"]["recipient_consent_at"] is None
    hidden = mutate(first, "DELETE", "/api/community/portfolio/" + portfolio["id"] + "/publication",
                    {"expected_version": portfolio["version"]})
    assert hidden.status_code == 200, hidden.text
    assert hidden.json()["entry"]["consent_at"] is None
    # Simulate resolution of the privacy request in the isolated DB. Neither
    # withdrawn publication may reappear when the temporary restriction ends.
    with database(app.state.db_path) as db:
        db.execute("UPDATE privacy_rights_requests SET status='declined' WHERE user_id=?", (ids["first"],))
    assert visitor.get(public).json()["entries"] == []
    assert visitor.get("/api/community/people/" + a["public_id"] + "/portfolio").json()["entries"] == []


def test_groups_private_membership_and_moderated_discussions(community):
    app, clients, ids = community
    first, second, employer, admin, visitor = (
        clients[k] for k in ("first", "second", "employer", "admin", "visitor"))
    groups, feed = "/api/community/groups", "/api/community/feed"
    engineering = groups + "/engineering/membership"
    sales = groups + "/sales/membership"
    assert visitor.get(groups).status_code == 401
    catalog = first.get(groups).json()
    assert len(catalog["groups"]) == 15 and catalog["can_join"]
    assert all(set(item) == {"slug", "name", "description", "joined", "category", "conversation_starters"} for item in catalog["groups"])
    assert len([item for item in catalog["groups"] if item["category"] == "professional"]) == 8
    assert len([item for item in catalog["groups"] if item["category"] == "club"]) == 7
    assert not employer.get(groups).json()["can_join"]
    assert mutate(employer, "PUT", engineering).status_code == 403
    assert mutate(first, "PUT", groups + "/unknown/membership").status_code == 404
    joined = mutate(first, "PUT", engineering)
    assert joined.status_code == 200 and joined.json()["group"]["joined"]
    assert mutate(first, "PUT", engineering).json() == joined.json()
    assert all(not item["joined"] for item in second.get(groups).json()["groups"])
    assert mutate(first, "POST", feed, feed_payload(group_slug="engineering")).status_code == 403
    publish(clients, "first")
    publish(clients, "second")
    assert mutate(first, "POST", feed, feed_payload(group_slug="sales")).status_code == 403
    assert mutate(first, "POST", feed, feed_payload(group_slug="unknown")).status_code == 404
    assert mutate(first, "PUT", sales).status_code == 200
    payload = feed_payload(group_slug="engineering", title="Практика производства")
    posted = mutate(first, "POST", feed, payload)
    assert posted.status_code == 200, posted.text
    entry = posted.json()["entry"]
    assert entry["group_slug"] == "engineering" and entry["status"] == "pending"
    assert mutate(first, "POST", feed, payload).json()["entry"] == entry
    assert mutate(first, "POST", feed, {**payload, "group_slug": "sales"}).status_code == 409
    assert second.get(feed + "?group_slug=engineering").json()["entries"] == []
    assert admin.get("/api/admin/community/feed").json()["entries"][0]["group_slug"] == "engineering"
    published = moderate_feed(admin, entry)
    general = moderate_feed(admin, submit_feed(first, title="Общая тема"))
    sales_post = moderate_feed(admin, submit_feed(first, group_slug="sales", title="Клиентский опыт"))
    assert {item["id"] for item in second.get(feed).json()["entries"]} == {entry["id"], general["id"], sales_post["id"]}
    scoped = second.get(feed + "?group_slug=engineering")
    assert scoped.status_code == 200 and "no-store" in scoped.headers["cache-control"]
    assert [item["id"] for item in scoped.json()["entries"]] == [entry["id"]]
    assert scoped.json()["entries"][0]["group_name"] == "Инженерия и производство"
    assert second.get(feed + "?group_slug=unknown").status_code == 404
    assert employer.get(feed + "?group_slug=engineering").json()["entries"][0]["id"] == entry["id"]
    discussion = feed + "/" + entry["id"] + "/comments"
    assert second.get(discussion).json()["can_comment"] is False
    comment = feed_payload(parent_id=entry["id"], kind="comment", title="", body="Практический вопрос")
    assert mutate(second, "POST", feed, comment).status_code == 403
    assert mutate(second, "PUT", engineering).status_code == 200
    assert second.get(discussion).json()["can_comment"] is True
    assert mutate(second, "POST", feed, {**comment, "group_slug": "sales"}).status_code == 422
    reply = mutate(second, "POST", feed, comment)
    assert reply.status_code == 200, reply.text
    reply = reply.json()["entry"]
    assert reply["group_slug"] == "engineering"
    moderate_feed(admin, reply)
    assert first.get(discussion).json()["entries"][0]["id"] == reply["id"]
    assert first.get(discussion).json()["entries"][0]["group_slug"] == "engineering"
    assert [item["id"] for item in second.get(feed + "/mine?group_slug=engineering").json()["entries"]] == [reply["id"]]
    pending_reply = submit_feed(second, parent_id=entry["id"], kind="comment", title="", body="Вопрос перед выходом из группы")
    assert mutate(second, "DELETE", engineering).json()["group"]["joined"] is False
    denied = mutate(admin, "PATCH", "/api/admin/community/feed/" + pending_reply["id"],
                    {"expected_version": pending_reply["version"], "decision": "approve", "reason": ""})
    assert denied.status_code == 409
    assert second.get(discussion).json()["can_comment"] is False
    assert len(second.get(discussion).json()["entries"]) == 1
    assert mutate(second, "POST", feed, {**comment, "client_key": str(uuid4())}).status_code == 403
    export = first.get("/api/account/data-export").json()["sections"]
    assert {item["group_slug"] for item in export["my_community_groups"]} == {"engineering", "sales"}
    assert {item["group_slug"] for item in export["my_community_feed"]} == {None, "engineering", "sales"}
    assert second.get("/api/account/data-export").json()["sections"]["my_community_groups"] == []
    request = mutate(first, "POST", "/api/account/privacy-requests", {"kind": "stop_processing"})
    assert request.status_code == 201
    assert second.get(feed + "?group_slug=engineering").json()["entries"] == []
    restricted = first.get(groups)
    assert restricted.status_code == 200
    assert restricted.json()["can_join"] is False
    assert restricted.json()["can_read"] is False
    assert {item["slug"] for item in restricted.json()["groups"]} == {"engineering", "sales"}
    assert first.get(feed + "?group_slug=engineering").status_code == 403
    assert mutate(first, "PUT", engineering).status_code == 409
    assert mutate(first, "DELETE", engineering).status_code == 200
    assert [item["slug"] for item in first.get(groups).json()["groups"]] == ["sales"]
    from app.privacy_disposal import impact_preview
    with database(app.state.db_path) as db:
        row = db.execute("SELECT request_key FROM privacy_rights_requests WHERE user_id=?",
                         (ids["first"],)).fetchone()
        preview = impact_preview(db, row["request_key"])
        assert preview["counts"]["community_group_memberships"] == 1
        assert preview["counts"]["community_group_posts"] == 2


def test_profile_share_visibility_matches_public_routes_under_restriction(community):
    app, clients, ids = community
    first, visitor = clients["first"], clients["visitor"]
    own = "/api/community/profile"
    assert first.get(own).json()["public_visible"] is False
    profile = publish(clients, "first")
    public = "/people/" + profile["public_id"]
    assert first.get(own).json()["public_visible"] is True
    assert visitor.get(public).status_code == 200
    assert mutate(first, "POST", "/api/account/privacy-requests", {"kind": "stop_processing"}).status_code == 201
    restricted = first.get(own).json()
    assert restricted["profile"]["status"] == "published"
    assert restricted["public_visible"] is False
    assert visitor.get(public).status_code == 404
    with database(app.state.db_path) as db:
        db.execute("UPDATE privacy_rights_requests SET status='declined' WHERE user_id=?", (ids["first"],))
    assert first.get(own).json()["public_visible"] is True
    assert visitor.get(public).status_code == 200


AUTHOR_BODY = "## Постановка рабочей задачи\nМы разбирали типичные ошибки при подготовке новых сотрудников. Сначала составили список операций и описали, на что нужно обращать внимание во время работы.\n\n## Практический результат\nСотрудники получили понятную последовательность шагов. Теперь наставнику проще объяснять процесс, а новичок может сверить результат с учебным примером."


def author_payload(**changes):
    return {"kind": "case", "title": "Как организовать обучение новых сотрудников",
            "description": "Практический пример подготовки учебных материалов для команды.",
            "body_text": AUTHOR_BODY, "topics": ["education", "management"], **changes}


def test_author_articles_require_consent_and_editorial_review(community):
    import hashlib
    app, clients, ids = community
    first, second, admin, visitor, employer = (
        clients[key] for key in ("first", "second", "admin", "visitor", "employer"))
    url = "/api/community/author-articles"
    queue = "/api/admin/community/author-articles"
    payload = author_payload(client_key=str(uuid4()))
    assert visitor.get(url).status_code == 401
    assert employer.get(url).status_code == 403
    assert first.get(queue).status_code == 403
    assert mutate(first, "POST", url, payload).status_code == 409
    profile = save(first)
    assert mutate(first, "POST", url, {**payload, "body_text": AUTHOR_BODY + " mail@example.invalid"}).status_code == 422
    assert mutate(first, "POST", url, {**payload, "topics": ["unsupported"]}).status_code == 422
    assert mutate(first, "POST", url, {**payload, "body_text": "Нет разделов " * 30}).status_code == 422
    created = mutate(first, "POST", url, payload)
    assert created.status_code == 200, created.text
    draft = created.json()["entry"]
    assert draft["status"] == "draft" and draft["public_path"] is None
    assert mutate(first, "POST", url, payload).json()["entry"] == draft
    assert mutate(first, "POST", url, {**payload, "title": "Другой текст статьи"}).status_code == 409
    key = draft["id"]
    path = "/journal/author-" + key
    item = url + "/" + key
    decision = queue + "/" + key
    assert visitor.get(path).status_code == 404
    assert "author-" + key not in visitor.get("/journal").text
    assert "author-" + key not in visitor.get("/sitemap.xml").text
    assert second.get(url).json()["entries"] == []
    assert admin.get(queue).json()["entries"] == []
    assert mutate(second, "PUT", item, author_payload(expected_version=draft["version"])).status_code == 404
    assert mutate(first, "POST", item + "/submit",
                  {"expected_version": draft["version"], "publish_consent": True}).status_code == 409
    profile = approve(admin, submit(first, profile))
    assert mutate(first, "POST", item + "/submit",
                  {"expected_version": draft["version"], "publish_consent": False}).status_code == 400
    pending = mutate(first, "POST", item + "/submit",
                     {"expected_version": draft["version"], "publish_consent": True})
    assert pending.status_code == 200, pending.text
    pending = pending.json()["entry"]
    assert pending["status"] == "pending"
    assert visitor.get(path).status_code == 404
    assert admin.get(queue).json()["entries"][0]["id"] == key
    assert mutate(second, "PATCH", decision, {"expected_version": pending["version"], "decision": "approve"}).status_code == 403
    assert mutate(admin, "PATCH", decision, {"expected_version": draft["version"], "decision": "approve"}).status_code == 409
    rejected = mutate(admin, "PATCH", decision, {"expected_version": pending["version"],
                      "decision": "reject", "reason": "Добавьте практический результат"})
    assert rejected.status_code == 200, rejected.text
    rejected = rejected.json()["entry"]
    assert rejected["consent_at"] is None and rejected["status"] == "rejected"
    edited = mutate(first, "PUT", item, author_payload(expected_version=rejected["version"],
                    body_text=AUTHOR_BODY + " <img src=x onerror=window.authorXss=1>"))
    assert edited.status_code == 200, edited.text
    edited = edited.json()["entry"]
    pending = mutate(first, "POST", item + "/submit",
                     {"expected_version": edited["version"], "publish_consent": True}).json()["entry"]
    result = mutate(admin, "PATCH", decision, {"expected_version": pending["version"], "decision": "approve"})
    assert result.status_code == 200, result.text
    published = result.json()["entry"]
    assert published["status"] == "published" and published["public_path"] == path
    live = visitor.get(path)
    assert live.status_code == 200 and live.headers["cache-control"] == "no-store"
    assert 'href="/people/' + profile["public_id"] + '"' in live.text
    assert "Автор сообщества" in live.text and profile["public_name"] in live.text
    assert "&lt;img" in live.text and "<img src=x" not in live.text
    assert "first@community.example.invalid" not in live.text
    assert path in visitor.get("/journal").text
    assert path in visitor.get("/journal/guide/personal").text
    assert path in visitor.get("/sitemap.xml").text
    assert visitor.get("/api/public/journal/manifest").json()["pages"][path] == hashlib.sha256(live.content).hexdigest()
    assert admin.get("/api/admin/journal/author-" + key).status_code == 404
    export = first.get("/api/account/data-export").json()["sections"]
    assert export["my_author_articles"][0]["id"] == key
    assert second.get("/api/account/data-export").json()["sections"]["my_author_articles"] == []
    assert mutate(first, "POST", "/api/account/privacy-requests", {"kind": "stop_processing"}).status_code == 201
    assert visitor.get(path).status_code == 404
    assert path not in visitor.get("/journal").text
    assert admin.get(queue + "?status=published").json()["entries"] == []
    history = first.get(url).json()
    assert history["restricted"] is True and history["entries"][0]["public_path"] is None
    assert mutate(first, "PUT", item, author_payload(expected_version=published["version"])).status_code == 409
    assert mutate(second, "DELETE", item + "/publication", {"expected_version": published["version"]}).status_code == 404
    hidden = mutate(first, "DELETE", item + "/publication", {"expected_version": published["version"]})
    assert hidden.status_code == 200, hidden.text
    assert hidden.json()["entry"]["consent_at"] is None
    from app.privacy_disposal import impact_preview
    with database(app.state.db_path) as db:
        row = db.execute("SELECT request_key FROM privacy_rights_requests WHERE user_id=?", (ids["first"],)).fetchone()
        assert impact_preview(db, row["request_key"])["counts"]["community_author_articles"] == 1
        db.execute("UPDATE privacy_rights_requests SET status='declined' WHERE user_id=?", (ids["first"],))
    assert visitor.get(path).status_code == 404
    assert path not in visitor.get("/api/public/journal/manifest").json()["pages"]
    assert first.get(url).json()["entries"][0]["status"] == "hidden"


def test_author_material_reconsent_after_profile_changes(community):
    app, clients, ids = community
    first, admin, visitor = (clients[key] for key in ("first", "admin", "visitor"))
    profile = publish(clients, "first")
    url = "/api/community/author-articles"
    created = mutate(first, "POST", url, author_payload(client_key=str(uuid4()), kind="learning"))
    assert created.status_code == 200, created.text
    item = created.json()["entry"]
    own = url + "/" + item["id"]
    public = "/journal/author-" + item["id"]
    review = "/api/admin/community/author-articles/" + item["id"]
    pending = mutate(first, "POST", own + "/submit",
                     {"expected_version": item["version"], "publish_consent": True}).json()["entry"]
    published = mutate(admin, "PATCH", review,
                       {"expected_version": pending["version"], "decision": "approve"})
    assert published.status_code == 200, published.text
    assert public in visitor.get("/journal/guide/learning").text
    draft = save(first, public_name="Новое публичное имя")
    assert visitor.get(public).status_code == 404
    assert first.get(url).json()["entries"][0]["status"] == "hidden"
    profile = approve(admin, submit(first, draft))
    assert visitor.get(public).status_code == 404
    current = first.get(url).json()["entries"][0]
    pending = mutate(first, "POST", own + "/submit",
                     {"expected_version": current["version"], "publish_consent": True}).json()["entry"]
    approved = mutate(admin, "PATCH", review,
                      {"expected_version": pending["version"], "decision": "approve"})
    assert approved.status_code == 200, approved.text
    assert "Новое публичное имя" in visitor.get(public).text
    withdrawn = mutate(first, "DELETE", "/api/community/profile/publication", {"expected_version": profile["version"]})
    assert withdrawn.status_code == 200, withdrawn.text
    assert first.get(url).json()["entries"][0]["consent_at"] is None
    assert visitor.get(public).status_code == 404


COURSE_DRAFT = {
    "title": "Учебный курс по работе с таблицами",
    "description": "Научитесь создавать понятные таблицы и проверять исходные данные.",
    "audience": "Для начинающих пользователей таблиц",
    "outcomes": ["Подготовить таблицу с исходными данными"],
    "lessons": [{
        "slug": "first-lesson", "title": "Первый урок", "minutes": 15,
        "goal": "Научиться проверять данные в таблице",
        "sections": [["Исходные данные", "Проверьте все исходные значения и единицы измерения."]],
        "example": "В учебной таблице три строки с условными числами.",
        "practice": "Создайте таблицу на вымышленных данных и проверьте итог.",
        "questions": [{"text": "Что нужно сделать сначала?", "options": ["Проверить данные", "Удалить данные"],
                       "correct": 0, "feedback": "Проверка помогает избежать ошибок."}],
    }],
}


def test_course_builder_private_draft_review_and_published_snapshot(community):
    from copy import deepcopy
    app, clients, ids = community
    first, second, admin, visitor, employer = (
        clients[key] for key in ("first", "second", "admin", "visitor", "employer"))
    url = "/api/community/courses"
    assert visitor.get(url).status_code == 401
    assert employer.get(url).status_code == 403
    assert mutate(first, "POST", url, {"client_key": str(uuid4())}).status_code == 409
    profile = publish(clients, "first")
    key = str(uuid4())
    response = mutate(first, "POST", url, {"client_key": key})
    assert response.status_code == 200, response.text
    draft = response.json()["course"]
    slug = draft["slug"]
    own = url + "/" + slug
    public = "/academy/" + slug
    review = "/api/admin/community/courses/" + slug
    assert draft["state"] == "draft" and draft["issues"]
    assert mutate(first, "POST", url, {"client_key": key}).json()["course"]["slug"] == slug
    assert visitor.get(public).status_code == 404
    assert second.get(own).status_code == 404
    assert admin.get(own).status_code == 404
    assert mutate(first, "POST", own + "/submit",
                  {"expected_version": draft["version"], "publish_consent": True}).status_code == 422
    data = deepcopy(COURSE_DRAFT)
    invalid = deepcopy(data)
    invalid["lessons"][0]["questions"][0]["correct"] = None
    saved = mutate(first, "PUT", own, {**invalid, "expected_version": draft["version"]})
    assert saved.status_code == 200 and saved.json()["course"]["issues"]
    draft = saved.json()["course"]
    invalid["lessons"].append(invalid["lessons"][0])
    assert mutate(first, "PUT", own, {**invalid, "expected_version": draft["version"]}).status_code == 422
    assert mutate(first, "PUT", own, {**data, "title": "Контакт name@example.invalid",
                                     "expected_version": draft["version"]}).status_code == 422
    saved = mutate(first, "PUT", own, {**data, "expected_version": draft["version"]})
    assert saved.status_code == 200, saved.text
    draft = saved.json()["course"]
    assert not draft["issues"]
    assert mutate(first, "PUT", own, {**data, "expected_version": draft["version"] - 1}).status_code == 409
    assert mutate(first, "POST", own + "/submit",
                  {"expected_version": draft["version"], "publish_consent": False}).status_code == 400
    pending = mutate(first, "POST", own + "/submit",
                     {"expected_version": draft["version"], "publish_consent": True}).json()["course"]
    assert pending["state"] == "pending"
    assert visitor.get(public).status_code == 404
    assert admin.get(url + "?view=review").json()["courses"][0]["slug"] == slug
    assert admin.get(own).json()["course"]["draft"] == data
    assert mutate(second, "PATCH", review, {"expected_version": pending["version"], "decision": "approve"}).status_code == 403
    assert mutate(admin, "PUT", own, {**data, "expected_version": pending["version"]}).status_code == 404
    approved = mutate(admin, "PATCH", review, {"expected_version": pending["version"], "decision": "approve"})
    assert approved.status_code == 200, approved.text
    published = first.get(own).json()["course"]
    assert published["has_publication"] and published["state"] == "published"
    assert data["title"] in visitor.get(public).text
    assert profile["public_name"] in visitor.get(public).text
    assert visitor.get(public + "/first-lesson").status_code == 200
    assert "first@community.example.invalid" not in visitor.get(public).text
    manifest = visitor.get("/api/public/journal/manifest").json()
    assert manifest["academy_courses"][slug] == ["first-lesson"]
    assert public + "/first-lesson" in manifest["pages"]
    assert public + "/first-lesson" in visitor.get("/sitemap.xml").text

    data["title"] = "Новая версия учебного курса"
    data["lessons"][0]["sections"][0][1] += " <img src=x onerror=window.courseXss=1>"
    changed = mutate(first, "PUT", own, {**data, "expected_version": published["version"]}).json()["course"]
    assert changed["state"] == "draft" and changed["has_publication"]
    assert data["title"] not in visitor.get(public).text
    assert admin.get(own).json()["course"]["draft"]["title"] != data["title"]
    pending = mutate(first, "POST", own + "/submit",
                     {"expected_version": changed["version"], "publish_consent": True}).json()["course"]
    rejected = mutate(admin, "PATCH", review, {"expected_version": pending["version"],
                      "decision": "reject", "reason": "Проверьте пример"})
    assert rejected.status_code == 200
    changed = first.get(own).json()["course"]
    assert changed["state"] == "rejected" and changed["has_publication"]
    assert data["title"] not in visitor.get(public).text
    pending = mutate(first, "POST", own + "/submit",
                     {"expected_version": changed["version"], "publish_consent": True}).json()["course"]
    assert mutate(admin, "PATCH", review, {"expected_version": pending["version"], "decision": "approve"}).status_code == 200
    assert data["title"] in visitor.get(public).text
    page = visitor.get(public + "/first-lesson")
    assert "&lt;img" in page.text and "<img src=x" not in page.text

    export = first.get("/api/account/data-export").json()["sections"]
    assert export["my_academy_courses"][0]["slug"] == slug
    assert second.get("/api/account/data-export").json()["sections"]["my_academy_courses"] == []
    assert mutate(first, "POST", "/api/account/privacy-requests", {"kind": "stop_processing"}).status_code == 201
    assert visitor.get(public).status_code == 404
    assert admin.get(own).status_code == 404
    current = first.get(own).json()["course"]
    assert current["restricted"] and current["has_saved_publication"]
    assert mutate(first, "PUT", own, {**data, "expected_version": current["version"]}).status_code == 409
    hidden = mutate(first, "DELETE", own + "/publication", {"expected_version": current["version"]})
    assert hidden.status_code == 200, hidden.text
    with database(app.state.db_path) as db:
        db.execute("UPDATE privacy_rights_requests SET status='declined' WHERE user_id=?", (ids["first"],))
    assert visitor.get(public).status_code == 404
    assert slug not in visitor.get("/api/public/journal/manifest").json()["academy_courses"]


def test_editorial_course_seed_is_editable_and_never_reseeded_after_hide(community):
    app, clients, ids = community
    admin, first, visitor = (clients[key] for key in ("admin", "first", "visitor"))
    from app.academy_builder import init_academy
    url = "/api/community/courses/ai-basics"
    assert first.get(url).status_code == 404
    initial = admin.get(url).json()["course"]
    assert initial["can_edit"] and initial["has_publication"]
    changed = mutate(admin, "PUT", url, {**initial["draft"], "title": "Обновлённый курс Академии",
                                        "expected_version": initial["version"]})
    assert changed.status_code == 200, changed.text
    entry = changed.json()["course"]
    assert "Обновлённый курс Академии" not in visitor.get("/academy/ai-basics").text
    assert mutate(admin, "POST", url + "/submit",
                  {"expected_version": entry["version"], "publish_consent": True}).status_code == 200
    assert "Обновлённый курс Академии" in visitor.get("/academy/ai-basics").text
    current = admin.get(url).json()["course"]
    assert mutate(admin, "DELETE", url + "/publication",
                  {"expected_version": current["version"]}).status_code == 200
    init_academy(app.state.db_path)
    assert visitor.get("/academy/ai-basics").status_code == 404
    assert visitor.get("/academy").status_code == 200
    assert visitor.get("/api/public/journal/manifest").json()["academy_courses"] == {}



def test_course_media_draft_isolation_and_publication_gate(community):
    from copy import deepcopy
    from app.academy_media_registry import reserve_media
    app, clients, ids = community
    first, second, admin, visitor = (clients[key] for key in ("first", "second", "admin", "visitor"))
    publish(clients, "first")
    publish(clients, "second")
    url = "/api/community/courses"
    first_course = mutate(first, "POST", url, {"client_key": str(uuid4())}).json()["course"]
    second_course = mutate(second, "POST", url, {"client_key": str(uuid4())}).json()["course"]
    own = url + "/" + first_course["slug"]
    public = "/academy/" + first_course["slug"]
    text = deepcopy(COURSE_DRAFT)
    saved = mutate(first, "PUT", own, {**text, "expected_version": first_course["version"]})
    assert saved.status_code == 200, saved.text
    entry = saved.json()["course"]
    pending = mutate(first, "POST", own + "/submit",
                     {"expected_version": entry["version"], "publish_consent": True}).json()["course"]
    reviewed = mutate(admin, "PATCH", "/api/admin/community/courses/" + first_course["slug"],
                      {"expected_version": pending["version"], "decision": "approve"})
    assert reviewed.status_code == 200, reviewed.text
    entry = first.get(own).json()["course"]
    with database(app.state.db_path) as db:
        own_file = reserve_media(db, {"id": ids["first"], "role": "candidate"},
                                 first_course["slug"], entry["version"], "image/png", 100)
        foreign = reserve_media(db, {"id": ids["second"], "role": "candidate"},
                                second_course["slug"], second_course["version"], "image/png", 100)
    metadata = first.get(own).json()["course"]["media_files"]
    assert [row["id"] for row in metadata] == [own_file.id.hex]
    assert "object_key" not in metadata[0] and "sha256" not in metadata[0]
    data = deepcopy(text)
    block = {"file_id": foreign.id.hex, "caption": "Схема", "description": "Учебная таблица", "transcript": ""}
    data["lessons"][0]["media"] = [block]
    assert mutate(first, "PUT", own, {**data, "expected_version": entry["version"]}).status_code == 422
    block["file_id"] = own_file.id.hex
    saved = mutate(first, "PUT", own, {**data, "expected_version": entry["version"]})
    assert saved.status_code == 200, saved.text
    changed = saved.json()["course"]
    assert changed["draft"]["lessons"][0]["media"] == [block]
    assert any("мультимедиа" in issue for issue in changed["issues"])
    assert changed["has_publication"]
    assert admin.get(own).json()["course"]["media_files"] == []
    assert second.get(own).status_code == 404
    assert visitor.get(public + "/first-lesson").status_code == 200
    assert own_file.id.hex not in visitor.get(public + "/first-lesson").text
    # Full-course AI import cannot discard attached media, even through direct
    # API calls. Validation of a separate new lesson remains non-mutating.
    import json
    source = deepcopy(text)
    source["lessons"][0].pop("slug")
    assistant = {"expected_version":changed["version"],"kind":"course",
                 "source":json.dumps(source)}
    endpoint = own + "/assistant/validate"
    blocked = mutate(first,"POST",endpoint,assistant)
    assert blocked.status_code == 409 and "файлы" in blocked.json()["detail"]
    appended = mutate(first,"POST",endpoint,{**assistant,"kind":"lesson",
                                             "source":json.dumps(source["lessons"][0])})
    assert appended.status_code == 200 and appended.json()["lesson"]["title"] == source["lessons"][0]["title"]
    assert first.get(own).json()["course"] == changed
    assert own_file.id.hex not in visitor.get(public + "/first-lesson").text
    with database(app.state.db_path) as db:
        db.execute("UPDATE academy_media SET state='clean',sha256=? WHERE id=?",
                   ("a"*64, own_file.id.hex))
    assert mutate(first, "POST", own + "/submit",
                  {"expected_version": changed["version"], "publish_consent": True}).status_code == 422
    data["lessons"][0].pop("media")
    removed = mutate(first, "PUT", own, {**data, "expected_version": changed["version"]})
    assert removed.status_code == 200 and not removed.json()["course"]["issues"]
    assert removed.json()["course"]["draft"] == text
    assert removed.json()["course"]["media_files"][0]["id"] == own_file.id.hex
    detached = removed.json()["course"]
    # Detaching and saving is the intentional recovery path. Stale versions
    # are rejected; the still-published text snapshot remains untouched.
    assert mutate(first,"POST",endpoint,assistant).status_code == 409
    accepted = mutate(first,"POST",endpoint,{**assistant,"expected_version":detached["version"]})
    assert accepted.status_code == 200 and not accepted.json()["issues"]
    assert first.get(own).json()["course"] == detached
    assert visitor.get(public + "/first-lesson").status_code == 200


def test_opt_in_image_upload_and_sanitized_private_preview(community, monkeypatch):
    from copy import deepcopy
    from io import BytesIO
    from PIL import Image, PngImagePlugin
    from scripts.scan_academy_media import scan_batch

    app, clients, ids = community
    author, outsider, visitor = (clients[key] for key in ("first", "second", "visitor"))
    save(author)
    url = "/api/community/courses"
    course = mutate(author, "POST", url, {"client_key": str(uuid4())}).json()["course"]
    own = url + "/" + course["slug"]
    target = own + "/media/upload?expected_version=" + str(course["version"])
    image = Image.new("RGBA", (48, 32), (10, 20, 30, 180))
    source = BytesIO()
    info = PngImagePlugin.PngInfo()
    info.add_text("Comment", "metadata-only-private-string")
    image.save(source, format="PNG", pnginfo=info)
    raw = source.getvalue()
    headers = {**HEADERS, "Content-Type": "image/png", "X-Community-Actor": str(ids["first"])}
    assert not author.get(own).json()["course"]["image_upload_enabled"]
    assert author.post(target, headers=headers, content=raw).status_code == 503

    for key,value in {
        "STORAGE_ENABLED":"1", "IMAGE_UPLOAD_ENABLED":"1",
        "S3_ENDPOINT":"https://objects.example.invalid", "S3_REGION":"test",
        "S3_BUCKET":"private-test-bucket", "S3_ACCESS_KEY":"dummy", "S3_SECRET_KEY":"dummy",
        "CLAMD_SOCKET":"/run/clamav/clamd.sock",
    }.items():
        monkeypatch.setenv("STAZHNO_ACADEMY_" + key, value)

    class Storage:
        def __init__(self):
            self.objects = {}

        def put_object(self, **kwargs):
            assert kwargs["Bucket"] == "private-test-bucket"
            assert kwargs["IfNoneMatch"] == "*"
            key = kwargs["Key"]
            assert key not in self.objects
            self.objects[key] = kwargs["Body"].read()

        def get_object(self, **kwargs):
            value = self.objects[kwargs["Key"]]
            return {"Body": BytesIO(value), "ContentLength": len(value)}

    class CleanScanner:
        def scan(self, stream):
            assert stream.read() == raw
            return "clean"

    storage = Storage()
    monkeypatch.setattr("app.academy_media_routes.build_storage_client", lambda config: storage)
    assert author.get(own).json()["course"]["image_upload_enabled"]
    assert visitor.post(target, headers=HEADERS, content=raw).status_code == 401
    assert outsider.post(target, headers={**HEADERS, "Content-Type":"image/png"}, content=raw).status_code == 404
    assert author.post(target, headers={"Content-Type":"image/png"}, content=raw).status_code == 403
    assert author.post(target, headers={**headers, "Content-Type":"application/pdf"}, content=b"%PDF-1.7").status_code == 415
    assert author.post(target, headers={**headers, "Content-Length":str(10*1024*1024+1)}, content=raw).status_code == 413
    assert author.post(own + "?x=1", headers={**headers, "Content-Length":str(300000)}, content=raw).status_code == 413
    assert not storage.objects
    response = author.post(target, headers=headers, content=raw)
    assert response.status_code == 201, response.text
    payload = response.json()
    media_id = payload["file_id"]
    assert payload["media_files"][0]["state"] == "pending"
    assert "object_key" not in response.text and "sha256" not in response.text
    preview = own + "/media/" + media_id + "/preview"
    assert author.get(preview).status_code == 404
    data = deepcopy(COURSE_DRAFT)
    data["lessons"][0]["media"] = [{"file_id":media_id, "caption":"Схема", "description":"Таблица", "transcript":""}]
    result = mutate(author, "PUT", own, {**data, "expected_version":course["version"]})
    assert result.status_code == 200, result.text
    assert author.get(preview).status_code == 404
    assert scan_batch(app.state.db_path, storage=storage, bucket="private-test-bucket",
                      scanner=CleanScanner(), limit=10)["clean"] == 1
    assert author.get(own).json()["course"]["media_files"][0]["state"] == "clean"
    assert outsider.get(preview).status_code == 404
    assert visitor.get(preview).status_code == 401
    visible = author.get(preview)
    assert visible.status_code == 200, visible.text[:500]
    assert visible.headers["content-type"] == "image/jpeg"
    assert visible.headers["cache-control"] == "no-store"
    assert visible.content != raw and b"metadata-only-private-string" not in visible.content
    with Image.open(BytesIO(visible.content)) as decoded:
        assert decoded.size == (48, 32) and decoded.format == "JPEG"
        assert not decoded.getexif()
    # A clean record never authorizes altered bytes.
    key = next(iter(storage.objects))
    storage.objects[key] = b"x" * len(raw)
    assert author.get(preview).status_code == 503
    storage.objects[key] = raw
    assert mutate(author, "POST", "/api/account/privacy-requests", {"kind":"stop_processing"}).status_code == 201
    assert author.get(preview).status_code == 404
    assert author.post(target, headers=headers, content=raw).status_code == 409


def test_private_rendition_preview_range_and_revocation(community, monkeypatch):
    from copy import deepcopy
    from hashlib import sha256
    from io import BytesIO
    from PIL import Image
    from app.academy_media import StagedMedia
    from app.academy_media_registry import reserve_media, record_staged
    from app.academy_rendition_worker import process_conversion

    app, clients, ids = community
    author, outsider, visitor = (clients[key] for key in ("first","second","visitor"))
    save(author)
    course = mutate(author,"POST","/api/community/courses",{"client_key":str(uuid4())}).json()["course"]
    slug=course["slug"]
    own="/api/community/courses/"+slug
    source=b"%PDF-1.7\\nsynthetic"
    with database(app.state.db_path) as db:
        reservation=reserve_media(db,{"id":ids["first"],"role":"candidate"},
                                  slug,course["version"],"application/pdf",len(source))
        key="academy/quarantine/"+reservation.id.hex
        record_staged(db,reservation,StagedMedia(reservation.id,key,"document",
                      "application/pdf",len(source),sha256(source).hexdigest()))
    buffer=BytesIO()
    Image.new("RGB",(32,32),"white").save(buffer,"JPEG")
    page=buffer.getvalue()

    class Storage:
        def __init__(self):
            self.objects={key:source}
        def get_object(self, **kwargs):
            value=self.objects[kwargs["Key"]]
            return {"Body":BytesIO(value),"ContentLength":len(value)}
        def put_object(self, **kwargs):
            assert kwargs["IfNoneMatch"]=="*"
            self.objects[kwargs["Key"]]=kwargs["Body"].read()

    class Scanner:
        def scan(self, stream):
            stream.read()
            return "clean"

    def convert(stream, mime, directory):
        assert stream.read()==source and mime=="application/pdf"
        (directory/"page-001.jpg").write_bytes(page)
        return {"renditions":[{"name":"page-001.jpg","content_type":"image/jpeg",
                 "byte_count":len(page),"sha256":sha256(page).hexdigest(),
                 "duration":None,"page":1}]}

    storage=Storage()
    assert process_conversion(app.state.db_path,reservation.id.hex,storage=storage,bucket="private",
                              scanner=Scanner(),isolated_converter=convert)=="clean"
    path=own+"/media/"+reservation.id.hex+"/renditions/1"
    assert author.get(path).status_code==404  # not referenced by saved draft
    data=deepcopy(COURSE_DRAFT)
    data["lessons"][0]["media"]=[{"file_id":reservation.id.hex,"caption":"Документ",
                                "description":"Учебная страница","transcript":""}]
    result=mutate(author,"PUT",own,{**data,"expected_version":course["version"]})
    assert result.status_code==200,result.text
    info=result.json()["course"]
    assert info["media_files"][0]["renditions"][0]["position"]==1
    assert "object_key" not in result.text and "sha256" not in result.text
    assert not info["rendition_preview_enabled"]
    assert author.get(path).status_code==503

    settings={"STORAGE_ENABLED":"1","IMAGE_UPLOAD_ENABLED":"1","RENDITION_PREVIEW_ENABLED":"1",
              "S3_ENDPOINT":"https://objects.example.invalid","S3_REGION":"test",
              "S3_BUCKET":"private-test-bucket","S3_ACCESS_KEY":"dummy","S3_SECRET_KEY":"dummy",
              "CLAMD_SOCKET":"/run/clamav/clamd.sock"}
    for name,value in settings.items():
        monkeypatch.setenv("STAZHNO_ACADEMY_"+name,value)
    monkeypatch.setattr("app.academy_media_routes.build_storage_client",lambda config:storage)
    assert author.get(own).json()["course"]["rendition_preview_enabled"]
    assert outsider.get(path).status_code==404
    assert visitor.get(path).status_code==401
    full=author.get(path)
    assert full.status_code==200 and full.content==page
    assert full.headers["content-type"]=="image/jpeg"
    assert full.headers["cache-control"]=="no-store"
    assert full.headers["accept-ranges"]=="bytes"
    partial=author.get(path,headers={"Range":"bytes=1-10"})
    assert partial.status_code==206 and partial.content==page[1:11]
    assert partial.headers["content-range"]==f"bytes 1-10/{len(page)}"
    assert partial.headers["content-length"]=="10"
    suffix=author.get(path,headers={"Range":"bytes=-4"})
    assert suffix.status_code==206 and suffix.content==page[-4:]
    invalid=author.get(path,headers={"Range":"bytes=0-1,3-4"})
    assert invalid.status_code==416 and invalid.headers["content-range"]==f"bytes */{len(page)}"
    assert author.get(path[:-1]+"2").status_code==404
    copy_key=next(k for k in storage.objects if k.startswith("academy/renditions/"))
    storage.objects[copy_key]=b"x"*len(page)
    assert author.get(path,headers={"Range":"bytes=0-9"}).status_code==503
    storage.objects[copy_key]=page
    # Publication is still explicitly gated; no new public media routes.
    assert mutate(author,"POST",own+"/submit",{"expected_version":info["version"],"publish_consent":True}).status_code==422
    assert visitor.get("/academy/"+slug).status_code==404
    assert mutate(author,"POST","/api/account/privacy-requests",{"kind":"stop_processing"}).status_code==201
    assert author.get(path).status_code==404


def test_course_templates_are_private_editable_and_idempotent(community):
    app, clients, ids = community
    first, second, admin, visitor, employer = (
        clients[key] for key in ("first", "second", "admin", "visitor", "employer"))
    url = "/api/community/courses"
    assert mutate(first, "POST", url, {"client_key": str(uuid4()), "template": "workshop"}).status_code == 409
    publish(clients, "first")
    options = first.get(url).json()["templates"]
    assert {item["id"]: item["lesson_count"] for item in options} == {
        "blank": 0, "workshop": 2, "professional": 4, "mentoring": 5,
    }
    assert mutate(first, "POST", url, {"client_key": str(uuid4()), "template": "unknown"}).status_code == 422
    for item in options:
        key = str(uuid4())
        created = mutate(first, "POST", url, {"client_key": key, "template": item["id"]})
        assert created.status_code == 200, created.text
        course = created.json()["course"]
        slug = course["slug"]
        own = url + "/" + slug
        assert course["state"] == "draft"
        assert course["issues"]
        assert course["lesson_count"] == item["lesson_count"] and course["minutes"] == item["minutes"]
        assert course["draft"]["title"] == ""
        assert visitor.get("/academy/" + slug).status_code == 404
        assert second.get(own).status_code == 404
        assert admin.get(own).status_code == 404
        assert mutate(first, "POST", own + "/submit",
                      {"expected_version": course["version"], "publish_consent": True}).status_code == 422
        lessons = course["draft"]["lessons"]
        assert len({lesson["slug"] for lesson in lessons}) == len(lessons)
        for lesson in lessons:
            assert lesson["title"] and not lesson["goal"]
            assert not lesson["example"] and not lesson["practice"]
            assert all(section[0] and section[1] == "" for section in lesson["sections"])
            assert lesson["questions"][0]["correct"] is None
            assert lesson["questions"][0]["options"] == ["", "", ""]
        edited = mutate(first, "PUT", own, {**course["draft"], "title": "Мой собственный курс",
                                          "expected_version": course["version"]})
        assert edited.status_code == 200, edited.text
        retry = mutate(first, "POST", url, {"client_key": key, "template": item["id"]})
        assert retry.status_code == 200
        assert retry.json()["course"]["slug"] == slug
        assert retry.json()["course"]["draft"]["title"] == "Мой собственный курс"
    assert len(first.get(url).json()["courses"]) == 4


def test_assistant_validates_only_and_preserves_draft_and_access(community):
    from copy import deepcopy
    import json

    app, clients, ids = community
    first, second, admin, visitor, employer = (
        clients[key] for key in ("first", "second", "admin", "visitor", "employer"))
    publish(clients, "first")
    url = "/api/community/courses"
    initial = mutate(first, "POST", url, {"client_key": str(uuid4()), "template": "workshop"}).json()["course"]
    own = url + "/" + initial["slug"]
    endpoint = own + "/assistant/validate"
    draft = deepcopy(COURSE_DRAFT)
    draft["lessons"][0].pop("slug")
    body = {"expected_version": initial["version"], "kind": "course", "source": json.dumps(draft)}
    response = mutate(first, "POST", endpoint, body)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    result = response.json()
    assert not result["issues"]
    assert result["draft"]["lessons"][0]["slug"].startswith("lesson-")
    assert "media" not in result["draft"]["lessons"][0]
    assert mutate(second, "POST", endpoint, body).status_code == 404
    assert mutate(admin, "POST", endpoint, body).status_code == 404
    assert mutate(employer, "POST", endpoint, body).status_code == 403
    assert mutate(first, "POST", endpoint, {**body, "expected_version": initial["version"]+1}).status_code == 409
    for bad in (
        "not JSON",
        '{"title":"duplicate","title":"value"}',
        json.dumps({**draft, "state": "published"}),
        json.dumps({**draft, "title": "Contact name@example.invalid"}),
        json.dumps({**draft, "lessons": [{**draft["lessons"][0], "media": []}]}),
        json.dumps({**draft, "lessons": [{**draft["lessons"][0], "slug": "existing-lesson"}]}),
        json.dumps({**draft, "lessons": [{**draft["lessons"][0], "minutes": "15"}]}),
        json.dumps({**draft, "lessons": [draft["lessons"][0]] * 13}),
        json.dumps({**draft, "lessons": [{**draft["lessons"][0], "questions": [
            {**draft["lessons"][0]["questions"][0], "correct": "0"}
        ]}]}),
        json.dumps(draft).replace('"minutes": 15', '"minutes": 15, "minutes": 20'),
    ):
        invalid = mutate(first, "POST", endpoint, {**body, "source": bad})
        assert invalid.status_code == 422
        assert "example.invalid" not in invalid.text
    single = mutate(first, "POST", endpoint, {**body, "kind": "lesson", "source": json.dumps(draft["lessons"][0])})
    assert single.status_code == 200
    assert single.json()["lesson"]["title"] == draft["lessons"][0]["title"]
    assert first.get(own).json()["course"] == initial
    assert visitor.get("/academy/" + initial["slug"]).status_code == 404


def test_course_overview_counts_and_filters_only_authorized_own_courses(community):
    from copy import deepcopy

    app, clients, ids = community
    first, second, admin, visitor, employer = (
        clients[key] for key in ("first", "second", "admin", "visitor", "employer"))
    publish(clients, "first")
    publish(clients, "second")
    url = "/api/community/courses"

    def create(client, title):
        draft = mutate(client, "POST", url, {"client_key": str(uuid4())}).json()["course"]
        payload = deepcopy(COURSE_DRAFT)
        payload["title"] = title
        saved = mutate(client, "PUT", url + "/" + draft["slug"],
                       {**payload, "expected_version": draft["version"]})
        assert saved.status_code == 200, saved.text
        return saved.json()["course"]

    one = create(first, "Работа с таблицами")
    two = create(first, "Основы наставничества")
    other = create(second, "Работа с таблицами — чужой курс")
    pending = mutate(first, "POST", url + "/" + two["slug"] + "/submit",
                     {"expected_version": two["version"], "publish_consent": True})
    assert pending.status_code == 200, pending.text

    result = first.get(url).json()
    assert result["overview"] == {"total": 2, "statuses": {
        "draft": 1, "pending": 1, "published": 0, "rejected": 0, "hidden": 0,
    }, "matching": 2}
    by_title = first.get(url, params={"q": "  ТАБЛИЦАМИ  "}).json()
    assert by_title["overview"]["matching"] == 1
    assert [course["slug"] for course in by_title["courses"]] == [one["slug"]]
    assert by_title["overview"]["total"] == 2
    assert by_title["can_create"] == result["can_create"]
    by_status = first.get(url, params={"status": "pending"}).json()
    assert [course["slug"] for course in by_status["courses"]] == [two["slug"]]
    combined = first.get(url, params={"q": "таблицами", "status": "pending"}).json()
    assert combined["overview"]["matching"] == 0 and combined["courses"] == []
    assert first.get(url, params={"q": "таблицами", "page": 2}).json()["courses"] == []
    assert other["slug"] not in str(result)
    assert first.get(url, params={"view": "review", "q": "таблицами"}).status_code == 403
    assert admin.get(url, params={"view": "review", "q": "таблицами"}).status_code == 422
    assert admin.get(url, params={"view": "review"}).json()["overview"] is None
    assert visitor.get(url).status_code == 401
    assert employer.get(url).status_code == 403


def test_course_classification_is_versioned_and_compatible_with_old_clients(community):
    from copy import deepcopy
    import json
    app, clients, ids = community
    author, admin, visitor, outsider = (clients[key] for key in ("first", "admin", "visitor", "second"))
    publish(clients, "first")
    url = "/api/community/courses"
    course = mutate(author, "POST", url, {"client_key": str(uuid4())}).json()["course"]
    own = url + "/" + course["slug"]
    public = "/academy/" + course["slug"]
    moderation = "/api/admin/community/courses/" + course["slug"]
    assert course["classification"] == {"category":"uncategorized", "level":"unspecified"}
    assert "category" not in course["draft"] and "level" not in course["draft"]
    data = deepcopy(COURSE_DRAFT)
    for invalid in ({"category":"unknown"}, {"level":123}, {"category":"<script>"}):
        assert mutate(author, "PUT", own, {**data, **invalid, "expected_version":course["version"]}).status_code == 422
    saved = mutate(author, "PUT", own, {**data, "category":"professional", "level":"intermediate",
                                       "expected_version":course["version"]})
    assert saved.status_code == 200, saved.text
    current = saved.json()["course"]
    assert current["classification"] == {"category":"professional", "level":"intermediate"}
    assert outsider.get(own).status_code == 404
    old_client = mutate(author, "PUT", own, {**data, "expected_version":current["version"]}).json()["course"]
    assert old_client["version"] == current["version"] and old_client["classification"] == current["classification"]
    source = deepcopy(data)
    source["lessons"][0].pop("slug")
    source.update(category="digital", level="beginner")
    imported = mutate(author, "POST", own + "/assistant/validate",
                      {"expected_version":current["version"], "kind":"course", "source":json.dumps(source)})
    assert imported.status_code == 200, imported.text
    assert imported.json()["draft"]["category"] == "digital"
    assert imported.json()["draft"]["level"] == "beginner"
    assert author.get(own).json()["course"] == current
    bad_import = mutate(author, "POST", own + "/assistant/validate",
                        {"expected_version":current["version"], "kind":"course",
                         "source":json.dumps({**source,"level":"invented"})})
    assert bad_import.status_code == 422
    pending = mutate(author, "POST", own + "/submit",
                     {"expected_version":current["version"],"publish_consent":True}).json()["course"]
    assert visitor.get(public).status_code == 404
    assert admin.get(own).json()["course"]["classification"] == current["classification"]
    assert mutate(admin, "PATCH", moderation, {"expected_version":pending["version"],"decision":"approve"}).status_code == 200
    assert "Профессиональные навыки · Средний" in visitor.get(public).text
    current = author.get(own).json()["course"]
    changed = mutate(author, "PUT", own, {**data,"category":"digital","level":"beginner",
                                         "expected_version":current["version"]}).json()["course"]
    assert changed["classification"] == {"category":"digital","level":"beginner"}
    assert "Профессиональные навыки · Средний" in visitor.get(public).text
    assert "Цифровые навыки · Начальный" not in visitor.get(public).text
    pending = mutate(author, "POST", own + "/submit",
                     {"expected_version":changed["version"],"publish_consent":True}).json()["course"]
    assert mutate(admin, "PATCH", moderation, {"expected_version":pending["version"],"decision":"approve"}).status_code == 200
    assert "Цифровые навыки · Начальный" in visitor.get(public).text


def test_admin_editorial_course_import_is_private_idempotent_and_program_gated(community):
    from copy import deepcopy

    app, clients, ids = community
    author, admin, visitor, employer = (clients[key] for key in ("first", "admin", "visitor", "employer"))
    url = "/api/community/courses"
    own = url + "/spreadsheets-basics"
    public = "/academy/spreadsheets-basics"
    program = "/academy/programs/digital-work"
    publish(clients, "first")
    assert visitor.get(public).status_code == 404
    assert visitor.get(program).status_code == 404
    assert "editorial-spreadsheets" not in {option["id"] for option in author.get(url).json()["templates"]}
    assert "editorial-spreadsheets" in {option["id"] for option in admin.get(url).json()["templates"]}
    payload = {"client_key":str(uuid4()),"template":"editorial-spreadsheets"}
    assert mutate(author,"POST",url,payload).status_code == 403
    assert mutate(employer,"POST",url,payload).status_code == 403
    result = mutate(admin,"POST",url,payload)
    assert result.status_code == 200,result.text
    course = result.json()["course"]
    assert course["slug"] == "spreadsheets-basics" and course["state"] == "draft"
    assert course["version"] == 1 and not course["issues"] and course["lesson_count"] == 6
    assert course["classification"] == {"category":"digital","level":"beginner"}
    assert author.get(own).status_code == 404
    assert visitor.get(public).status_code == 404
    assert visitor.get(program).status_code == 404
    assert mutate(admin,"POST",url,{**payload,"client_key":str(uuid4())}).json()["course"] == course
    assert mutate(admin,"POST",own+"/submit",{"expected_version":course["version"],"publish_consent":False}).status_code == 400
    published = mutate(admin,"POST",own+"/submit",{"expected_version":course["version"],"publish_consent":True})
    assert published.status_code == 200,published.text
    course = published.json()["course"]
    assert course["state"] == "published" and course["version"] == 2
    assert visitor.get(public).status_code == 200
    assert visitor.get(program).status_code == 200
    assert visitor.get("/api/public/journal/manifest").json()["academy_programs"] == {
        "digital-work":["spreadsheets-basics","ai-basics"]}
    # Saving a new draft leaves the approved public snapshot available.
    data = deepcopy(course["draft"])
    data["title"] = "Обновлённый курс по таблицам"
    changed = mutate(admin,"PUT",own,{**data,"expected_version":course["version"]})
    assert changed.status_code == 200,changed.text
    course = changed.json()["course"]
    assert visitor.get(program).status_code == 200
    assert mutate(admin,"POST",url,{**payload,"client_key":str(uuid4())}).json()["course"] == course
    assert mutate(admin,"POST",own+"/submit",{"expected_version":course["version"],"publish_consent":True}).status_code == 200
    assert visitor.get(program).status_code == 404
    course = admin.get(own).json()["course"]
    assert mutate(admin,"DELETE",own+"/publication",{"expected_version":course["version"]}).status_code == 200
    hidden = mutate(admin,"POST",url,{**payload,"client_key":str(uuid4())}).json()["course"]
    assert hidden["state"] == "hidden" and hidden["draft"]["title"] == data["title"]
    assert visitor.get(public).status_code == 404


def test_person_passport_opportunities_reuse_private_feed_visibility(community):
    app, clients, ids = community
    first, second, outsider, employer, admin, visitor = (clients[key] for key in
        ("first", "second", "outsider", "employer", "admin", "visitor"))
    profile = publish(clients, "first")
    publish(clients, "second")
    publish(clients, "outsider")
    url = "/api/community/people/" + profile["public_id"] + "/opportunities"
    offer = {"intent":"offer", "meeting_format":"online", "commitment":"regular"}
    project = {"intent":"organize", "meeting_format":"hybrid", "commitment":"one_off"}
    pending = submit_feed(first, kind="mentoring", opportunity=offer, title="Ожидает модерации")
    mentor = moderate_feed(admin, submit_feed(first, kind="mentoring", opportunity=offer, title="Помогу освоить учёт"))
    task = moderate_feed(admin, submit_feed(first, kind="projects", opportunity=project, title="Совместный аудит склада"))
    moderate_feed(admin, submit_feed(first, kind="mentoring", title="Обычная публикация"))
    other = moderate_feed(admin, submit_feed(outsider, kind="mentoring", opportunity=offer, title="Чужое предложение"))
    assert visitor.get(url).status_code == 401
    assert admin.get(url).status_code == 403
    assert visitor.get("/people/" + profile["public_id"]).status_code == 200
    assert mentor["title"] not in visitor.get("/people/" + profile["public_id"]).text
    for client in (second, employer, first):
        response = client.get(url)
        assert response.status_code == 200
        assert "no-store" in response.headers["cache-control"]
        data = response.json()
        assert {row["id"] for row in data["entries"]} == {mentor["id"], task["id"]}
        assert all(row["public_id"] == profile["public_id"] for row in data["entries"])
        assert all("author_id" not in row and "user_id" not in row for row in data["entries"])
        assert data["own_profile"] is (client is first)
        assert not data["has_more"]
    assert second.get(url, headers={"X-Community-Actor": str(ids["first"])}).status_code == 409
    assert second.get(url + "?page=0").status_code == 422
    assert second.get(url + "?page=2").json()["entries"] == []
    # The CSRF middleware rejects missing mutation headers before routing.
    assert visitor.post(url).status_code == 403
    assert mutate(second, "POST", url).status_code == 405
    # A block hides the passport offers exactly as on the opportunity feed.
    connection = connect(clients, profile["public_id"], sender="second")
    assert mutate(second, "POST", "/api/community/connections/" + connection["id"] + "/block").status_code == 200
    assert second.get(url).json()["entries"] == []
    assert employer.get(url).json()["entries"]
    assert mutate(first, "DELETE", "/api/community/feed/" + mentor["id"],
                  {"expected_version": mentor["version"]}).status_code == 200
    assert {row["id"] for row in employer.get(url).json()["entries"]} == {task["id"]}
    assert mutate(first, "POST", "/api/account/privacy-requests", {"kind":"stop_processing"}).status_code == 201
    assert employer.get(url).json()["entries"] == []


def test_interest_only_identity_needs_no_hiring_resume(community):
    app, clients, ids = community
    first, second, admin = clients["first"], clients["second"], clients["admin"]
    before = first.get("/api/me").json()["user"]["profile"]
    assert not before["profession"] and not before["city"]
    profile = save(first, public_name="Любитель книг", headline="Книги и путешествия",
                   about="Люблю читать и обсуждать интересные книги с единомышленниками.",
                   city="", skills="", goal="exchange")
    assert profile["status"] == "draft"
    assert first.get("/api/community/people/"+profile["public_id"]).status_code == 404
    profile = submit(first, profile)
    assert profile["status"] == "pending"
    assert first.get("/api/community/people/"+profile["public_id"]).status_code == 404
    assert mutate(first,"PUT","/api/community/groups/culture/membership").status_code == 200
    profile = approve(admin, profile)
    assert profile["status"] == "published"
    assert first.get("/api/me").json()["user"]["profile"] == before
    published = moderate_feed(admin, submit_feed(first, kind="question",
                                                title="Какую книгу обсудим?", group_slug="culture"))
    assert second.get("/api/community/feed?group_slug=culture").json()["entries"][0]["id"] == published["id"]
    with database(app.state.db_path) as db:
        row = db.execute("SELECT profession,city FROM candidate_profiles WHERE user_id=?", (ids["first"],)).fetchone()
        assert not row["profession"] and not row["city"]
