"""Private employer task drafts, using synthetic accounts only."""
from uuid import uuid4

from app.db import database
from app.privacy_disposal import impact_preview
from test_community import community, register, mutate  # shared isolated fixture

URL = "/api/community/employer-tasks"
XHR = {"X-Requested-With":"OPYT50"}


def payload(**changes):
    return {"client_key":str(uuid4()), "title":"Аудит процессов склада", "skills":"Логистика и учёт",
            "problem":"Нужно описать действующие процессы работы склада.",
            "expected_result":"Подготовить план улучшения учёта.",
            "meeting_format":"online","commitment":"one_off","city":"","terms":"По договорённости",**changes}


def write(client, owner, method, path, body):
    return client.request(method,path,headers={**XHR,"X-Community-Actor":str(owner)},json=body)


def test_private_drafts_and_owner_isolation(community):
    app, clients, ids = community
    employer, candidate, visitor, admin = (clients[k] for k in ("employer","first","visitor","admin"))
    owner = ids["employer"]
    shell = visitor.get("/community/employer-tasks")
    assert shell.status_code == 200 and "no-store" in shell.headers["cache-control"]
    assert "Аудит процессов склада" not in shell.text
    assert visitor.get(URL).status_code == 401
    assert candidate.get(URL).status_code == 403
    assert admin.get(URL).status_code == 403
    assert employer.get(URL).json()["tasks"] == []
    with database(app.state.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM community_employer_tasks").fetchone()[0] == 0
    data = payload()
    assert mutate(employer,"POST",URL,data).status_code == 409
    assert write(employer,ids["first"],"POST",URL,data).status_code == 409
    response = write(employer,owner,"POST",URL,data)
    assert response.status_code == 200, response.text
    assert "no-store" in response.headers["cache-control"]
    task = response.json()["task"]
    assert task["state"] == "draft" and task["version"] == 1
    assert "employer_id" not in task and "client_key" not in task
    assert write(employer,owner,"POST",URL,data).json()["task"] == task
    assert write(employer,owner,"POST",URL,{**data,"title":"Другая задача"}).status_code == 409
    second_owner = register(visitor,"second-employer@community.example.invalid","employer")
    assert visitor.get(URL).json()["tasks"] == []
    fields = {k:v for k,v in data.items() if k!="client_key"}
    edit = {**fields,"title":"Новый заголовок","expected_version":1}
    path = URL+"/"+task["id"]
    assert write(visitor,second_owner,"PUT",path,edit).status_code == 404
    assert write(visitor,second_owner,"PUT",path+"/state",{"expected_version":1,"state":"archived"}).status_code == 404
    assert write(candidate,ids["first"],"PUT",path,edit).status_code == 403
    changed = write(employer,owner,"PUT",path,edit).json()["task"]
    assert changed["version"] == 2 and changed["title"] == "Новый заголовок"
    assert write(employer,owner,"PUT",path,edit).json()["task"] == changed
    assert write(employer,owner,"PUT",path,{**edit,"title":"Устаревшее изменение"}).status_code == 409
    archived = write(employer,owner,"PUT",path+"/state",{"expected_version":2,"state":"archived"}).json()["task"]
    assert archived["state"] == "archived" and archived["version"] == 3
    assert write(employer,owner,"POST",URL,data).status_code == 409
    assert write(employer,owner,"PUT",path,{**edit,"expected_version":3}).status_code == 409
    restored = write(employer,owner,"PUT",path+"/state",{"expected_version":3,"state":"draft"}).json()["task"]
    assert restored["state"] == "draft" and restored["version"] == 4
    assert employer.get(URL).json()["tasks"] == [restored]
    assert employer.get("/api/account/data-export").json()["sections"]["my_employer_tasks"] == [restored]
    assert visitor.get("/api/account/data-export").json()["sections"]["my_employer_tasks"] == []
    assert "Новый заголовок" not in visitor.get("/community/employer-tasks").text
    with database(app.state.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM community_employer_tasks").fetchone()[0] == 1


def test_validation_and_privacy_restriction(community):
    app, clients, ids = community
    employer, admin = clients["employer"], clients["admin"]
    owner = ids["employer"]
    for changes in ({"meeting_format":"offline"},{"title":"x"},{"skills":"me@example.invalid"},
                    {"unexpected":"value"},{"state":"published"},{"terms":"https://example.invalid"},
                    {"problem":"x"*2001}):
        assert write(employer,owner,"POST",URL,payload(**changes)).status_code == 422
    data = payload(meeting_format="hybrid",city="Москва")
    task = write(employer,owner,"POST",URL,data).json()["task"]
    request = mutate(employer,"POST","/api/account/privacy-requests",{"kind":"stop_processing"})
    assert request.status_code == 201, request.text
    assert employer.get(URL).json()["can_edit"] is False
    assert employer.get(URL).json()["tasks"] == [task]
    assert write(employer,owner,"POST",URL,payload()).status_code == 409
    assert write(employer,owner,"PUT",URL+"/"+task["id"]+"/state",{"expected_version":1,"state":"archived"}).status_code == 409
    assert employer.get("/api/account/data-export").json()["sections"]["my_employer_tasks"] == [task]
    with database(app.state.db_path) as db:
        impact = impact_preview(db,request.json()["request"]["request_key"])
        assert impact["counts"]["employer_task_drafts"] == 1
        assert impact["automatic_deletion"] is False
