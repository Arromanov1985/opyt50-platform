"""The circle exposes only one's own relationships and explicit public matching."""
from test_community import community, HEADERS, publish, mutate, connect

URL = "/api/community/circle"


def headers(ids, name):
    return {**HEADERS, "X-Community-Actor": str(ids[name])}


def test_circle_uses_own_graph_and_explicit_public_interests(community):
    _, clients, ids = community
    first, second, outsider, admin, employer, visitor = (
        clients[k] for k in ("first", "second", "outsider", "admin", "employer", "visitor")
    )
    h1, h2, h3 = (headers(ids, k) for k in ("first","second","outsider"))
    assert visitor.get(URL).status_code == 401
    assert first.get(URL).status_code == 409
    assert first.get(URL, headers=h2).status_code == 409
    assert employer.get(URL, headers=headers(ids,"employer")).status_code == 403
    assert admin.get(URL).status_code == 403
    blank = first.get(URL, headers=h1)
    assert blank.status_code == 200 and blank.headers["cache-control"] == "no-store"
    assert blank.json()["people"]["people"] == [] and blank.json()["groups"] == []
    a = publish(clients, "first", headline="Книги и путешествия", city="Москва")
    b = publish(clients, "second", headline="Книги и культура", city="Москва")
    c = publish(clients, "outsider", headline="Книги и театр", city="Тула")
    assert mutate(first,"PUT","/api/community/groups/culture/membership").status_code == 200
    assert mutate(second,"PUT","/api/community/groups/travel/membership").status_code == 200
    assert mutate(first,"POST","/api/community/feed/follows",{"public_id":b["public_id"]}).status_code == 200
    # A follow is not a connection. Pending requests are not accepted relationships.
    assert first.get(URL,headers=h1).json()["connections"]["entries"] == []
    connection = connect(clients,b["public_id"])
    pending = first.get(URL,headers=h1).json()
    assert pending["connections"]["entries"] == []
    assert second.get(URL,headers=h2).json()["attention"]["pending_requests"] == 1
    assert mutate(second,"POST","/api/community/connections/"+connection["id"]+"/respond",{"decision":"accept"}).status_code == 200
    payload = first.get(URL,headers=h1,params={"q":"КНИГИ","city":"москва"}).json()
    assert [r["public_id"] for r in payload["people"]["people"]] == [b["public_id"]]
    assert payload["people"]["people"][0]["following"] is True
    assert [r["connection_id"] for r in payload["connections"]["entries"]] == [connection["id"]]
    assert [r["public_id"] for r in payload["follows"]["entries"]] == [b["public_id"]]
    assert [r["slug"] for r in payload["groups"]] == ["culture"]
    assert set(payload["groups"][0]) == {"slug","name","category"}
    assert "travel" not in str(payload)
    assert "email" not in str(payload) and "phone" not in str(payload) and "user_id" not in str(payload)
    outside = outsider.get(URL,headers=h3).json()
    assert outside["connections"]["entries"] == [] and outside["follows"]["entries"] == []
    assert outside["groups"] == [] and outside["people"]["people"] == []
    assert second.get(URL,headers=h2).json()["follows"]["entries"] == []
    # Search does not persist preferences.
    assert first.get("/api/community/recommendations").json()["settings"]["revision"] is None
    assert first.get(URL,headers=h1).json()["people"]["people"] == []
    # Blocking hides recommendations and current connections; own old follow
    # remains removable without disclosing the blocked profile's name.
    assert mutate(first,"POST","/api/community/connections/"+connection["id"]+"/block").status_code == 200
    blocked = first.get(URL,headers=h1,params={"q":"Книги","city":"Москва"}).json()
    assert blocked["people"]["people"] == [] and blocked["connections"]["entries"] == []
    assert blocked["follows"]["entries"][0]["available"] == 0
    assert blocked["follows"]["entries"][0]["public_name"] is None
    assert mutate(first,"DELETE","/api/community/feed/follows/"+b["public_id"]).status_code == 200
    assert first.get(URL,headers=h1).json()["follows"]["entries"] == []
    assert mutate(outsider,"POST","/api/account/privacy-requests",{"kind":"stop_processing"}).status_code == 201
    assert first.get(URL,headers=h1,params={"q":"Книги"}).json()["people"]["people"] == []
    assert mutate(first,"POST","/api/account/privacy-requests",{"kind":"stop_processing"}).status_code == 201
    assert first.get(URL,headers=h1).status_code == 403
    page=visitor.get("/community/circle")
    assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
    assert 'data-community-page="circle"' in page.text
