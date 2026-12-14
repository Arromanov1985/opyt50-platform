"""Private revision-bound proposals and explicit discussion consent, synthetic data."""
from concurrent.futures import ThreadPoolExecutor
import json

import pytest

from app.db import database
from app.privacy_disposal import impact_preview
from test_community import community, connect, mutate, publish, register
from test_employer_tasks import payload, write, URL as TASKS
from test_employer_task_reviews import CAT, QUEUE, review_payload

URL = "/api/community/task-interests"


def checked(response):
    assert response.status_code == 200, response.text
    return response.json()


def approved_task(clients, ids, **changes):
    data = payload(**changes)
    task = checked(write(clients["employer"], ids["employer"], "POST", TASKS, data))["task"]
    review = approve_task(clients, ids, task)
    return task, review, data


def approve_task(clients, ids, task, previous=0):
    name = checked(clients["employer"].get(TASKS))["company_name"]
    review = checked(write(clients["employer"], ids["employer"], "POST",
                           TASKS + "/" + task["id"] + "/publication",
                           review_payload(task, previous, name)))["review"]
    return checked(write(clients["admin"], ids["admin"], "PATCH", QUEUE + "/" + task["id"], {
        "expected_version": task["version"], "expected_review_version": review["version"],
        "decision": "approve",
    }))["review"]


def proposal(clients, ids, task, review, who="first", **changes):
    return write(clients[who], ids[who], "POST", CAT + "/" + task["id"] + "/interest", {
        "expected_version": task["version"], "expected_review_version": review["version"],
        "note": "Помогу разобрать процессы и обучить коллег.", "discussion_consent": True, **changes,
    })


def decision(clients, ids, interest, value="accept", who="employer", **changes):
    return write(clients[who], ids[who], "POST", URL + "/" + interest["id"] + "/respond", {
        "expected_version": interest["version"], "decision": value,
        "discussion_consent": value == "accept", **changes,
    })


def history(clients, ids, who="first", **params):
    response = clients[who].get(URL, headers={"X-Community-Actor": str(ids[who])}, params=params)
    assert response.headers["cache-control"] == "no-store"
    return checked(response)


def test_task_bound_mutual_consent_creates_one_conversation_and_private_history(community):
    app, clients, ids = community
    profile = publish(clients)
    task, review, _ = approved_task(clients, ids)
    assert history(clients, ids)["interests"] == []
    assert clients["first"].get(CAT).json()["tasks"][0]["interest"] is None
    response = proposal(clients, ids, task, review)
    interest = checked(response)["interest"]
    assert response.headers["cache-control"] == "no-store"
    assert interest["status"] == "pending" and interest["can_cancel"]
    assert not interest["can_respond"] and not interest["can_message"]
    assert interest["connection_id"] is None
    assert interest["task"]["id"] == task["id"]
    assert checked(proposal(clients, ids, task, review))["interest"] == interest
    assert proposal(clients, ids, task, review, note="Другая записка").status_code == 409
    assert history(clients, ids, "outsider")["interests"] == []
    incoming = history(clients, ids, "employer")["interests"][0]
    assert incoming["direction"] == "incoming" and incoming["can_respond"] and incoming["can_decline"]
    assert incoming["counterpart"]["public_id"] == profile["public_id"]
    assert not incoming["can_cancel"]
    accepted = checked(decision(clients, ids, interest))["interest"]
    assert accepted["status"] == "accepted" and accepted["version"] == 2
    assert accepted["can_message"] and accepted["connection_status"] == "accepted"
    assert checked(decision(clients, ids, interest))["interest"] == accepted
    owned = history(clients, ids)["interests"][0]
    assert owned["connection_id"] == accepted["connection_id"] and owned["can_message"]
    catalog = checked(clients["first"].get(CAT, params={"task": task["id"]}))["tasks"]
    assert catalog[0]["interest"] == owned
    assert checked(clients["first"].get(CAT, params={"task": "unavailable"}))["tasks"] == []
    connection_url = "/api/community/connections/" + accepted["connection_id"]
    connection = checked(clients["first"].get(connection_url))["connection"]
    assert connection["status"] == "accepted" and connection["purpose"] == "projects"
    for private_value in ("email", "phone", "candidate_id", "employer_id", "Закрытое имя владельца"):
        assert private_value not in json.dumps(owned, ensure_ascii=False)
    cancelled = checked(write(clients["first"], ids["first"], "POST", URL + "/" + interest["id"] + "/cancel",
                              {"expected_version": owned["version"]}))["interest"]
    assert cancelled["status"] == "cancelled" and not cancelled["can_cancel"]
    assert not cancelled["can_message"]
    assert checked(clients["first"].get(connection_url))["connection"]["status"] == "accepted"
    assert proposal(clients, ids, task, review).status_code == 409
    with database(app.state.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM community_connections").fetchone()[0] == 1
        row = db.execute("SELECT * FROM community_employer_task_interests").fetchone()
        assert row["discussion_consent_at"] and row["employer_consent_at"]
        events = db.execute("SELECT detail FROM security_events WHERE event_type LIKE 'task_interest_%'").fetchall()
        assert len(events) == 3 and all(interest["note"] not in event["detail"] for event in events)


def test_actor_csrf_roles_consent_and_public_profile_are_required(community):
    app, clients, ids = community
    task, review, _ = approved_task(clients, ids)
    first, visitor = clients["first"], clients["visitor"]
    path = CAT + "/" + task["id"] + "/interest"
    data = {"expected_version": task["version"], "expected_review_version": review["version"],
            "discussion_consent": True}
    assert visitor.get(URL).status_code == 401
    assert first.get(URL).status_code == 409
    assert first.get(URL, headers={"X-Community-Actor": str(ids["second"])}).status_code == 409
    assert clients["admin"].get(URL, headers={"X-Community-Actor": str(ids["admin"])}).status_code == 403
    assert first.post(path, json=data).status_code == 403
    assert mutate(first, "POST", path, data).status_code == 409
    assert write(first, ids["second"], "POST", path, data).status_code == 409
    assert proposal(clients, ids, task, review).status_code == 403
    publish(clients)
    for changes in ({"discussion_consent": False}, {"discussion_consent": "true"},
                    {"note": "Обсудим: person@example.invalid"}, {"note": "x" * 501},
                    {"status": "accepted"}, {"connection_id": "other"}):
        assert proposal(clients, ids, task, review, **changes).status_code == 422
    assert proposal(clients, ids, task, review, who="employer").status_code == 403
    assert proposal(clients, ids, task, review, expected_version=task["version"] + 1).status_code == 409
    assert proposal(clients, ids, task, review, expected_review_version=review["version"] + 1).status_code == 409
    interest = checked(proposal(clients, ids, task, review, note=""))["interest"]
    assert decision(clients, ids, interest, who="first").status_code == 403
    assert decision(clients, ids, interest, discussion_consent=False).status_code == 422
    assert decision(clients, ids, interest, discussion_consent="true").status_code == 422
    assert decision(clients, ids, interest, expected_version=4).status_code == 409
    outsider_employer = register(visitor, "different-company@example.invalid", "employer")
    assert write(visitor, outsider_employer, "POST", URL + "/" + interest["id"] + "/respond", {
        "expected_version": 1, "decision": "accept", "discussion_consent": True,
    }).status_code == 404
    assert write(clients["second"], ids["second"], "POST", URL + "/" + interest["id"] + "/cancel",
                 {"expected_version": 1}).status_code == 404
    assert write(clients["employer"], ids["employer"], "POST", URL + "/" + interest["id"] + "/cancel",
                 {"expected_version": 1}).status_code == 403
    with database(app.state.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM community_connections").fetchone()[0] == 0


@pytest.mark.parametrize("revocation", ["edit", "archive", "withdraw_task", "withdraw_profile", "hide_review", "rename_company"])
def test_revoked_revision_redacts_history_and_cannot_be_accepted(community, revocation):
    app, clients, ids = community
    profile = publish(clients)
    task, review, data = approved_task(clients, ids)
    interest = checked(proposal(clients, ids, task, review))["interest"]
    task_url = TASKS + "/" + task["id"]
    if revocation == "edit":
        checked(write(clients["employer"], ids["employer"], "PUT", task_url, {
            **{k: v for k, v in data.items() if k != "client_key"},
            "expected_version": task["version"], "title": "Новый приватный заголовок",
        }))
    elif revocation == "archive":
        checked(write(clients["employer"], ids["employer"], "PUT", task_url + "/state",
                      {"expected_version": task["version"], "state": "archived"}))
    elif revocation == "withdraw_task":
        checked(write(clients["employer"], ids["employer"], "DELETE", task_url + "/publication",
                      {"expected_version": task["version"], "expected_review_version": review["version"]}))
    elif revocation == "withdraw_profile":
        checked(mutate(clients["first"], "DELETE", "/api/community/profile/publication",
                       {"expected_version": profile["version"]}))
    elif revocation == "hide_review":
        checked(write(clients["admin"], ids["admin"], "PATCH", QUEUE + "/" + task["id"], {
            "expected_version": task["version"], "expected_review_version": review["version"],
            "decision": "hide", "reason": "Нужна новая проверка",
        }))
    else:
        with database(app.state.db_path) as db:
            db.execute("UPDATE employer_profiles SET company_name='Новое непроверенное имя' WHERE user_id=?",
                       (ids["employer"],))
    assert decision(clients, ids, interest).status_code == 409
    row = history(clients, ids, "employer")["interests"][0]
    assert row["task"] is None and not row["available"] and not row["can_respond"]
    assert row["note"] == "" and row["counterpart"]["public_id"] is None
    assert row["connection_id"] is None and not row["can_message"]
    assert "Новый приватный заголовок" not in json.dumps(row, ensure_ascii=False)
    own = history(clients, ids)["interests"][0]
    assert own["task"] is None and own["note"] == interest["note"] and own["can_cancel"]
    # Declining an unavailable proposal safely closes the employer's inbox.
    declined = checked(decision(clients, ids, interest, "decline"))["interest"]
    assert declined["status"] == "declined"
    assert checked(decision(clients, ids, interest, "decline"))["interest"] == declined
    with database(app.state.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM community_connections").fetchone()[0] == 0


def test_reapproval_requires_new_proposal_even_without_task_content_change(community):
    _, clients, ids = community
    publish(clients)
    task, review, _ = approved_task(clients, ids)
    old = checked(proposal(clients, ids, task, review))["interest"]
    withdrawn = checked(write(clients["employer"], ids["employer"], "DELETE",
                              TASKS + "/" + task["id"] + "/publication", {
                                  "expected_version": task["version"],
                                  "expected_review_version": review["version"],
                              }))["review"]
    new_review = approve_task(clients, ids, task, withdrawn["version"])
    assert new_review["task_version"] == review["task_version"]
    assert new_review["version"] > review["version"]
    assert decision(clients, ids, old).status_code == 409
    assert proposal(clients, ids, task, review).status_code == 409
    assert clients["first"].get(CAT).json()["tasks"][0]["interest"] is None
    new = checked(proposal(clients, ids, task, new_review))["interest"]
    assert new["id"] != old["id"] and new["review_version"] == new_review["version"]
    assert checked(decision(clients, ids, new))["interest"]["can_message"]


@pytest.mark.parametrize("terminal", ["declined", "cancelled", "blocked"])
def test_terminal_connection_is_never_reopened_by_task_interest(community, terminal):
    app, clients, ids = community
    profile = publish(clients)
    task, review, _ = approved_task(clients, ids)
    interest = checked(proposal(clients, ids, task, review))["interest"]
    connection = connect(clients, profile["public_id"], sender="employer")
    path = "/api/community/connections/" + connection["id"]
    if terminal == "declined":
        checked(mutate(clients["first"], "POST", path + "/respond", {"decision": "decline"}))
    elif terminal == "cancelled":
        checked(mutate(clients["employer"], "POST", path + "/cancel"))
    else:
        checked(mutate(clients["first"], "POST", path + "/block"))
    assert decision(clients, ids, interest).status_code == 409
    assert proposal(clients, ids, task, review).status_code in {404, 409}
    assert not history(clients, ids, "employer")["interests"][0]["can_respond"]
    assert checked(clients["first"].get(path))["connection"]["status"] == terminal
    with database(app.state.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM community_connections").fetchone()[0] == 1
        assert db.execute("SELECT status FROM community_employer_task_interests").fetchone()[0] == "pending"


def test_unrelated_pending_connection_requires_its_own_recipient_confirmation(community):
    _, clients, ids = community
    profile = publish(clients)
    task, review, _ = approved_task(clients, ids)
    connection = connect(clients, profile["public_id"], sender="employer")
    interest = checked(proposal(clients, ids, task, review))["interest"]
    accepted = checked(decision(clients, ids, interest))["interest"]
    assert accepted["status"] == "accepted"
    assert accepted["connection_id"] == connection["id"] and accepted["connection_status"] == "pending"
    assert not accepted["can_message"]
    path = "/api/community/connections/" + connection["id"]
    preserved = checked(clients["employer"].get(path))["connection"]
    assert preserved["status"] == "pending" and preserved["purpose"] == "mentoring"
    assert preserved["note"] == connection["note"]
    checked(mutate(clients["first"], "POST", path + "/respond", {"decision": "accept"}))
    assert history(clients, ids)["interests"][0]["can_message"]


def test_multiple_tasks_reuse_accepted_pair_without_changing_original_consent(community):
    app, clients, ids = community
    profile = publish(clients)
    connection = connect(clients, profile["public_id"], sender="employer")
    checked(mutate(clients["first"], "POST", "/api/community/connections/" + connection["id"] + "/respond",
                   {"decision": "accept"}))
    interests = []
    for title in ("Проект учёта запасов", "Обучение новой команды"):
        task, review, _ = approved_task(clients, ids, title=title)
        interest = checked(proposal(clients, ids, task, review))["interest"]
        accepted = checked(decision(clients, ids, interest))["interest"]
        assert accepted["connection_id"] == connection["id"] and accepted["can_message"]
        interests.append(accepted)
    checked(write(clients["first"], ids["first"], "POST", URL + "/" + interests[0]["id"] + "/cancel",
                  {"expected_version": interests[0]["version"]}))
    remaining = history(clients, ids, status="accepted")["interests"]
    assert len(remaining) == 1 and remaining[0]["id"] == interests[1]["id"] and remaining[0]["can_message"]
    with database(app.state.db_path) as db:
        rows = db.execute("SELECT * FROM community_connections").fetchall()
        assert len(rows) == 1 and rows[0]["purpose"] == "mentoring" and rows[0]["note"] == connection["note"]


@pytest.mark.parametrize("restricted", ["first", "employer"])
def test_privacy_restriction_hides_third_party_content_preserves_export_and_withdrawal(community, restricted):
    app, clients, ids = community
    publish(clients)
    task, review, _ = approved_task(clients, ids)
    interest = checked(proposal(clients, ids, task, review))["interest"]
    request = mutate(clients[restricted], "POST", "/api/account/privacy-requests", {"kind": "stop_processing"})
    assert request.status_code == 201
    assert decision(clients, ids, interest).status_code == 409
    assert proposal(clients, ids, task, review).status_code in {403, 404, 409}
    hidden = history(clients, ids, "employer")["interests"][0]
    assert hidden["note"] == "" and hidden["task"] is None and not hidden["can_respond"]
    assert hidden["can_decline"] is (restricted != "employer")
    candidate_export = checked(clients["first"].get("/api/account/data-export"))["sections"]["my_task_interests"]
    assert len(candidate_export) == 1 and candidate_export[0]["note"] == interest["note"]
    employer_export = checked(clients["employer"].get("/api/account/data-export"))["sections"]["my_task_interest_decisions"]
    assert len(employer_export) == 1
    assert not {"candidate_id", "note", "public_name", "phone", "email"}.intersection(employer_export[0])
    assert checked(clients["second"].get("/api/account/data-export"))["sections"]["my_task_interests"] == []
    withdrawn = checked(write(clients["first"], ids["first"], "POST", URL + "/" + interest["id"] + "/cancel",
                              {"expected_version": interest["version"]}))["interest"]
    assert withdrawn["status"] == "cancelled"
    assert checked(write(clients["first"], ids["first"], "POST", URL + "/" + interest["id"] + "/cancel",
                         {"expected_version": interest["version"]}))["interest"] == withdrawn
    with database(app.state.db_path) as db:
        impact = impact_preview(db, request.json()["request"]["request_key"])
        key = "employer_task_interests" if restricted == "first" else "employer_task_interests_affected"
        assert impact["counts"][key] == 1 and impact["automatic_deletion"] is False
        assert db.execute("SELECT COUNT(*) FROM community_connections").fetchone()[0] == 0


def test_rate_limited_acceptance_cannot_commit_an_orphan_connection(community):
    app, clients, ids = community
    publish(clients)
    task, review, _ = approved_task(clients, ids)
    interest = checked(proposal(clients, ids, task, review))["interest"]
    from app.main import consume_security_rate_limit
    with database(app.state.db_path) as db:
        for _ in range(60):
            consume_security_rate_limit(db, "task-interest-response", str(ids["employer"]), 60, 3600)
    response = decision(clients, ids, interest)
    assert response.status_code == 429 and int(response.headers["retry-after"]) > 0
    with database(app.state.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM community_connections").fetchone()[0] == 0
        assert db.execute("SELECT status FROM community_employer_task_interests").fetchone()[0] == "pending"


def test_concurrent_retries_keep_one_interest_and_one_connection(community):
    app, clients, ids = community
    publish(clients)
    task, review, _ = approved_task(clients, ids)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(proposal, clients, ids, task, review) for _ in range(2)]
        rows = [checked(future.result())["interest"] for future in futures]
    assert rows[0]["id"] == rows[1]["id"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(decision, clients, ids, rows[0]) for _ in range(2)]
        accepted = [checked(future.result())["interest"] for future in futures]
    assert accepted[0] == accepted[1] and accepted[0]["can_message"]
    with database(app.state.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM community_employer_task_interests").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM community_connections").fetchone()[0] == 1


def test_history_filters_ownership_and_status_before_pagination_without_writes(community):
    app, clients, ids = community
    publish(clients)
    task, review, _ = approved_task(clients, ids)
    interest = checked(proposal(clients, ids, task, review))["interest"]
    with database(app.state.db_path) as db:
        # A long unrelated history must not consume this viewer's first page.
        for revision in range(100, 120):
            db.execute("""INSERT INTO community_employer_task_interests
                       (id,task_id,candidate_id,task_version,review_version,note,status,
                        discussion_consent_at,created_at,updated_at)
                       VALUES(?,?,?,?,?,'Чужое предложение','declined','2026','2026','2999')""",
                       ("unrelated-" + str(revision), task["id"], ids["second"], revision, 2))
    own = history(clients, ids)
    assert [row["id"] for row in own["interests"]] == [interest["id"]]
    assert not own["has_more"] and history(clients, ids, page=2)["interests"] == []
    assert history(clients, ids, status="declined")["interests"] == []
    pending = history(clients, ids, "employer", status="pending")
    assert [row["id"] for row in pending["interests"]] == [interest["id"]] and not pending["has_more"]
    assert history(clients, ids, "employer", task="unknown")["interests"] == []
    with database(app.state.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM community_employer_task_interests").fetchone()[0] == 21
        assert db.execute("SELECT COUNT(*) FROM community_connections").fetchone()[0] == 0


def test_block_after_acceptance_redacts_task_and_disables_chat_without_reopening(community):
    _, clients, ids = community
    publish(clients)
    task, review, _ = approved_task(clients, ids)
    interest = checked(proposal(clients, ids, task, review))["interest"]
    accepted = checked(decision(clients, ids, interest))["interest"]
    path = "/api/community/connections/" + accepted["connection_id"]
    checked(mutate(clients["first"], "POST", path + "/block"))
    replay = checked(decision(clients, ids, interest))["interest"]
    assert replay["status"] == "accepted" and not replay["can_message"]
    assert replay["connection_id"] is None and replay["task"] is None and replay["note"] == ""
    assert checked(clients["first"].get(path))["connection"]["status"] == "blocked"
