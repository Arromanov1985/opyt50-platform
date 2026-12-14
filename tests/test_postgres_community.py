"""Exercise additive community startup and the full workflow on real PostgreSQL.

The fixture provisions an isolated CI database; never set TEST_DATABASE_URL to
an existing or production database. Ordinary local pytest runs skip this file.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import re
import secrets
from threading import Event
from uuid import uuid4

import pytest

pytest.importorskip("psycopg")

from fastapi.testclient import TestClient

from app.community import COMMUNITY_DDL
from app.main import create_app
from app.pg_compat import postgres_database
from app.release02 import init_release02
from app.security import make_password_hash
from test_postgres_runtime import runtime_db  # noqa: F401 - shared isolated PG fixture


XHR = {"X-Requested-With": "OPYT50"}
# Share one ephemeral value across initial login and later reauthentication.
PASSWORD = secrets.token_urlsafe(32)


def _checked(response, expected=(200, 201)):
    assert response.status_code in expected, response.text
    return response.json()


def _profile(client, name, version=0):
    return _checked(client.put("/api/community/profile", headers=XHR, json={
        "expected_version": version, "public_name": name,
        "headline": "Наставник производственной команды", "city": "Москва",
        "skills": "Наставничество, организация работы",
        "about": "Обучаю коллег и помогаю организовывать учебные проекты.",
        "goal": "mentoring",
    }))["profile"]


def _publish(client, admin, profile):
    submitted = _checked(client.post("/api/community/profile/submit", headers=XHR, json={
        "expected_version": profile["version"], "publish_consent": True,
    }))["profile"]
    return _checked(admin.patch(
        "/api/admin/community/profiles/" + profile["public_id"], headers=XHR,
        json={"expected_version": submitted["version"], "decision": "approve", "reason": ""},
    ))["profile"]


def test_community_additive_startup_and_consented_conversation_in_postgresql(runtime_db, monkeypatch):
    """Real SQL, locking, CAS and cursor ordering, through authenticated HTTP APIs."""
    monkeypatch.setenv("OPYT50_ADMIN_MFA_MODE", "off")
    monkeypatch.setenv("OPYT50_MAIL_WORKER_ENABLED", "0")
    monkeypatch.setenv("OPYT50_SMTP_HOST", "")
    monkeypatch.setenv("OPYT50_MAIL_FROM", "")
    monkeypatch.setenv("OPYT50_ENV", "development")
    monkeypatch.setenv("OPYT50_PUBLIC_URL", "")

    # Simulate an existing pre-community deployment. Additive startup must
    # recreate only the new tables and preserve existing hiring records.
    tables = [re.match(r"CREATE TABLE IF NOT EXISTS (\w+)", statement).group(1)
              for statement in COMMUNITY_DDL if statement.startswith("CREATE TABLE")]
    with postgres_database(runtime_db) as db:
        for table in reversed(tables):
            db.execute(f"DROP TABLE IF EXISTS {table}")
        assert db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 2
    init_release02("unused-pg-community")
    init_release02("unused-pg-community")
    with postgres_database(runtime_db) as db:
        assert db.execute("SELECT COUNT(*) FROM candidate_profiles").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM vacancies").fetchone()[0] == 1
        password_hash = make_password_hash(PASSWORD)
        db.execute("UPDATE users SET password_hash=?", (password_hash,))
        db.execute("INSERT INTO users(id,email,password_hash,role,name,phone) VALUES(3,?,?,'candidate',?,?)",
                   ("community-other@example.invalid", password_hash, "Закрытое имя второго участника", "+70000000999"))
        db.execute("INSERT INTO candidate_profiles(user_id,profession) VALUES(3,'Приватное резюме')")
        db.execute("INSERT INTO users(id,email,password_hash,role,name) VALUES(4,?,?,'admin','Администратор')",
                   ("community-admin@example.invalid", password_hash))

    app = create_app("unused-pg-community")
    with ExitStack() as stack:
        # DATABASE_URL deliberately enables production-style Secure cookies.
        # Use an HTTPS test origin so the client sends them back unchanged.
        candidate, other, employer, admin, visitor = [
            stack.enter_context(TestClient(app, base_url="https://testserver")) for _ in range(5)
        ]
        for client, email in (
            (candidate, "c@example.invalid"), (other, "community-other@example.invalid"),
            (employer, "e@example.invalid"), (admin, "community-admin@example.invalid"),
        ):
            _checked(client.post("/api/login", headers=XHR, json={"email": email, "password": PASSWORD}))
            _checked(client.get("/api/me"))

        calendar_url = "/api/admin/editorial-calendar"
        calendar = _checked(admin.get(calendar_url))
        calendar_day = calendar["today"]
        editorial_headers = {**XHR, "X-Editorial-Actor": str(_checked(admin.get("/api/me"))["user"]["id"])}
        plan = _checked(admin.put(calendar_url+"/"+calendar_day, headers=editorial_headers,
                     json={"expected_revision":0,"topic":"Практический вопрос дня"}))["day"]
        assert plan["state"] == "draft" and _checked(visitor.get("/api/public/today/editorial"))["topic"] is None
        assert admin.put(calendar_url+"/"+calendar_day, headers=editorial_headers,
                         json={"expected_revision":0,"topic":"Другая тема"}).status_code == 409
        approved = _checked(admin.post(calendar_url+"/"+calendar_day+"/approve",headers=editorial_headers,
                             json={"expected_revision":plan["revision"]}))["day"]
        assert _checked(visitor.get("/api/public/today/editorial"))["topic"] == "Практический вопрос дня"
        _checked(admin.post(calendar_url+"/"+calendar_day+"/withdraw",headers=editorial_headers,
                           json={"expected_revision":approved["revision"]}))
        assert _checked(visitor.get("/api/public/today/editorial"))["topic"] is None

        today_url = "/api/community/today/preferences"
        today_actor = str(_checked(candidate.get("/api/me"))["user"]["id"])
        today_headers = {**XHR, "X-Community-Actor": today_actor}
        assert _checked(candidate.get(today_url, headers=today_headers))["settings"]["goals"] == []
        today = _checked(candidate.put(today_url, headers=today_headers,
                         json={"goals": ["mentoring", "learning"], "expected_revision": None}))["settings"]
        assert today["goals"] == ["learning", "mentoring"]
        assert candidate.put(today_url, headers=today_headers,
                             json={"goals": ["income"], "expected_revision": None}).status_code == 409
        assert _checked(candidate.get("/api/account/data-export"))["sections"]["my_today_preferences"][0]["goals"] == today["goals"]
        assert _checked(candidate.put(today_url, headers=today_headers,
                         json={"goals": [], "expected_revision": today["revision"]}))["settings"]["revision"] is None

        task_url = "/api/community/employer-tasks"
        employer_actor = str(_checked(employer.get("/api/me"))["user"]["id"])
        task_headers = {**XHR, "X-Community-Actor": employer_actor}
        task_payload = {"client_key": str(uuid4()), "title": "Аудит процессов",
                        "skills": "Логистика", "problem": "Нужно проверить процессы склада.",
                        "expected_result": "Подготовить рекомендации для команды.",
                        "meeting_format": "online", "commitment": "one_off"}
        task = _checked(employer.post(task_url, headers=task_headers, json=task_payload))["task"]
        assert _checked(employer.post(task_url, headers=task_headers, json=task_payload))["task"] == task
        assert _checked(employer.get(task_url))["tasks"] == [task]
        assert visitor.get(task_url).status_code == 401
        assert candidate.get(task_url).status_code == 403
        task_fields = {key:value for key,value in task_payload.items() if key!="client_key"}
        task_fields["title"] = "Аудит логистики"
        edited_task = _checked(employer.put(task_url+"/"+task["id"],headers=task_headers,
                            json={**task_fields,"expected_version":task["version"]}))["task"]
        assert edited_task["version"] == task["version"]+1
        archived_task = _checked(employer.put(task_url+"/"+task["id"]+"/state",headers=task_headers,
                                 json={"state":"archived","expected_version":edited_task["version"]}))["task"]
        assert archived_task["state"] == "archived"
        assert _checked(employer.get("/api/account/data-export"))["sections"]["my_employer_tasks"][0] == archived_task

        assert _checked(visitor.get("/api/community/people"))["total"] == 0
        own = _checked(candidate.get("/api/community/profile"))["profile"]
        assert own["version"] == 0 and own["public_name"] == ""
        one = _profile(candidate, "Учебный наставник")
        assert visitor.get("/api/community/people/" + one["public_id"]).status_code == 404
        one = _publish(candidate, admin, one)
        two = _publish(other, admin, _profile(other, "Учебный специалист"))
        # Simulate legacy CHECK constraints on an already-populated PostgreSQL database.
        old_membership = _checked(candidate.put("/api/community/groups/engineering/membership", headers=XHR))["group"]
        assert old_membership["joined"]
        legacy_post = _checked(candidate.post("/api/community/feed", headers=XHR, json={
            "kind":"experience", "title":"Практика производства", "body":"Сохранить существующий текст.",
            "group_slug":"engineering", "publish_consent":True, "client_key":str(uuid4()),
        }))["entry"]
        with postgres_database(runtime_db) as db:
            db.execute("""ALTER TABLE community_group_memberships
                       DROP CONSTRAINT community_group_memberships_group_slug_check,
                       ADD CONSTRAINT community_group_memberships_group_slug_check
                       CHECK(group_slug IN ('engineering','management','sales','education','finance','technology','operations','career'))""")
            db.execute("""ALTER TABLE community_group_posts
                       DROP CONSTRAINT community_group_posts_group_slug_check,
                       ADD CONSTRAINT community_group_posts_group_slug_check
                       CHECK(group_slug IN ('engineering','management','sales','education','finance','technology','operations','career'))""")
        init_release02("unused-pg-community")
        init_release02("unused-pg-community")
        assert _checked(candidate.put("/api/community/groups/travel/membership", headers=XHR))["group"]["joined"]
        new_post = _checked(candidate.post("/api/community/feed", headers=XHR, json={
            "kind":"question", "title":"Куда поехать?", "body":"Обсудим интересные места.",
            "group_slug":"travel", "publish_consent":True, "client_key":str(uuid4()),
        }))["entry"]
        assert new_post["group_slug"] == "travel"
        with postgres_database(runtime_db) as db:
            assert db.execute("SELECT COUNT(*) FROM community_group_memberships").fetchone()[0] == 2
            assert db.execute("SELECT group_slug FROM community_group_posts WHERE entry_id=?", (legacy_post["id"],)).fetchone()[0] == "engineering"
            assert db.execute("SELECT group_slug FROM community_group_posts WHERE entry_id=?", (new_post["id"],)).fetchone()[0] == "travel"

        question = _checked(candidate.post("/api/community/feed", headers=XHR, json={
            "kind": "question", "title": "Как обучать коллег?", "body": "Нужен практический совет.",
            "publish_consent": True, "client_key": str(uuid4()),
        }))["entry"]
        _checked(admin.patch("/api/admin/community/feed/"+question["id"], headers=XHR,
                             json={"expected_version": question["version"], "decision": "approve"}))
        answer = _checked(other.post("/api/community/feed", headers=XHR, json={
            "kind": "comment", "parent_id": question["id"], "title": "", "body": "Начните с простых примеров.",
            "publish_consent": True, "client_key": str(uuid4()),
        }))["entry"]
        _checked(admin.patch("/api/admin/community/feed/"+answer["id"], headers=XHR,
                             json={"expected_version": answer["version"], "decision": "approve"}))
        thank_url = "/api/community/questions/answers/"+answer["id"]+"/thanks"
        other_headers = {**XHR, "X-Community-Actor": str(_checked(other.get("/api/me"))["user"]["id"])}
        assert _checked(candidate.put(thank_url, headers=today_headers, json={}))["thanked"] is True
        received = _checked(other.get("/api/community/questions/thanks", headers=other_headers))
        assert [item["answer_id"] for item in received["entries"]] == [answer["id"]]
        activity_url = "/api/community/today/activity"
        assert visitor.get(activity_url).status_code == 401
        mine = _checked(candidate.get(activity_url, headers=today_headers))
        assert [item["reply_id"] for item in mine["replies"]["entries"]] == [answer["id"]]
        assert mine["thanks"]["entries"] == [] and mine["groups"]["entries"] == []
        theirs = _checked(other.get(activity_url, headers=other_headers))
        assert [item["answer_id"] for item in theirs["thanks"]["entries"]] == [answer["id"]]
        assert theirs["replies"]["entries"] == []
        assert _checked(candidate.request("DELETE", thank_url, headers=today_headers, json={}))["thanked"] is False
        assert _checked(other.get(activity_url, headers=other_headers))["thanks"]["entries"] == []
        assert _checked(other.get("/api/community/questions/thanks", headers=other_headers))["entries"] == []
        # Review only an explicitly consented, current task revision in the
        # same isolated PostgreSQL workflow used for the other community APIs.
        restored_task = _checked(employer.put(task_url+"/"+task["id"]+"/state", headers=task_headers,
                                 json={"state":"draft","expected_version":archived_task["version"]}))["task"]
        company_name = _checked(employer.get(task_url))["company_name"]
        review_url = task_url+"/"+task["id"]+"/publication"
        submitted_review = _checked(employer.post(review_url, headers=task_headers,
                           json={"expected_version":restored_task["version"],"expected_review_version":0,
                                 "company_name":company_name,"publish_consent":True}))["review"]
        assert _checked(candidate.get("/api/community/task-catalog"))["tasks"] == []
        admin_headers = {**XHR,"X-Community-Actor":str(_checked(admin.get("/api/me"))["user"]["id"])}
        review = _checked(admin.patch("/api/admin/community/employer-task-reviews/"+task["id"],
                          headers=admin_headers, json={"expected_version":restored_task["version"],
                          "expected_review_version":submitted_review["version"],"decision":"approve"}))["review"]
        assert review["status"] == "approved"
        assert _checked(candidate.get("/api/community/task-catalog",params={"q":"ЛОГИСТИКА"}))["tasks"][0]["id"] == task["id"]
        changed = _checked(employer.put(task_url+"/"+task["id"],headers=task_headers,
                           json={**task_fields,"title":"Новая редакция аудита",
                                 "expected_version":restored_task["version"]}))["task"]
        assert changed["version"] == restored_task["version"]+1
        assert _checked(candidate.get("/api/community/task-catalog"))["tasks"] == []
        assert admin.patch("/api/admin/community/employer-task-reviews/"+task["id"],
                           headers=admin_headers,json={"expected_version":restored_task["version"],
                           "expected_review_version":review["version"],"decision":"hide","reason":"Уточнить текст"}).status_code == 409
        listing = _checked(visitor.get("/api/community/people", params={"q": "НАСТАВНИК", "city": "МОСКВА"}))
        assert listing["total"] >= 1
        assert all(person["city"] == "Москва" for person in listing["people"])
        assert all("user_id" not in person and "email" not in person and "phone" not in person for person in listing["people"])

        # Opposite-direction simultaneous attempts serialize to the same pair.
        def request(client, public_id):
            return client.post("/api/community/connections", headers=XHR, json={
                "public_id": public_id, "purpose": "mentoring", "note": "Обсудим обучение коллег",
            })

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(request, candidate, two["public_id"])
            second = pool.submit(request, other, one["public_id"])
            rows = [_checked(first.result())["connection"], _checked(second.result())["connection"]]
        assert rows[0]["id"] == rows[1]["id"]
        connection_id = rows[0]["id"]
        sender, recipient = (candidate, other) if rows[0]["direction"] == "outgoing" else (other, candidate)
        assert employer.get("/api/community/connections/" + connection_id).status_code in (403, 404)
        assert sender.post("/api/community/connections/" + connection_id + "/respond", headers=XHR,
                           json={"decision": "accept"}).status_code == 403
        accepted = _checked(recipient.post(
            "/api/community/connections/" + connection_id + "/respond", headers=XHR, json={"decision": "accept"},
        ))["connection"]
        assert accepted["status"] == "accepted" and accepted["can_message"]
        circle_url = "/api/community/circle"
        assert visitor.get(circle_url).status_code == 401
        assert candidate.get(circle_url).status_code == 409
        circle = _checked(candidate.get(circle_url, headers=today_headers, params={"q":"Наставник"}))
        assert [row["connection_id"] for row in circle["connections"]["entries"]] == [connection_id]
        assert [row["public_id"] for row in circle["people"]["people"]] == [two["public_id"]]
        assert {row["slug"] for row in circle["groups"]} == {"engineering","travel"}
        assert not circle["people"]["people"][0]["following"]
        assert _checked(candidate.post("/api/community/feed/follows",headers=today_headers,
                                      json={"public_id":two["public_id"]}))["following"]
        circle = _checked(candidate.get(circle_url,headers=today_headers,params={"q":"Наставник"}))
        assert circle["people"]["people"][0]["following"]
        assert circle["follows"]["entries"][0]["public_id"] == two["public_id"]
        _checked(candidate.request("DELETE","/api/community/feed/follows/"+two["public_id"],headers=today_headers,json={}))
        assert _checked(candidate.get(circle_url,headers=today_headers))["people"]["people"] == []
        from datetime import datetime, timedelta, timezone
        meeting_url = "/api/community/meetings"
        meeting_admin = "/api/admin/community/meetings"
        moderator_headers = {**XHR,"X-Community-Actor":str(_checked(admin.get("/api/me"))["user"]["id"])}
        meeting = _checked(candidate.post(meeting_url,headers=today_headers,json={
            "title":"Учебная прогулка","description":"Встреча для обсуждения профессионального опыта.",
            "category":"walk","format":"offline","city":"Москва","venue":"Вход в городской парк",
            "start_local":(datetime.now(timezone(timedelta(hours=3)))+timedelta(days=7)).strftime("%Y-%m-%dT%H:%M"),
            "capacity":2,"client_key":str(uuid4()),
        }))["meeting"]
        meeting_path = meeting_url+"/"+meeting["id"]
        assert _checked(other.get(meeting_url,headers=other_headers))["entries"] == []
        pending = _checked(candidate.post(meeting_path+"/submit",headers=today_headers,json={
            "expected_version":meeting["version"],"publish_consent":True,"safety_confirmed":True}))["meeting"]
        approved = _checked(admin.patch(meeting_admin+"/"+meeting["id"],headers=moderator_headers,json={
            "expected_version":pending["version"],"decision":"approve"}))["meeting"]
        joined = _checked(other.put(meeting_path+"/rsvp",headers=other_headers,json={
            "expected_version":approved["version"],"join_consent":True}))["meeting"]
        assert joined["joined"] and joined["places_left"] == 1
        assert _checked(other.get(meeting_url,headers=other_headers,params={"view":"joined"}))["entries"][0]["id"] == meeting["id"]
        today_meetings = _checked(other.get(activity_url, headers=other_headers))["meetings"]
        assert today_meetings == {
            "entries": [{key: approved[key] for key in ("id", "title", "starts_at", "format", "city")}],
            "has_more": False, "has_unavailable": False,
        }
        assert _checked(candidate.get(activity_url, headers=today_headers))["meetings"]["entries"] == []
        # A retained PostgreSQL RSVP still occupies its seat while an account is
        # disabled; reactivation must not restore an uncounted reservation.
        status_path = "/api/admin/users/" + other_headers["X-Community-Actor"] + "/status"
        _checked(admin.patch(status_path, headers=XHR, json={"status": "disabled"}))
        assert other.get("/api/me").status_code == 401
        assert _checked(candidate.get(meeting_url, headers=today_headers,
                                      params={"view": "mine"}))["entries"][0]["places_left"] == 1
        _checked(admin.patch(status_path, headers=XHR, json={"status": "active"}))
        _checked(other.post("/api/login", headers=XHR, json={
            "email": "community-other@example.invalid", "password": PASSWORD,
        }))
        restored = _checked(other.put(meeting_path+"/rsvp", headers=other_headers, json={
            "expected_version": approved["version"], "join_consent": True,
        }))["meeting"]
        assert restored["joined"] and restored["places_left"] == 1
        _checked(candidate.post(meeting_path+"/cancel",headers=today_headers,json={"expected_version":approved["version"]}))
        assert _checked(other.get(meeting_url,headers=other_headers,params={"view":"joined"}))["entries"][0]["status"] == "cancelled"
        assert _checked(other.get(activity_url, headers=other_headers))["meetings"] == {
            "entries": [], "has_more": False, "has_unavailable": True,
        }
        _checked(other.delete(meeting_path+"/rsvp",headers=other_headers))
        assert _checked(other.get(activity_url, headers=other_headers))["meetings"] == {
            "entries": [], "has_more": False, "has_unavailable": False,
        }
        key = str(uuid4())

        def send():
            return sender.post("/api/community/connections/" + connection_id + "/messages", headers=XHR,
                               json={"body": "Предлагаю составить учебный план", "client_key": key})

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(send) for _ in range(2)]
            messages = [_checked(result.result())["message"] for result in results]
        assert messages[0]["id"] == messages[1]["id"]
        history = _checked(recipient.get("/api/community/connections/" + connection_id + "/messages"))
        assert len(history["messages"]) == 1
        assert history["messages"][0]["mine"] is False

        # Exercise the real PostgreSQL cursor comparison with a full history;
        # direct fixture inserts avoid overriding the actual anti-spam limit.
        with postgres_database(runtime_db) as db:
            sender_id = db.execute("SELECT sender_id FROM community_connections WHERE id=?", (connection_id,)).fetchone()[0]
            for index in range(60):
                db.execute("INSERT INTO community_messages(id,connection_id,sender_id,client_key,body,created_at) VALUES(?,?,?,?,?,?)",
                           (uuid4().hex, connection_id, sender_id, str(uuid4()), f"Учебное сообщение {index}",
                            f"2026-01-01T12:00:{index:02d}.000000+00:00"))
        newest = _checked(recipient.get("/api/community/connections/" + connection_id + "/messages"))
        assert len(newest["messages"]) == 50 and newest["has_more"] is True
        older = _checked(recipient.get("/api/community/connections/" + connection_id + "/messages",
                                       params={"before": newest["next_before"]}))
        all_ids = [item["id"] for item in older["messages"] + newest["messages"]]
        assert len(all_ids) == len(set(all_ids)) == 61
        assert older["has_more"] is False

        blocked = _checked(recipient.post("/api/community/connections/" + connection_id + "/block", headers=XHR))["connection"]
        assert blocked["status"] == "blocked" and not blocked["can_message"]
        assert sender.post("/api/community/connections/" + connection_id + "/messages", headers=XHR,
                           json={"body": "Запрещённое сообщение после блока", "client_key": str(uuid4())}).status_code in (403, 409)
        hidden = _checked(candidate.request("DELETE", "/api/community/profile/publication", headers=XHR,
                                            json={"expected_version": one["version"]}))["profile"]
        assert hidden["status"] == "hidden" and not hidden["consent_at"]
        assert visitor.get("/api/community/people/" + one["public_id"]).status_code == 404
        assert candidate.post("/api/community/profile/submit", headers=XHR,
                              json={"expected_version": one["version"], "publish_consent": True}).status_code == 409
        assert admin.patch("/api/admin/community/profiles/" + one["public_id"], headers=XHR,
                           json={"expected_version": one["version"], "decision": "approve", "reason": ""}).status_code == 409
        with postgres_database(runtime_db) as db:
            assert db.execute("SELECT COUNT(*) FROM community_connections").fetchone()[0] == 1
            assert db.execute("SELECT COUNT(*) FROM job_applications").fetchone()[0] == 0
            assert db.execute("SELECT COUNT(*) FROM invitations").fetchone()[0] == 0


@pytest.mark.parametrize("restriction", ["privacy", "disabled"])
def test_task_interest_retries_and_restriction_locks_in_postgresql(runtime_db, monkeypatch, restriction):
    """The real database serializes mutually consented proposals and restrictions."""
    from app import community as community_module
    from app import employer_task_interests as interest_module
    from test_employer_task_interests import approved_task, proposal, decision, history, checked

    for key, value in {
        "OPYT50_ADMIN_MFA_MODE": "off", "OPYT50_MAIL_WORKER_ENABLED": "0",
        "OPYT50_SMTP_HOST": "", "OPYT50_MAIL_FROM": "", "OPYT50_ENV": "development",
        "OPYT50_PUBLIC_URL": "",
    }.items():
        monkeypatch.setenv(key, value)
    with postgres_database(runtime_db) as db:
        password_hash = make_password_hash(PASSWORD)
        db.execute("UPDATE users SET password_hash=?", (password_hash,))
        db.execute("INSERT INTO users(id,email,password_hash,role,name) VALUES(3,?,?,'admin','Модератор')",
                   ("task-admin@example.invalid", password_hash))
    app = create_app("unused-pg-task-interests")
    with ExitStack() as stack:
        clients = {key: stack.enter_context(TestClient(app, base_url="https://testserver"))
                   for key in ("first", "employer", "admin")}
        ids = {"first": 1, "employer": 2, "admin": 3}
        for key, email in (("first", "c@example.invalid"), ("employer", "e@example.invalid"),
                           ("admin", "task-admin@example.invalid")):
            checked(clients[key].post("/api/login", headers=XHR, json={"email": email, "password": PASSWORD}))
        profile = _profile(clients["first"], "Специалист проекта")
        _publish(clients["first"], clients["admin"], profile)
        task, review, _ = approved_task(clients, ids)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(proposal, clients, ids, task, review) for _ in range(2)]
            rows = [checked(future.result())["interest"] for future in futures]
        assert rows[0]["id"] == rows[1]["id"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(decision, clients, ids, rows[0]) for _ in range(2)]
            accepted = [checked(future.result())["interest"] for future in futures]
        assert accepted[0] == accepted[1] and accepted[0]["can_message"]
        second_task, second_review, _ = approved_task(clients, ids, title="Вторая задача компании")
        pending = checked(proposal(clients, ids, second_task, second_review))["interest"]

        # Pause a real restrictive request immediately after it acquires its
        # actor lock; acceptance must wait and then see the committed guard.
        # Events establish the ordering, without depending on sleep timing.
        restriction_locked, acceptance_started, release_restriction = Event(), Event(), Event()
        real_lock = community_module._lock_actors

        def held_restriction_lock(db, *actors):
            real_lock(db, *actors)
            if actors == (ids["first"],):
                restriction_locked.set()
                assert release_restriction.wait(10), "Restriction lock test was not released"

        def accepting_lock(db, *actors):
            acceptance_started.set()
            real_lock(db, *actors)

        monkeypatch.setattr(community_module, "_lock_actors", held_restriction_lock)
        monkeypatch.setattr(interest_module, "_lock_actors", accepting_lock)

        def restrict():
            if restriction == "privacy":
                return clients["first"].post("/api/account/privacy-requests", headers=XHR,
                                              json={"kind": "stop_processing"})
            return clients["admin"].patch("/api/admin/users/1/status", headers=XHR,
                                           json={"status": "disabled"})

        with ThreadPoolExecutor(max_workers=2) as pool:
            restricted = pool.submit(restrict)
            try:
                assert restriction_locked.wait(10), "Restriction did not acquire the common actor lock"
                rejected = pool.submit(decision, clients, ids, pending)
                assert acceptance_started.wait(10), "Acceptance did not reach its actor lock"
            finally:
                release_restriction.set()
            assert restricted.result().status_code in {200, 201}
            assert rejected.result().status_code == 409
        employer_history = history(clients, ids, "employer")["interests"]
        assert all(not row["available"] and not row["can_message"] for row in employer_history)
        assert all(row["note"] == "" and row["task"] is None for row in employer_history)
        with postgres_database(runtime_db) as db:
            assert db.execute("SELECT COUNT(*) FROM community_connections").fetchone()[0] == 1
            assert db.execute("SELECT status FROM community_employer_task_interests WHERE id=?",
                              (pending["id"],)).fetchone()[0] == "pending"
            assert db.execute("SELECT COUNT(*) FROM community_employer_task_interests").fetchone()[0] == 2

