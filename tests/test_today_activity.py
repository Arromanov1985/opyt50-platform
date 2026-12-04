"""Daily activity is a bounded, private view of existing moderated content."""
from datetime import datetime, timedelta, timezone

from app.db import database
from test_community import community, HEADERS, publish, submit_feed, moderate_feed, mutate, connect


URL = "/api/community/today/activity"
FEED = "/api/community/feed"


def headers(ids, name):
    return {**HEADERS, "X-Community-Actor": str(ids[name])}


def entries(payload, section):
    return payload[section]["entries"]


def test_today_activity_is_private_read_only_and_respects_membership(community):
    app, clients, ids = community
    first, second, outsider, admin, employer, visitor = (
        clients[k] for k in ("first", "second", "outsider", "admin", "employer", "visitor")
    )
    assert visitor.get(URL).status_code == 401
    assert first.get(URL).status_code == 409
    assert first.get(URL, headers=headers(ids, "second")).status_code == 409
    assert employer.get(URL, headers=headers(ids, "employer")).status_code == 403
    assert admin.get(URL).status_code == 403
    h1, h2, h3 = (headers(ids, k) for k in ("first", "second", "outsider"))
    empty = first.get(URL, headers=h1)
    assert empty.status_code == 200 and empty.headers["cache-control"] == "no-store"
    assert all(entries(empty.json(), section) == [] for section in ("replies", "thanks", "groups"))
    for name in ("first", "second", "outsider"):
        publish(clients, name)
    for client, slug in ((first, "travel"), (second, "travel"), (second, "garden")):
        assert mutate(client, "PUT", "/api/community/groups/"+slug+"/membership").status_code == 200
    own = moderate_feed(admin, submit_feed(first, group_slug="travel", title="Моя публикация"))
    other = moderate_feed(admin, submit_feed(second, group_slug="travel", title="Свежая поездка"))
    old = moderate_feed(admin, submit_feed(second, group_slug="travel", title="Старая поездка"))
    hidden = moderate_feed(admin, submit_feed(second, group_slug="travel", title="Скрытая поездка"))
    moderate_feed(admin, submit_feed(second, group_slug="garden", title="Чужой клуб"))
    submit_feed(second, group_slug="travel", title="На модерации")
    own_question = moderate_feed(admin, submit_feed(first, kind="question", title="Совет коллеги"))
    reply = moderate_feed(admin, submit_feed(second, kind="comment", title="", parent_id=own_question["id"]))
    other_question = moderate_feed(admin, submit_feed(second, kind="question", title="Передача опыта"))
    answer = moderate_feed(admin, submit_feed(first, kind="comment", title="", parent_id=other_question["id"]))
    thank_url = "/api/community/questions/answers/"+answer["id"]+"/thanks"
    assert second.put(thank_url, headers=h2, json={}).status_code == 200
    assert mutate(second, "DELETE", FEED+"/"+hidden["id"], {"expected_version":hidden["version"]}).status_code == 200
    ago = (datetime.now(timezone.utc)-timedelta(days=8)).isoformat(timespec="microseconds")
    with database(app.state.db_path) as db:
        db.execute("UPDATE community_feed_entries SET published_at=? WHERE id=?", (ago,old["id"]))
        unread_before = db.execute("SELECT COUNT(*) FROM community_feed_alert_reads").fetchone()[0]
    for _ in range(2):
        data = first.get(URL, headers=h1).json()
        assert [item["post_id"] for item in entries(data,"groups")] == [other["id"]]
        assert [item["reply_id"] for item in entries(data,"replies")] == [reply["id"]]
        assert [item["answer_id"] for item in entries(data,"thanks")] == [answer["id"]]
        assert set(entries(data,"groups")[0]) == {"post_id","title","group_slug","group_name","published_at"}
        assert set(entries(data,"replies")[0]) == {"reply_id","post_id","title","published_at"}
        assert set(entries(data,"thanks")[0]) == {"answer_id","post_id","title","received_at"}
    with database(app.state.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM community_feed_alert_reads").fetchone()[0] == unread_before
    outside = outsider.get(URL, headers=h3).json()
    assert all(entries(outside, section) == [] for section in ("replies","thanks","groups"))
    assert [item["post_id"] for item in entries(second.get(URL,headers=h2).json(),"groups")] == [own["id"]]
    assert mutate(first,"POST",FEED+"/alerts/"+reply["id"]+"/read").status_code == 200
    assert entries(first.get(URL,headers=h1).json(),"replies") == []
    with database(app.state.db_path) as db:
        db.execute("UPDATE community_question_thanks SET created_at=? WHERE answer_id=?", (ago,answer["id"]))
    assert entries(first.get(URL,headers=h1).json(),"thanks") == []
    assert mutate(first,"DELETE","/api/community/groups/travel/membership").status_code == 200
    assert entries(first.get(URL,headers=h1).json(),"groups") == []


def test_today_activity_filters_before_limit_and_honors_blocks(community):
    _, clients, ids = community
    first, second, outsider, admin = (clients[k] for k in ("first","second","outsider","admin"))
    for name in ("first","second","outsider"):
        publish(clients,name)
    for client in (first,second,outsider):
        assert mutate(client,"PUT","/api/community/groups/culture/membership").status_code == 200
    for i in range(5):
        moderate_feed(admin, submit_feed(outsider,group_slug="culture",title="Культурная тема "+str(i)))
    for i in range(4):
        moderate_feed(admin, submit_feed(second,group_slug="culture",title="Другая тема "+str(i)))
    h1 = headers(ids,"first")
    result = first.get(URL,headers=h1).json()["groups"]
    assert len(result["entries"]) == 3 and result["has_more"]
    target = second.get("/api/community/profile").json()["profile"]["public_id"]
    connection = connect(clients,target,sender="first")
    assert mutate(first,"POST","/api/community/connections/"+connection["id"]+"/block").status_code == 200
    result = first.get(URL,headers=h1).json()["groups"]
    assert len(result["entries"]) == 3 and result["has_more"]
    assert all(item["title"].startswith("Культурная тема") for item in result["entries"])
    assert mutate(outsider,"POST","/api/account/privacy-requests",{"kind":"stop_processing"}).status_code == 201
    assert entries(first.get(URL,headers=h1).json(),"groups") == []
    assert mutate(first,"POST","/api/account/privacy-requests",{"kind":"stop_processing"}).status_code == 201
    assert first.get(URL,headers=h1).status_code == 403
