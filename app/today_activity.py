"""Read-only, account-scoped activity for Today; no new tracking or data tables."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, Request

from .community_feed import _private, _visible
from .community_meetings import today_meetings

RECENT_DAYS = 7
MAX_REPLIES = 2
MAX_THANKS = 2
MAX_GROUP_POSTS = 3


def _recent_since():
    return (datetime.now(timezone.utc) - timedelta(days=RECENT_DAYS)).isoformat(
        timespec="microseconds"
    )


def _section(result, limit, project):
    return {"entries": [project(item) for item in result["entries"][:limit]],
            "has_more": bool(result["has_more"] or len(result["entries"]) > limit)}


def install_today_activity(app, community_user, get_connection, reader, allowed):
    @app.get("/api/community/today/activity")
    def activity(request: Request, user: dict = Depends(community_user),
                 db=Depends(get_connection)):
        allowed(user, "candidate")
        if request.headers.get("X-Community-Actor") != str(user["id"]):
            raise HTTPException(409, "Обновите кабинет: аккаунт не подтверждён")
        reader(user, db)
        owner = user["id"]
        since = _recent_since()
        # Filter blocks, privacy restrictions, hidden roots, moderation and
        # memberships before pagination, using exactly the existing feed query.
        replies = _visible(db, owner, alerts=1)
        thanks = _visible(db, owner, thanks_received=True, recent_since=since)
        groups = _visible(db, owner, joined_groups=True, exclude_self=True,
                          recent_since=since)
        return _private({
            "recent_days": RECENT_DAYS,
            "replies": _section(replies, MAX_REPLIES, lambda item: {
                "reply_id": item["id"], "post_id": item["parent_id"],
                "title": item["root_title"], "published_at": item["published_at"],
            }),
            "thanks": _section(thanks, MAX_THANKS, lambda item: {
                "answer_id": item["id"], "post_id": item["parent_id"],
                "title": item["root_title"], "received_at": item["private_thanks_at"],
            }),
            "groups": _section(groups, MAX_GROUP_POSTS, lambda item: {
                "post_id": item["id"], "title": item["title"],
                "group_slug": item["group_slug"], "group_name": item["group_name"],
                "published_at": item["published_at"],
            }),
            "meetings": today_meetings(db, owner),
        })
