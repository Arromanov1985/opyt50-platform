"""Questions reuse the moderated feed; gratitude is private and revocable."""
from app.db import database
from test_community import community, HEADERS, publish, submit_feed, moderate_feed, mutate, connect


THANKS = "/api/community/questions/thanks"
FEED = "/api/community/feed"


def headers(ids, name):
    return {**HEADERS, "X-Community-Actor": str(ids[name])}


def url(answer):
    return "/api/community/questions/answers/" + answer["id"] + "/thanks"


def setup_question(clients):
    publish(clients, "first")
    publish(clients, "second")
    admin = clients["admin"]
    question = moderate_feed(admin, submit_feed(clients["first"], kind="question",
                                               title="Как передавать знания?"))
    answer = submit_feed(clients["second"], kind="comment", title="", parent_id=question["id"])
    return question, answer


def test_private_gratitude_only_from_question_owner(community):
    app, clients, ids = community
    first, second, outsider, employer, admin, visitor = (
        clients[k] for k in ("first", "second", "outsider", "employer", "admin", "visitor")
    )
    question, answer = setup_question(clients)
    path = url(answer)
    discussion = FEED + "/" + question["id"] + "/comments"
    assert visitor.get(THANKS).status_code == 401
    assert first.get(THANKS).status_code == 409
    assert employer.get(THANKS, headers=headers(ids, "employer")).status_code == 403
    assert admin.get(THANKS).status_code == 403
    assert first.put(path, headers=headers(ids, "first"), json={}).status_code == 404
    answer = moderate_feed(admin, answer)
    assert first.get(discussion).json()["entries"][0]["can_thank"] is True
    assert "can_thank" not in second.get(discussion).json()["entries"][0]
    assert first.put(path, headers=HEADERS, json={}).status_code == 409
    assert first.put(path, headers=headers(ids, "second"), json={}).status_code == 409
    assert first.put(path, headers={"X-Community-Actor": str(ids["first"])}, json={}).status_code == 403
    for name, client in (("second", second), ("outsider", outsider)):
        assert client.put(path, headers=headers(ids, name), json={}).status_code == 404
    sent = first.put(path, headers=headers(ids, "first"), json={})
    assert sent.status_code == 200 and sent.json()["thanked"] is True
    assert sent.headers["cache-control"] == "no-store"
    assert first.put(path, headers=headers(ids, "first"), json={}).json() == sent.json()
    received = second.get(THANKS, headers=headers(ids, "second"))
    assert received.status_code == 200 and received.headers["cache-control"] == "no-store"
    entry = received.json()["entries"][0]
    assert set(entry) == {"answer_id", "question_id", "question_title", "received_at"}
    assert entry["answer_id"] == answer["id"] and entry["question_id"] == question["id"]
    assert first.get(THANKS, headers=headers(ids, "first")).json()["entries"] == []
    assert outsider.get(THANKS, headers=headers(ids, "outsider")).json()["entries"] == []
    assert "private_thanks_at" not in outsider.get(discussion).json()["entries"][0]
    assert "private_thanks_at" not in employer.get(discussion).json()["entries"][0]
    assert second.get(discussion).json()["entries"][0]["private_thanks_at"] == entry["received_at"]
    assert first.get("/api/account/data-export").json()["sections"]["my_question_thanks_sent"][0]["answer_id"] == answer["id"]
    assert second.get("/api/account/data-export").json()["sections"]["my_question_thanks_received"][0]["answer_id"] == answer["id"]
    assert outsider.get("/api/account/data-export").json()["sections"]["my_question_thanks_received"] == []
    with database(app.state.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM community_question_thanks").fetchone()[0] == 1
    own_reply = moderate_feed(admin, submit_feed(first, kind="comment", title="", parent_id=question["id"]))
    assert first.put(url(own_reply), headers=headers(ids, "first"), json={}).status_code == 404
    normal = moderate_feed(admin, submit_feed(first, kind="experience"))
    normal_reply = moderate_feed(admin, submit_feed(second, kind="comment", title="", parent_id=normal["id"]))
    assert first.put(url(normal_reply), headers=headers(ids, "first"), json={}).status_code == 404
    assert second.request("DELETE", path, headers=headers(ids, "second"), json={}).status_code == 404
    assert first.request("DELETE", path, headers=headers(ids, "first"), json={}).json()["thanked"] is False
    assert second.get(THANKS, headers=headers(ids, "second")).json()["entries"] == []
    assert first.request("DELETE", path, headers=headers(ids, "first"), json={}).status_code == 200


def test_hidden_answers_and_blocked_authors_are_not_shown(community):
    _, clients, ids = community
    first, second, admin = clients["first"], clients["second"], clients["admin"]
    question, answer = setup_question(clients)
    answer = moderate_feed(admin, answer)
    first_headers = headers(ids, "first")
    second_headers = headers(ids, "second")
    assert first.put(url(answer), headers=first_headers, json={}).status_code == 200
    assert second.get(THANKS, headers=second_headers).json()["entries"]
    hidden = mutate(second, "DELETE", FEED + "/" + answer["id"], {"expected_version": answer["version"]})
    assert hidden.status_code == 200
    assert second.get(THANKS, headers=second_headers).json()["entries"] == []
    assert first.put(url(answer), headers=first_headers, json={}).status_code == 404
    assert first.request("DELETE", url(answer), headers=first_headers, json={}).status_code == 200
    another = moderate_feed(admin, submit_feed(second, kind="comment", title="", parent_id=question["id"]))
    assert first.put(url(another), headers=first_headers, json={}).status_code == 200
    target = second.get("/api/community/profile").json()["profile"]["public_id"]
    connection = connect(clients, target, sender="first")
    assert mutate(first, "POST", "/api/community/connections/"+connection["id"]+"/block").status_code == 200
    assert second.get(THANKS, headers=second_headers).json()["entries"] == []
    assert first.put(url(another), headers=first_headers, json={}).status_code == 404
    assert first.get(FEED+"/"+question["id"]+"/comments").json()["entries"] == []


def test_question_withdrawal_and_privacy_stop_hide_received_thanks(community):
    _, clients, ids = community
    first, second, admin = clients["first"], clients["second"], clients["admin"]
    question, answer = setup_question(clients)
    answer = moderate_feed(admin, answer)
    assert first.put(url(answer), headers=headers(ids, "first"), json={}).status_code == 200
    request = mutate(first, "POST", "/api/account/privacy-requests", {"kind": "stop_processing"})
    assert request.status_code == 201
    assert second.get(THANKS, headers=headers(ids, "second")).json()["entries"] == []
    assert first.get(THANKS, headers=headers(ids, "first")).status_code == 403
    assert first.get("/api/account/data-export").json()["sections"]["my_question_thanks_sent"]
