"""Interest clubs reuse moderated groups and preserve pre-existing data."""
from app.community_group_schema import CLUB_SLUGS
from app.community_groups import GROUPS, CLUB_TOPICS
from app.db import database
from app.release02 import init_release02
from test_community import community, publish, submit_feed, moderate_feed, mutate


GROUP_URL = "/api/community/groups"
FEED_URL = "/api/community/feed"


def test_clubs_catalogue_and_moderated_membership(community):
    _, clients, ids = community
    first, second, admin, employer = (clients[key] for key in ("first", "second", "admin", "employer"))
    assert set(CLUB_SLUGS) == set(CLUB_TOPICS) and len(GROUPS) == 15
    result = first.get(GROUP_URL).json()
    clubs = [item for item in result["groups"] if item["category"] == "club"]
    assert len(clubs) == 7
    assert all(len(item["conversation_starters"]) == 3 and not item["joined"] for item in clubs)
    assert clients["visitor"].get(GROUP_URL).status_code == 401
    publish(clients, "first")
    publish(clients, "second")
    for slug in CLUB_SLUGS:
        path = GROUP_URL + "/" + slug + "/membership"
        assert mutate(employer, "PUT", path).status_code == 403
        assert mutate(first, "PUT", path).json()["group"]["joined"]
        entry = submit_feed(first, kind="question", group_slug=slug, title="Обмен опытом")
        assert second.get(FEED_URL+"?group_slug="+slug).json()["entries"] == []
        entry = moderate_feed(admin, entry)
        scoped = second.get(FEED_URL+"?group_slug="+slug).json()["entries"]
        assert [row["id"] for row in scoped] == [entry["id"]]
        assert scoped[0]["group_name"] == GROUPS[slug][0]
        assert second.get(FEED_URL+"/"+entry["id"]+"/comments").json()["can_comment"] is False
    assert not any(item["joined"] for item in second.get(GROUP_URL).json()["groups"])
    assert set(item["group_slug"] for item in first.get("/api/account/data-export").json()["sections"]["my_community_groups"]) == set(CLUB_SLUGS)
    assert mutate(first, "POST", "/api/account/privacy-requests", {"kind":"stop_processing"}).status_code == 201
    restricted = first.get(GROUP_URL).json()
    assert not restricted["can_join"] and not restricted["can_read"]
    assert len(restricted["groups"]) == 7
    assert mutate(first, "DELETE", GROUP_URL+"/travel/membership").status_code == 200
    assert len(first.get(GROUP_URL).json()["groups"]) == 6
    assert second.get(FEED_URL+"?group_slug=travel").json()["entries"] == []


def test_legacy_sqlite_group_constraints_upgrade_without_data_loss(community):
    app, clients, ids = community
    first, second, admin = clients["first"], clients["second"], clients["admin"]
    publish(clients, "first")
    assert mutate(first, "PUT", GROUP_URL+"/engineering/membership").status_code == 200
    entry = moderate_feed(admin, submit_feed(first, group_slug="engineering"))
    with database(app.state.db_path) as db:
        original_membership = dict(db.execute(
            "SELECT * FROM community_group_memberships WHERE user_id=?", (ids["first"],)
        ).fetchone())
        db.execute("ALTER TABLE community_group_memberships RENAME TO memberships_new_schema")
        db.execute("""CREATE TABLE community_group_memberships (
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            group_slug TEXT NOT NULL CHECK(group_slug IN ('engineering','management','sales','education','finance','technology','operations','career')),
            created_at TEXT NOT NULL, PRIMARY KEY(user_id,group_slug)
        )""")
        db.execute("INSERT INTO community_group_memberships SELECT * FROM memberships_new_schema")
        db.execute("DROP TABLE memberships_new_schema")
        db.execute("ALTER TABLE community_group_posts RENAME TO posts_new_schema")
        db.execute("""CREATE TABLE community_group_posts (
            entry_id TEXT PRIMARY KEY REFERENCES community_feed_entries(id) ON DELETE CASCADE,
            group_slug TEXT NOT NULL CHECK(group_slug IN ('engineering','management','sales','education','finance','technology','operations','career'))
        )""")
        db.execute("INSERT INTO community_group_posts SELECT * FROM posts_new_schema")
        db.execute("DROP TABLE posts_new_schema")
        db.execute("CREATE INDEX idx_community_group_posts_slug ON community_group_posts(group_slug,entry_id)")
    init_release02(app.state.db_path)
    init_release02(app.state.db_path)
    assert mutate(first, "PUT", GROUP_URL+"/garden/membership").status_code == 200
    new_entry = submit_feed(first, group_slug="garden")
    assert new_entry["group_slug"] == "garden"
    assert second.get(FEED_URL+"?group_slug=engineering").json()["entries"][0]["id"] == entry["id"]
    with database(app.state.db_path) as db:
        assert dict(db.execute("SELECT * FROM community_group_memberships WHERE user_id=? AND group_slug='engineering'",
                               (ids["first"],)).fetchone()) == original_membership
        assert db.execute("SELECT COUNT(*) FROM community_group_posts").fetchone()[0] == 2
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_community_group_posts_slug'").fetchone()
