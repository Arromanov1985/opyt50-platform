"""Task review, catalogue visibility and revocation; synthetic accounts only."""
from app.db import database
from test_community import community, publish, connect, mutate, register
from test_employer_tasks import payload, write, URL

CAT="/api/community/task-catalog"
QUEUE="/api/admin/community/employer-task-reviews"


def review_payload(task, version, name, consent=True):
    return {"expected_version":task["version"],"expected_review_version":version,
            "company_name":name,"publish_consent":consent}


def test_consent_review_current_revision_and_withdrawal(community):
    app, clients, ids=community
    employer, first, visitor, admin=(clients[k] for k in ("employer","first","visitor","admin"))
    owner,mod=ids["employer"],ids["admin"]
    assert visitor.get(CAT).status_code==401
    assert visitor.get(QUEUE).status_code==401
    assert first.get(CAT).status_code==403
    assert first.get(QUEUE).status_code==403
    assert employer.get(CAT).status_code==403
    profile=publish(clients,"first")
    publish(clients,"second")
    data=payload()
    task=write(employer,owner,"POST",URL,data).json()["task"]
    name=employer.get(URL).json()["company_name"]
    path=URL+"/"+task["id"]
    pub=path+"/publication"
    assert admin.get(QUEUE).json()["tasks"]==[]
    assert first.get(CAT).json()["tasks"]==[]
    assert write(employer,owner,"POST",pub,review_payload(task,0,name,False)).status_code==422
    assert write(employer,owner,"POST",pub,review_payload(task,0,"Иное имя")).status_code==409
    assert write(first,ids["first"],"POST",pub,review_payload(task,0,name)).status_code==403
    pending=write(employer,owner,"POST",pub,review_payload(task,0,name)).json()["review"]
    assert pending["status"]=="pending" and pending["task_version"]==task["version"]
    assert first.get(CAT).json()["tasks"]==[]
    cards=admin.get(QUEUE).json()["tasks"]
    assert [t["id"] for t in cards]==[task["id"]]
    decision={"expected_version":task["version"],"expected_review_version":pending["version"],"decision":"approve"}
    assert mutate(admin,"PATCH",QUEUE+"/"+task["id"],decision).status_code==409
    approved=write(admin,mod,"PATCH",QUEUE+"/"+task["id"],decision).json()["review"]
    assert approved["status"]=="approved"
    response=first.get(CAT,params={"q":"ЛОГИСТИКА","meeting_format":"online"})
    assert response.status_code==200 and "no-store" in response.headers["cache-control"]
    cards=response.json()["tasks"]
    assert len(cards)==1 and cards[0]["id"]==task["id"]
    assert set(cards[0]).isdisjoint({"employer_id","client_key","email","phone","reason"})
    assert first.get(CAT,params={"meeting_format":"offline"}).json()["tasks"]==[]
    assert task["title"] not in visitor.get("/community/task-catalog").text
    assert task["title"] not in visitor.get("/community/employer-task-reviews").text
    # Both a real edit and an archive/restore invalidate approval. An old
    # moderator tab cannot certify the new revision using an old consent.
    edit={k:v for k,v in data.items() if k!="client_key"}
    edit.update(title="Новая редакция задачи",expected_version=task["version"])
    changed=write(employer,owner,"PUT",path,edit).json()["task"]
    assert first.get(CAT).json()["tasks"]==[]
    assert admin.get(QUEUE,params={"status":"approved"}).json()["tasks"]==[]
    assert write(admin,mod,"PATCH",QUEUE+"/"+task["id"],{**decision,"decision":"hide",
                 "expected_review_version":approved["version"],"reason":"Уточнить условия"}).status_code==409
    pending2=write(employer,owner,"POST",pub,review_payload(changed,approved["version"],name)).json()["review"]
    assert pending2["version"]==approved["version"]+1
    new_decision={"expected_version":changed["version"],"expected_review_version":pending2["version"],"decision":"approve"}
    approved2=write(admin,mod,"PATCH",QUEUE+"/"+task["id"],new_decision).json()["review"]
    assert first.get(CAT).json()["tasks"][0]["title"]==changed["title"]
    # A reciprocal block excludes the approved row before pagination.
    connection=connect(clients,profile["public_id"],sender="employer")
    assert mutate(first,"POST","/api/community/connections/"+connection["id"]+"/block").status_code==200
    assert first.get(CAT).json()["tasks"]==[]
    assert clients["second"].get(CAT).json()["tasks"]
    # Company rename cannot make unreviewed attribution visible.
    with database(app.state.db_path) as db:
        db.execute("UPDATE employer_profiles SET company_name=? WHERE user_id=?",("Новое название",owner))
    assert clients["second"].get(CAT).json()["tasks"]==[]
    with database(app.state.db_path) as db:
        db.execute("UPDATE employer_profiles SET company_name=? WHERE user_id=?",(name,owner))
    assert clients["second"].get(CAT).json()["tasks"]
    request=mutate(employer,"POST","/api/account/privacy-requests",{"kind":"stop_processing"})
    assert request.status_code==201
    assert clients["second"].get(CAT).json()["tasks"]==[]
    assert admin.get(QUEUE,params={"status":"approved"}).json()["tasks"]==[]
    withdrawn=write(employer,owner,"DELETE",pub,{"expected_version":changed["version"],
                     "expected_review_version":approved2["version"]}).json()["review"]
    assert withdrawn["status"]=="withdrawn"
    exported=employer.get("/api/account/data-export").json()["sections"]["my_employer_task_reviews"]
    assert exported==[withdrawn]


def test_rejection_archive_and_stale_consent(community):
    app,clients,ids=community
    employer,admin,first=(clients[k] for k in ("employer","admin","first"))
    owner,mod=ids["employer"],ids["admin"]
    publish(clients,"first")
    task=write(employer,owner,"POST",URL,payload()).json()["task"]
    name=employer.get(URL).json()["company_name"]
    pub=URL+"/"+task["id"]+"/publication"
    pending=write(employer,owner,"POST",pub,review_payload(task,0,name)).json()["review"]
    decision={"expected_version":task["version"],"expected_review_version":pending["version"],"decision":"reject"}
    assert write(admin,mod,"PATCH",QUEUE+"/"+task["id"],decision).status_code==422
    rejected=write(admin,mod,"PATCH",QUEUE+"/"+task["id"],{**decision,"reason":"Уточните результат"}).json()["review"]
    assert rejected["status"]=="rejected" and first.get(CAT).json()["tasks"]==[]
    pending2=write(employer,owner,"POST",pub,review_payload(task,rejected["version"],name)).json()["review"]
    approved=write(admin,mod,"PATCH",QUEUE+"/"+task["id"],{**decision,"decision":"approve",
                   "expected_review_version":pending2["version"]}).json()["review"]
    archived=write(employer,owner,"PUT",URL+"/"+task["id"]+"/state",
                   {"expected_version":task["version"],"state":"archived"}).json()["task"]
    restored=write(employer,owner,"PUT",URL+"/"+task["id"]+"/state",
                   {"expected_version":archived["version"],"state":"draft"}).json()["task"]
    assert first.get(CAT).json()["tasks"]==[]
    assert write(employer,owner,"POST",pub,review_payload(task,approved["version"],name)).status_code==409
    assert write(employer,owner,"POST",pub,review_payload(restored,approved["version"],name)).json()["review"]["status"]=="pending"


def test_task_reads_reject_another_accounts_actor(community):
    _,clients,ids=community
    employer,admin,first=(clients[k] for k in ("employer","admin","first"))
    publish(clients,"first")
    task=write(employer,ids["employer"],"POST",URL,payload()).json()["task"]
    name=employer.get(URL).json()["company_name"]
    pending=write(employer,ids["employer"],"POST",URL+"/"+task["id"]+"/publication",
                  review_payload(task,0,name)).json()["review"]
    decision={"expected_version":task["version"],"expected_review_version":pending["version"],
              "decision":"approve"}
    assert write(admin,ids["admin"],"PATCH",QUEUE+"/"+task["id"],decision).status_code==200
    # Each endpoint has real data available to its current session. A request
    # from a tab still bound to another account must not return that data.
    for client,owner,path,params in (
        (employer,ids["employer"],URL,{}),
        (first,ids["first"],CAT,{}),
        (admin,ids["admin"],QUEUE,{"status":"approved"}),
    ):
        own=client.get(path,params=params,headers={"X-Community-Actor":str(owner)})
        assert own.status_code==200 and len(own.json()["tasks"])==1
        stale=client.get(path,params=params,headers={"X-Community-Actor":str(ids["second"])})
        assert stale.status_code==409
        assert "tasks" not in stale.json() and task["title"] not in stale.text
