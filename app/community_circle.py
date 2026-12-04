"""Private circle: explicit interests, existing consensual connections and follows."""
from fastapi import Depends, HTTPException, Query, Request

from .community import PAGE_SIZE, community_activity
from .community_discovery import _recommend_people
from .community_engagement import _FOLLOWS_SQL
from .community_feed import _private
from .community_groups import GROUPS, group_info

# Only the owner's accepted connections whose counterpart currently has a
# published personal profile. The full historical connection list is separate.
_CONNECTIONS_SQL = """
WITH viewer AS (SELECT CAST(? AS INTEGER) AS owner),
peers AS (
    SELECT c.id AS connection_id,c.updated_at,
           CASE WHEN c.sender_id=v.owner THEN c.recipient_id ELSE c.sender_id END AS peer_id
    FROM community_connections c CROSS JOIN viewer v
    WHERE c.status='accepted' AND (c.sender_id=v.owner OR c.recipient_id=v.owner)
)
SELECT peers.connection_id,p.public_id,p.public_name,p.headline
FROM community_profiles p JOIN users u ON u.id=p.user_id
    LEFT JOIN account_controls ac ON ac.user_id=p.user_id
JOIN peers ON peers.peer_id=p.user_id
WHERE p.status='published' AND p.consent_at IS NOT NULL
    AND p.consent_content_version=p.content_version
    AND p.reviewed_content_version=p.content_version
    AND u.role='candidate' AND COALESCE(ac.status,'active')='active'
    AND NOT EXISTS (
        SELECT 1 FROM privacy_rights_requests pr
        WHERE pr.user_id=p.user_id
          AND pr.kind IN ('deletion','stop_processing')
          AND pr.status IN ('received','in_review','completed')
    )
ORDER BY peers.updated_at DESC,peers.connection_id LIMIT ?
"""


def install_circle_routes(app, community_user, get_connection, reader, allowed):
    @app.get("/api/community/circle")
    def circle(request: Request, q: str = Query(default="", max_length=100),
               city: str = Query(default="", max_length=80),
               people_page: int = Query(default=1, ge=1, le=10000),
               follows_page: int = Query(default=1, ge=1, le=10000),
               user: dict = Depends(community_user), db=Depends(get_connection)):
        allowed(user, "candidate")
        if request.headers.get("X-Community-Actor") != str(user["id"]):
            raise HTTPException(409, "Обновите кабинет: аккаунт не подтверждён")
        reader(user, db)
        owner = user["id"]
        # Memberships are private: use only the viewer's own membership rows.
        joined = {row["group_slug"] for row in db.execute(
            "SELECT group_slug FROM community_group_memberships WHERE user_id=?", (owner,),
        ).fetchall()}
        groups = [{"slug": slug, "name": group_info(slug)["name"],
                   "category": group_info(slug)["category"]}
                  for slug in GROUPS if slug in joined]
        connections = db.execute(_CONNECTIONS_SQL, (owner, 6)).fetchall()
        follows = db.execute(_FOLLOWS_SQL, (
            owner, PAGE_SIZE + 1, (follows_page - 1) * PAGE_SIZE,
        )).fetchall()
        q, city = q.strip(), city.strip()
        people = {"people": [], "page": people_page, "has_more": False}
        if q or city:
            # No inferred interests, age, closed resume, behavioral history,
            # private membership or messages are consulted for people search.
            people = _recommend_people(db, owner, {
                "keyword": q, "city": city, "focus": "",
            }, people_page)
        for person in people["people"]:
            person["following"] = db.execute(
                """SELECT 1 FROM community_feed_follows f
                   JOIN community_profiles p ON p.user_id=f.target_id
                   WHERE f.follower_id=? AND p.public_id=?""",
                (owner, person["public_id"]),
            ).fetchone() is not None
        activity = community_activity(db, owner)
        return _private({
            "connections": {"entries": [dict(row) for row in connections[:5]],
                            "has_more": len(connections) > 5},
            "follows": {"entries": [dict(row) for row in follows[:PAGE_SIZE]],
                        "page": follows_page, "has_more": len(follows) > PAGE_SIZE},
            "groups": groups,
            "people": people,
            "attention": {"pending_requests": activity["pending_requests"],
                          "unread_threads": activity["unread_threads"]},
        })
