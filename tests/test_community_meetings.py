"""Moderated meetings and private registration: real API lifecycle."""
from datetime import datetime, timedelta, timezone

import pytest

from app.db import database
from test_community import community, HEADERS, PASSWORD, publish, mutate, connect, register

URL = "/api/community/meetings"
ADMIN = "/api/admin/community/meetings"


def actor(client):
    return {**HEADERS, "X-Community-Actor": str(client.get("/api/me").json()["user"]["id"])}


def start():
    return (datetime.now(timezone(timedelta(hours=3))) + timedelta(days=10)).strftime("%Y-%m-%dT%H:%M")


def content():
    return {"title":"Прогулка по парку", "description":"Встретимся у центрального входа и обсудим любимые книги.",
            "category":"walk","format":"offline","city":"Москва","venue":"Центральный вход в городской парк",
            "start_local":start(),"capacity":2,"client_key":"synthetic-meeting-0001"}


def test_meeting_lifecycle_and_private_rsvp(community):
    app, clients, ids = community
    host, guest, other, admin, visitor, employer = (clients[k] for k in ("first","second","outsider","admin","visitor","employer"))
    h, g, o, a = map(actor,(host,guest,other,admin))
    assert visitor.get(URL).status_code == 401
    assert host.get(URL).status_code == 409
    assert host.get(URL,headers=g).status_code == 409
    assert employer.get(URL,headers=actor(employer)).status_code == 403
    assert guest.get(ADMIN,headers=g).status_code == 403
    assert host.post(URL,headers=h,json=content()).status_code == 403
    profile=publish(clients,"first")
    payload=content()
    assert host.post(URL,headers=h,json={**payload,"venue":"https://example.invalid"}).status_code == 422
    created=host.post(URL,headers=h,json=payload)
    assert created.status_code == 200, created.text
    draft=created.json()["meeting"]
    path=URL+"/"+draft["id"]
    assert draft["status"] == "draft"
    assert host.post(URL,headers=h,json=payload).json()["meeting"]["id"] == draft["id"]
    assert guest.get(URL,headers=g).json()["entries"] == []
    assert guest.get(URL,headers=g,params={"view":"mine"}).json()["entries"] == []
    assert guest.put(path,headers=g,json={**{k:v for k,v in payload.items() if k!="client_key"},"expected_version":1}).status_code in (403,404)
    assert host.post(path+"/submit",headers=h,json={"expected_version":1,"publish_consent":True,"safety_confirmed":False}).status_code == 422
    pending=host.post(path+"/submit",headers=h,json={"expected_version":1,"publish_consent":True,"safety_confirmed":True}).json()["meeting"]
    assert pending["status"] == "pending"
    assert guest.get(URL,headers=g).json()["entries"] == []
    assert admin.get(ADMIN,headers=a).json()["entries"][0]["id"] == draft["id"]
    approved=admin.patch(ADMIN+"/"+draft["id"],headers=a,json={"expected_version":pending["version"],"decision":"approve"})
    assert approved.status_code == 200, approved.text
    version=approved.json()["meeting"]["version"]
    visible=guest.get(URL,headers=g,params={"category":"walk","city":"МОСКВА","q":"ПРОГУЛКА"})
    assert visible.status_code == 200 and visible.headers["cache-control"] == "no-store"
    row=visible.json()["entries"][0]
    assert row["id"] == draft["id"] and row["places_left"] == 2 and not row["joined"]
    assert row["organizer"]["public_id"] == profile["public_id"]
    assert "organizer_id" not in row and "user_id" not in str(row) and "participants" not in row
    assert guest.get(URL,headers=g,params={"category":"books"}).json()["entries"] == []
    assert host.put(path,headers=h,json={**{k:v for k,v in payload.items() if k!="client_key"},"expected_version":version}).status_code == 409
    assert host.put(path+"/rsvp",headers=h,json={"join_consent":True,"expected_version":version}).status_code == 422
    assert guest.put(path+"/rsvp",headers=g,json={"join_consent":False,"expected_version":version}).status_code == 422
    for _ in range(2):
        joined=guest.put(path+"/rsvp",headers=g,json={"join_consent":True,"expected_version":version})
        assert joined.status_code == 200 and joined.json()["meeting"]["places_left"] == 1
    assert other.get(URL,headers=o,params={"view":"joined"}).json()["entries"] == []
    assert other.put(path+"/rsvp",headers=o,json={"join_consent":True,"expected_version":version}).status_code == 200
    assert guest.get(URL,headers=g).json()["entries"][0]["places_left"] == 0
    assert guest.get(URL,headers=g,params={"view":"joined"}).json()["entries"][0]["joined"]
    assert guest.get("/api/community/connections").json()["connections"] == []
    export=guest.get("/api/account/data-export").json()["sections"]
    assert export["my_community_meeting_rsvps"][0]["meeting_id"] == draft["id"]
    assert export["my_community_meetings"] == []
    assert len(host.get("/api/account/data-export").json()["sections"]["my_community_meetings"]) == 1
    report=guest.post(path+"/report",headers=g,json={"reason":"other","details":"Уточнить место встречи"})
    assert report.status_code == 200
    assert admin.get("/api/admin/community/reports").json()["reports"][0]["details"].startswith("Встреча "+draft["id"])
    assert guest.delete(path+"/rsvp",headers=g).status_code == 200
    assert guest.get(URL,headers=g).json()["entries"][0]["places_left"] == 1
    assert host.post(path+"/cancel",headers=h,json={"expected_version":version}).status_code == 200
    assert guest.get(URL,headers=g).json()["entries"] == []
    unavailable=other.get(URL,headers=o,params={"view":"joined"}).json()["entries"][0]
    assert unavailable == {"id":draft["id"],"unavailable":True,"joined":True,"status":"cancelled"}
    assert mutate(other,"POST","/api/account/privacy-requests",{"kind":"stop_processing"}).status_code == 201
    assert other.get(URL,headers=o).status_code == 403
    # Restriction still blocks new activity; safe withdrawal requires the actual actor.
    assert other.put(path+"/rsvp",headers=o,json={"join_consent":True,"expected_version":version}).status_code == 409
    assert other.delete(path+"/rsvp",headers=g).status_code == 409
    assert other.delete(path+"/rsvp",headers=o).status_code == 200
    assert other.delete(path+"/rsvp",headers=o).status_code == 200
    with database(app.state.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM community_meeting_rsvps").fetchone()[0] == 0
    assert visitor.get("/community/meetings").status_code == 200


def test_hidden_host_and_expired_meetings_are_not_visible(community):
    app, clients, ids = community
    host, guest, admin = clients["first"],clients["second"],clients["admin"]
    h,g,a=map(actor,(host,guest,admin))
    p=publish(clients,"first")
    publish(clients,"second")
    draft=host.post(URL,headers=h,json=content()).json()["meeting"]
    path=URL+"/"+draft["id"]
    pending=host.post(path+"/submit",headers=h,json={"expected_version":1,"publish_consent":True,"safety_confirmed":True}).json()["meeting"]
    approved=admin.patch(ADMIN+"/"+draft["id"],headers=a,json={"expected_version":pending["version"],"decision":"approve"}).json()["meeting"]
    assert guest.put(path+"/rsvp",headers=g,json={"join_consent":True,"expected_version":approved["version"]}).status_code == 200
    connection=connect(clients,p["public_id"],sender="second")
    assert mutate(guest,"POST","/api/community/connections/"+connection["id"]+"/block").status_code == 200
    assert guest.get(URL,headers=g).json()["entries"] == []
    assert guest.get(URL,headers=g,params={"view":"joined"}).json()["entries"][0]["unavailable"]
    with database(app.state.db_path) as db:
        db.execute("UPDATE community_meetings SET starts_at=? WHERE id=?", ("2000-01-01T00:00:00.000000+00:00",draft["id"]))
    outsider=clients["outsider"]
    assert outsider.get(URL,headers=actor(outsider)).json()["entries"] == []
    # Withdrawal of the organizer's own meeting is also a safe shutdown action.
    assert mutate(host,"POST","/api/account/privacy-requests",{"kind":"stop_processing"}).status_code == 201
    assert host.post(URL,headers=h,json={**content(),"client_key":"synthetic-meeting-0002"}).status_code == 409
    assert guest.post(path+"/cancel",headers=g,json={"expected_version":approved["version"]}).status_code in (403,404)
    assert host.post(path+"/cancel",headers=h,json={"expected_version":approved["version"]}).status_code == 200


@pytest.mark.parametrize("restriction", ["disabled", "stop_processing", "blocked"])
def test_retained_rsvp_reserves_capacity_until_owner_withdraws(community, restriction):
    app, clients, ids = community
    host, guest, other, admin, newcomer = (
        clients[key] for key in ("first", "second", "outsider", "admin", "visitor")
    )
    newcomer_id = register(newcomer, "capacity-newcomer@community.example.invalid")
    h, g, o, a, n = map(actor, (host, guest, other, admin, newcomer))
    profile = publish(clients, "first")
    draft = host.post(URL, headers=h, json=content()).json()["meeting"]
    path = URL + "/" + draft["id"]
    pending = host.post(path + "/submit", headers=h, json={
        "expected_version": draft["version"], "publish_consent": True, "safety_confirmed": True,
    }).json()["meeting"]
    approved = admin.patch(ADMIN + "/" + draft["id"], headers=a, json={
        "expected_version": pending["version"], "decision": "approve",
    }).json()["meeting"]
    joining = {"join_consent": True, "expected_version": approved["version"]}
    for participant, headers in ((guest, g), (other, o)):
        assert participant.put(path + "/rsvp", headers=headers, json=joining).status_code == 200

    status_path = "/api/admin/users/" + str(ids["second"]) + "/status"
    if restriction == "disabled":
        assert mutate(admin, "PATCH", status_path, {"status": "disabled"}).status_code == 200
        assert guest.get("/api/me").status_code == 401
    elif restriction == "stop_processing":
        assert mutate(guest, "POST", "/api/account/privacy-requests", {"kind": "stop_processing"}).status_code == 201
        assert guest.put(path + "/rsvp", headers=g, json=joining).status_code == 409
    else:
        publish(clients, "second")
        connection = connect(clients, profile["public_id"], sender="second")
        assert mutate(guest, "POST", "/api/community/connections/" + connection["id"] + "/block").status_code == 200
        assert guest.get(URL, headers=g).json()["entries"] == []

    # A retained reservation must not become a spare place for a third person.
    assert newcomer.get(URL, headers=n).json()["entries"][0]["places_left"] == 0
    assert newcomer.put(path + "/rsvp", headers=n, json=joining).status_code == 409
    if restriction == "disabled":
        assert mutate(admin, "PATCH", status_path, {"status": "active"}).status_code == 200
        assert mutate(guest, "POST", "/api/login", {
            "email": "second@community.example.invalid", "password": PASSWORD,
        }).status_code == 200
        restored = guest.put(path + "/rsvp", headers=g, json=joining)
        assert restored.status_code == 200 and restored.json()["meeting"]["joined"]
        assert restored.json()["meeting"]["places_left"] == 0

    # Account-bound withdrawal is the operation that actually releases the seat.
    assert guest.delete(path + "/rsvp", headers=n).status_code == 409
    assert newcomer.put(path + "/rsvp", headers=n, json=joining).status_code == 409
    assert guest.delete(path + "/rsvp", headers=g).status_code == 200
    assert newcomer.get(URL, headers=n).json()["entries"][0]["places_left"] == 1
    assert newcomer.put(path + "/rsvp", headers=n, json=joining).status_code == 200
    with database(app.state.db_path) as db:
        retained = db.execute(
            "SELECT user_id FROM community_meeting_rsvps WHERE meeting_id=?", (draft["id"],),
        ).fetchall()
        assert {row["user_id"] for row in retained} == {ids["outsider"], newcomer_id}

