"""Editorial plans never publish drafts, future dates or unavailable sources."""
from datetime import date

from fastapi.testclient import TestClient

from app.db import database
from app.main import create_app
from test_journal_cms import HEADERS, setup_admin, draft, request


ADMIN = "/api/admin/editorial-calendar"
PUBLIC = "/api/public/today/editorial"
DAY = "2026-12-04"
NEXT = "2026-12-05"


def test_calendar_visibility_revision_and_revocation(tmp_path, monkeypatch):
    from app import editorial_calendar as calendar
    monkeypatch.setattr(calendar, "today_moscow", lambda: date.fromisoformat(DAY))
    app = create_app(str(tmp_path / "calendar.db"))
    with TestClient(app) as visitor, TestClient(app) as editor:
        assert visitor.get("/admin/editorial-calendar").status_code == 401
        assert visitor.get(ADMIN).status_code == 401
        setup_admin(app, editor)
        actor = editor.get("/api/me").json()["user"]["id"]
        headers = {**HEADERS, "X-Editorial-Actor": str(actor)}
        page = editor.get("/admin/editorial-calendar")
        assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
        assert 'id="calendar-days"' in page.text
        initial = editor.get(ADMIN).json()
        assert len(initial["days"]) == 31 and initial["today"] == DAY
        assert initial["days"][0]["revision"] == 0
        assert initial["days"][-1]["day"] == "2027-01-03"
        article = initial["articles"][0]
        lesson = initial["lessons"][0]
        assert visitor.get(PUBLIC).json() == {
            "day": DAY, "timezone": "Europe/Moscow", "article": None, "topic": None,
            "lesson": None, "event": None,
        }
        assert visitor.get(PUBLIC).headers["cache-control"] == "no-store"
        event = {**draft("calendar-test-event"), "content_type":"event",
                 "source_name":"Вымышленный организатор", "event_date":NEXT, "event_format":"online"}
        assert request(editor, "POST", "/api/admin/journal", event).status_code == 201
        payload = {"expected_revision":0, "article_slug":article["slug"],
                   "topic":"Какой навык вы хотели бы освоить?", "lesson_ref":lesson["ref"],
                   "event_slug":"calendar-test-event"}
        assert request(editor,"PUT",ADMIN+"/"+DAY,payload).status_code == 409
        assert request(editor,"PUT",ADMIN+"/"+DAY,payload,headers).status_code == 422
        assert request(editor,"POST","/api/admin/journal/calendar-test-event/publish",{"version":1}).status_code == 200
        assert request(editor,"PUT",ADMIN+"/2027-01-04",payload,headers).status_code == 422
        assert request(editor,"PUT",ADMIN+"/2026-12-03",payload,headers).status_code == 422
        saved = request(editor,"PUT",ADMIN+"/"+DAY,payload,headers)
        assert saved.status_code == 200, saved.text
        assert saved.json()["day"]["state"] == "draft"
        assert visitor.get(PUBLIC).json()["topic"] is None
        assert request(editor,"PUT",ADMIN+"/"+DAY,payload,headers).status_code == 409
        approve = request(editor,"POST",ADMIN+"/"+DAY+"/approve",{"expected_revision":1},headers)
        assert approve.status_code == 200, approve.text
        result = visitor.get(PUBLIC).json()
        assert result["article"] == article and result["lesson"] == lesson
        assert result["topic"] == payload["topic"] and result["event"]["event_date"] == NEXT
        assert "revision" not in result and "state" not in result
        tomorrow = {**payload,"topic":"Завтрашняя тема"}
        assert request(editor,"PUT",ADMIN+"/"+NEXT,tomorrow,headers).status_code == 200
        assert request(editor,"POST",ADMIN+"/"+NEXT+"/approve",{"expected_revision":1},headers).status_code == 200
        assert visitor.get(PUBLIC+"?day="+NEXT).json()["topic"] == payload["topic"]
        # A draft edit of the journal is not the selected published snapshot.
        article_data = editor.get("/api/admin/journal/"+article["slug"]).json()["article"]
        edited = {**article_data,"title":"Закрытая новая редакция"}
        assert request(editor,"PUT","/api/admin/journal/"+article["slug"],edited).status_code == 200
        assert visitor.get(PUBLIC).json()["article"]["title"] == article["title"]
        assert request(editor,"POST","/api/admin/journal/"+article["slug"]+"/hide",
                       {"version":article_data["version"]+1}).status_code == 200
        assert visitor.get(PUBLIC).json()["article"] is None
        assert editor.get(ADMIN).json()["days"][0]["unavailable"]
        # Withdrawing and editing cannot accidentally re-approve a date.
        assert request(editor,"POST",ADMIN+"/"+DAY+"/withdraw",{"expected_revision":2},headers).status_code == 200
        assert visitor.get(PUBLIC).json()["topic"] is None
        replacement = {"expected_revision":3,"topic":"Новая тема"}
        assert request(editor,"PUT",ADMIN+"/"+DAY,replacement,headers).status_code == 200
        assert request(editor,"POST",ADMIN+"/"+DAY+"/approve",{"expected_revision":4},headers).status_code == 200
        assert request(editor,"PUT",ADMIN+"/"+DAY,{"expected_revision":5,"topic":"Только черновик"},headers).status_code == 200
        assert visitor.get(PUBLIC).json()["topic"] is None
        monkeypatch.setattr(calendar,"today_moscow",lambda:date.fromisoformat(NEXT))
        assert visitor.get(PUBLIC).json()["topic"] == "Завтрашняя тема"
        monkeypatch.setattr(calendar,"today_moscow",lambda:date(2026,12,6))
        assert visitor.get(PUBLIC).json()["event"] is None
        with database(app.state.db_path) as db:
            assert db.execute("SELECT COUNT(*) FROM editorial_calendar").fetchone()[0] == 2


def test_calendar_empty_approval_and_untrusted_topic(tmp_path, monkeypatch):
    from app import editorial_calendar as calendar
    monkeypatch.setattr(calendar,"today_moscow",lambda:date.fromisoformat(DAY))
    app = create_app(str(tmp_path / "calendar-empty.db"))
    with TestClient(app) as editor:
        setup_admin(app,editor)
        headers={**HEADERS,"X-Editorial-Actor":str(editor.get("/api/me").json()["user"]["id"])}
        assert request(editor,"PUT",ADMIN+"/"+DAY,{"expected_revision":0,"topic":"Пишите на x@example.invalid"},headers).status_code == 422
        assert request(editor,"PUT",ADMIN+"/"+DAY,{"expected_revision":0},headers).status_code == 200
        assert request(editor,"POST",ADMIN+"/"+DAY+"/approve",{"expected_revision":1},headers).status_code == 422
        assert request(editor,"POST",ADMIN+"/"+DAY+"/withdraw",{"expected_revision":1},headers).status_code == 409
