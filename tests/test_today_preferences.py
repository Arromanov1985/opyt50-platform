"""Private, optional daily interests; no publication or behavioral tracking."""
from app.db import database
from test_community import community, HEADERS, mutate


URL = "/api/community/today/preferences"


def test_preferences_are_optional_isolated_and_versioned(community):
    app, clients, ids = community
    first, second, employer, admin, visitor = (clients[k] for k in ("first", "second", "employer", "admin", "visitor"))
    headers = {**HEADERS, "X-Community-Actor": str(ids["first"])}
    other_headers = {**HEADERS, "X-Community-Actor": str(ids["second"])}
    assert visitor.get(URL).status_code == 401
    assert employer.get(URL, headers={"X-Community-Actor": str(ids["employer"])}).status_code == 403
    assert admin.get(URL).status_code == 403
    assert first.get(URL).status_code == 409
    assert first.get(URL, headers=other_headers).status_code == 409
    empty = first.get(URL, headers=headers)
    assert empty.status_code == 200 and empty.headers["cache-control"] == "no-store"
    assert empty.json()["settings"] == {"goals": [], "revision": None, "updated_at": None}
    with database(app.state.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM community_today_preferences").fetchone()[0] == 0
    assert first.put(URL, headers=headers, json={"goals": ["other"], "expected_revision": None}).status_code == 422
    assert first.put(URL, headers=headers, json={"goals": ["work", "work"], "expected_revision": None}).status_code == 422
    assert first.put(URL, headers=headers, json={"goals": ["work"]}).status_code == 422
    assert first.put(URL, headers=other_headers, json={"goals": ["work"], "expected_revision": None}).status_code == 409
    assert first.put(URL, headers={"X-Community-Actor": str(ids["first"])},
                     json={"goals": ["work"], "expected_revision": None}).status_code == 403
    result = first.put(URL, headers=headers, json={"goals": ["interests", "learning"], "expected_revision": None})
    assert result.status_code == 200, result.text
    saved = result.json()["settings"]
    assert saved["goals"] == ["learning", "interests"] and saved["revision"]
    assert result.headers["cache-control"] == "no-store"
    assert first.get(URL, headers=headers).json()["settings"] == saved
    assert second.get(URL, headers=other_headers).json()["settings"]["goals"] == []
    assert first.put(URL, headers=headers, json={"goals": ["work"], "expected_revision": None}).status_code == 409
    assert first.get(URL, headers=headers).json()["settings"] == saved
    assert first.get("/api/account/data-export").json()["sections"]["my_today_preferences"] == [
        {"goals": saved["goals"], "updated_at": saved["updated_at"]}
    ]
    assert second.get("/api/account/data-export").json()["sections"]["my_today_preferences"] == []
    unchanged = first.put(URL, headers=headers, json={"goals": saved["goals"], "expected_revision": saved["revision"]})
    assert unchanged.json()["settings"] == saved
    reset = first.put(URL, headers=headers, json={"goals": [], "expected_revision": saved["revision"]})
    assert reset.json()["settings"]["revision"] is None
    with database(app.state.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM community_today_preferences").fetchone()[0] == 0


def test_processing_restriction_blocks_daily_preferences_but_preserves_export(community):
    _, clients, ids = community
    first = clients["first"]
    headers = {**HEADERS, "X-Community-Actor": str(ids["first"])}
    saved = first.put(URL, headers=headers, json={"goals": ["learning"], "expected_revision": None})
    assert saved.status_code == 200
    response = mutate(first, "POST", "/api/account/privacy-requests", {"kind": "stop_processing"})
    assert response.status_code == 201
    assert first.get(URL, headers=headers).status_code == 403
    assert first.put(URL, headers=headers, json={"goals": ["work"],
                     "expected_revision": saved.json()["settings"]["revision"]}).status_code == 409
    assert first.get("/api/account/data-export").json()["sections"]["my_today_preferences"][0]["goals"] == ["learning"]
