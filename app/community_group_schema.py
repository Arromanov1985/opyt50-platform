"""Expand the existing group catalogue without discarding memberships or posts.

SQLite requires a transactional table swap; PostgreSQL replaces the two CHECK
constraints in place. No user-supplied identifiers or SQL are involved.
"""
from __future__ import annotations

CLUB_SLUGS = ("travel", "garden", "culture", "cars", "digital-life", "hobbies", "active-life")

GROUP_MEMBERSHIPS_DDL = """CREATE TABLE IF NOT EXISTS community_group_memberships (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    group_slug TEXT NOT NULL CHECK(group_slug IN ('engineering','management','sales','education','finance','technology','operations','career','travel','garden','culture','cars','digital-life','hobbies','active-life')),
    created_at TEXT NOT NULL,
    PRIMARY KEY(user_id,group_slug)
)"""
GROUP_POSTS_DDL = """CREATE TABLE IF NOT EXISTS community_group_posts (
    entry_id TEXT PRIMARY KEY REFERENCES community_feed_entries(id) ON DELETE CASCADE,
    group_slug TEXT NOT NULL CHECK(group_slug IN ('engineering','management','sales','education','finance','technology','operations','career','travel','garden','culture','cars','digital-life','hobbies','active-life'))
)"""
GROUP_POSTS_INDEX_DDL = "CREATE INDEX IF NOT EXISTS idx_community_group_posts_slug ON community_group_posts(group_slug,entry_id)"


def _has_clubs(definition: str) -> bool:
    return all("'" + slug + "'" in definition for slug in CLUB_SLUGS)


def upgrade_group_catalogue(db, *, postgres: bool) -> None:
    """Run after additive startup DDL, within the existing startup transaction."""
    if postgres:
        membership = db.execute(
            """SELECT pg_get_constraintdef(oid) AS definition FROM pg_constraint
               WHERE conrelid='community_group_memberships'::regclass
               AND conname='community_group_memberships_group_slug_check' AND contype='c'"""
        ).fetchone()
        posts = db.execute(
            """SELECT pg_get_constraintdef(oid) AS definition FROM pg_constraint
               WHERE conrelid='community_group_posts'::regclass
               AND conname='community_group_posts_group_slug_check' AND contype='c'"""
        ).fetchone()
        if not membership or not _has_clubs(membership["definition"]):
            db.execute(
                """ALTER TABLE community_group_memberships
                   DROP CONSTRAINT IF EXISTS community_group_memberships_group_slug_check,
                   ADD CONSTRAINT community_group_memberships_group_slug_check
                   CHECK(group_slug IN ('engineering','management','sales','education','finance','technology','operations','career','travel','garden','culture','cars','digital-life','hobbies','active-life'))"""
            )
        if not posts or not _has_clubs(posts["definition"]):
            db.execute(
                """ALTER TABLE community_group_posts
                   DROP CONSTRAINT IF EXISTS community_group_posts_group_slug_check,
                   ADD CONSTRAINT community_group_posts_group_slug_check
                   CHECK(group_slug IN ('engineering','management','sales','education','finance','technology','operations','career','travel','garden','culture','cars','digital-life','hobbies','active-life'))"""
            )
        return

    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    membership = db.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='community_group_memberships'"
    ).fetchone()
    posts = db.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='community_group_posts'"
    ).fetchone()
    if not _has_clubs(membership["sql"]):
        db.execute(GROUP_MEMBERSHIPS_DDL.replace(
            "CREATE TABLE IF NOT EXISTS community_group_memberships",
            "CREATE TABLE community_group_memberships_upgrade", 1,
        ))
        db.execute(
            """INSERT INTO community_group_memberships_upgrade(user_id,group_slug,created_at)
               SELECT user_id,group_slug,created_at FROM community_group_memberships"""
        )
        db.execute("DROP TABLE community_group_memberships")
        db.execute("ALTER TABLE community_group_memberships_upgrade RENAME TO community_group_memberships")
    if not _has_clubs(posts["sql"]):
        db.execute(GROUP_POSTS_DDL.replace(
            "CREATE TABLE IF NOT EXISTS community_group_posts",
            "CREATE TABLE community_group_posts_upgrade", 1,
        ))
        db.execute(
            """INSERT INTO community_group_posts_upgrade(entry_id,group_slug)
               SELECT entry_id,group_slug FROM community_group_posts"""
        )
        db.execute("DROP TABLE community_group_posts")
        db.execute("ALTER TABLE community_group_posts_upgrade RENAME TO community_group_posts")
    db.execute(GROUP_POSTS_INDEX_DDL)
