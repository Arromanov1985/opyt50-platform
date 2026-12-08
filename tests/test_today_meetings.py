"""Today selects the owner's nearest existing RSVPs without exposing hidden content."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from app.community import PAGE_SIZE
from app.db import database
from test_community import community, publish, mutate
from test_community_meetings import actor, content


TODAY = "/api/community/today/activity"
MEETINGS = "/api/community/meetings"
EMPTY = {"entries": [], "has_more": False, "has_unavailable": False}


def _stamp(value):
    return value.isoformat(timespec="microseconds")


def _seed_meeting(db, owner, start, *, member=None, created=None, status="published"):
    """Synthetic bulk fixture, so pagination is tested without rate-limit bypasses."""
    meeting_id = uuid4().hex
    now = _stamp(datetime.now(timezone.utc))
    db.execute(
        """INSERT INTO community_meetings(
           id,organizer_id,client_key,title,description,category,format,city,venue,
           starts_at,capacity,status,consent_at,created_at,updated_at)
           VALUES(?,?,?,?,'Описание, которое не входит в сводку','walk','offline',
                  'Москва','Место, которое не входит в сводку',?,10,?,?,?,?)""",
        (meeting_id, owner, meeting_id, "Встреча " + meeting_id, _stamp(start),
         status, now, now, now),
    )
    if member is not None:
        db.execute(
            "INSERT INTO community_meeting_rsvps(meeting_id,user_id,created_at) VALUES(?,?,?)",
            (meeting_id, member, _stamp(created) if created else now),
        )
    return meeting_id


def _summary(client, headers=None):
    response = client.get(TODAY, headers=headers or actor(client))
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()["meetings"]


def test_nearest_owned_visible_meetings_are_filtered_before_limit_and_read_only(community):
    app, clients, ids = community
    publish(clients, "first")
    guest = clients["second"]
    now = datetime.now(timezone.utc)
    assert _summary(guest) == EMPTY
    with database(app.state.db_path) as db:
        # A catalogue page of earlier unjoined meetings must not hide our RSVP.
        for i in range(PAGE_SIZE + 1):
            _seed_meeting(db, ids["first"], now + timedelta(hours=i + 1))
        # Several earlier hidden RSVP rows must not consume the visible limit.
        for i in range(5):
            _seed_meeting(db, ids["first"], now + timedelta(days=2, minutes=i),
                          member=ids["second"], status="hidden")
        expected = []
        for i in range(PAGE_SIZE + 2):
            expected.append(_seed_meeting(
                db, ids["first"], now + timedelta(days=3 + i),
                member=ids["second"], created=now + timedelta(seconds=i),
            ))
        # The nearest meeting is deliberately older than a full page of RSVPs.
        before = [tuple(row) for row in db.execute(
            "SELECT * FROM community_meeting_rsvps ORDER BY meeting_id,user_id"
        ).fetchall()]
    headers = actor(guest)
    joined_page = guest.get(MEETINGS, headers=headers, params={"view": "joined"}).json()
    assert expected[0] not in {row["id"] for row in joined_page["entries"]}
    catalogue = guest.get(MEETINGS, headers=headers).json()
    assert expected[0] not in {row["id"] for row in catalogue["entries"]}
    for _ in range(2):
        result = _summary(guest, headers)
        assert [row["id"] for row in result["entries"]] == expected[:3]
        assert result["has_more"] is True and result["has_unavailable"] is True
        assert all(set(row) == {"id", "title", "starts_at", "format", "city"}
                   for row in result["entries"])
    assert _summary(clients["first"]) == EMPTY  # Organizing is not an RSVP.
    assert _summary(clients["outsider"]) == EMPTY
    assert guest.get(TODAY, headers=actor(clients["outsider"])).status_code == 409
    with database(app.state.db_path) as db:
        assert [tuple(row) for row in db.execute(
            "SELECT * FROM community_meeting_rsvps ORDER BY meeting_id,user_id"
        ).fetchall()] == before


@pytest.mark.parametrize("restriction", [
    "hidden", "cancelled", "meeting_consent", "profile_hidden", "profile_missing",
    "profile_consent", "profile_review", "disabled", "stop_processing",
    "deletion", "viewer_blocks", "host_blocks",
])
def test_unavailable_future_rsvp_has_only_a_neutral_flag(community, restriction):
    app, clients, ids = community
    publish(clients, "first")
    now = datetime.now(timezone.utc)
    with database(app.state.db_path) as db:
        meeting_id = _seed_meeting(db, ids["first"], now + timedelta(days=4),
                                   member=ids["second"])
    assert _summary(clients["second"])["entries"][0]["id"] == meeting_id
    with database(app.state.db_path) as db:
        if restriction in {"hidden", "cancelled"}:
            db.execute("UPDATE community_meetings SET status=? WHERE id=?", (restriction, meeting_id))
        elif restriction == "meeting_consent":
            db.execute("UPDATE community_meetings SET consent_at=NULL WHERE id=?", (meeting_id,))
        elif restriction == "profile_hidden":
            db.execute("UPDATE community_profiles SET status='hidden' WHERE user_id=?", (ids["first"],))
        elif restriction == "profile_missing":
            db.execute("DELETE FROM community_profiles WHERE user_id=?", (ids["first"],))
        elif restriction == "profile_consent":
            db.execute("UPDATE community_profiles SET consent_content_version=0 WHERE user_id=?", (ids["first"],))
        elif restriction == "profile_review":
            db.execute("UPDATE community_profiles SET reviewed_content_version=0 WHERE user_id=?", (ids["first"],))
        elif restriction == "disabled":
            db.execute("INSERT INTO account_controls(user_id,status) VALUES(?,'disabled') "
                       "ON CONFLICT(user_id) DO UPDATE SET status='disabled'", (ids["first"],))
        elif restriction in {"stop_processing", "deletion"}:
            db.execute(
                """INSERT INTO privacy_rights_requests(request_key,user_id,kind,submitted_at,updated_at)
                   VALUES(?,?,?,?,?)""",
                (uuid4().hex, ids["first"], restriction, _stamp(now), _stamp(now)),
            )
        else:
            sender, recipient = (ids["second"], ids["first"]) if restriction == "viewer_blocks" else (
                ids["first"], ids["second"])
            db.execute(
                """INSERT INTO community_connections(id,sender_id,recipient_id,pair_low,pair_high,
                   purpose,status,blocked_by,created_at,updated_at)
                   VALUES(?,?,?,?,?,'exchange','blocked',?,?,?)""",
                (uuid4().hex, sender, recipient, min(sender, recipient), max(sender, recipient),
                 sender, _stamp(now), _stamp(now)),
            )
    headers = actor(clients["second"])
    assert _summary(clients["second"], headers) == {**EMPTY, "has_unavailable": True}
    assert clients["second"].get(MEETINGS, headers=headers).json()["entries"] == []
    # No hidden ID/title/time/place, and unrelated accounts see no warning.
    assert meeting_id not in str(_summary(clients["second"], headers))
    assert _summary(clients["outsider"]) == EMPTY
    assert clients["second"].delete(MEETINGS + "/" + meeting_id + "/rsvp", headers=headers).status_code == 200
    assert _summary(clients["second"], headers) == EMPTY


def test_past_and_starting_now_meetings_never_create_current_warnings(community, monkeypatch):
    app, clients, ids = community
    publish(clients, "first")
    now = datetime.now(timezone.utc)
    monkeypatch.setattr("app.community_meetings._now", lambda: _stamp(now))
    with database(app.state.db_path) as db:
        for status in ("published", "cancelled", "hidden"):
            _seed_meeting(db, ids["first"], now - timedelta(days=1), member=ids["second"], status=status)
            _seed_meeting(db, ids["first"], now, member=ids["second"], status=status)
    assert _summary(clients["second"]) == EMPTY


def test_real_join_cancel_and_withdrawal_update_today_without_new_notifications(community):
    app, clients, _ = community
    host, guest, admin = (clients[key] for key in ("first", "second", "admin"))
    publish(clients, "first")
    h, g, a = map(actor, (host, guest, admin))
    meeting = host.post(MEETINGS, headers=h, json=content()).json()["meeting"]
    path = MEETINGS + "/" + meeting["id"]
    pending = host.post(path + "/submit", headers=h, json={
        "expected_version": meeting["version"], "publish_consent": True, "safety_confirmed": True,
    }).json()["meeting"]
    approved = admin.patch("/api/admin/community/meetings/" + meeting["id"], headers=a, json={
        "expected_version": pending["version"], "decision": "approve",
    }).json()["meeting"]
    assert guest.put(path + "/rsvp", headers=g, json={
        "expected_version": approved["version"], "join_consent": True,
    }).status_code == 200
    with database(app.state.db_path) as db:
        outbox = db.execute("SELECT COUNT(*) FROM email_outbox").fetchone()[0]
    summary = _summary(guest, g)
    assert len(summary["entries"]) == 1 and summary["entries"][0]["id"] == meeting["id"]
    assert summary["has_more"] is False and summary["has_unavailable"] is False
    assert host.post(path + "/cancel", headers=h, json={"expected_version": approved["version"]}).status_code == 200
    assert _summary(guest, g) == {**EMPTY, "has_unavailable": True}
    # Existing access controls still apply to all of the private Today response.
    assert clients["visitor"].get(TODAY).status_code == 401
    assert guest.get(TODAY).status_code == 409
    assert clients["employer"].get(TODAY, headers=actor(clients["employer"])).status_code == 403
    assert mutate(guest, "POST", "/api/account/privacy-requests", {"kind": "stop_processing"}).status_code == 201
    assert guest.get(TODAY, headers=g).status_code == 403
    assert guest.delete(path + "/rsvp", headers=g).status_code == 200
    with database(app.state.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM email_outbox").fetchone()[0] == outbox
        assert db.execute("SELECT COUNT(*) FROM community_meeting_rsvps").fetchone()[0] == 0
