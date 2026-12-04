"""Private gratitude for a visible answer to one's own moderated question."""
from __future__ import annotations

from fastapi import Depends, HTTPException, Query, Request

from .community import _committed, _lock_actors, _now
from .community_feed import _entry, _private, _visible


def _pair(db, owner, answer_id):
    answer = _entry(db, answer_id)
    if answer["kind"] != "comment" or not answer["parent_id"]:
        raise HTTPException(404, "Ответ недоступен")
    root = _entry(db, answer["parent_id"])
    if (root["kind"] != "question" or root["parent_id"] is not None
            or int(root["author_id"]) != owner or int(answer["author_id"]) == owner):
        raise HTTPException(404, "Ответ недоступен")
    return answer, root


def install_question_routes(app, community_user, throttle, get_connection, reader, allowed):
    def actor(request, user, db):
        allowed(user, "candidate")
        reader(user, db)
        if request.headers.get("X-Community-Actor") != str(user["id"]):
            raise HTTPException(409, "Обновите кабинет: аккаунт не подтверждён")
        return int(user["id"])

    @app.get("/api/community/questions/thanks")
    def received_thanks(request: Request, page: int = Query(default=1, ge=1, le=10000),
                        user: dict = Depends(community_user), db=Depends(get_connection)):
        owner = actor(request, user, db)
        result = _visible(db, owner, page=page, thanks_received=True)
        # The giver's identity, answer text and public popularity metrics are
        # unnecessary in this private list. Reuse the feed's visibility before pagination.
        entries = [
            {"answer_id": row["id"], "question_id": row["parent_id"],
             "question_title": row["root_title"], "received_at": row["private_thanks_at"]}
            for row in result["entries"]
        ]
        return _private({"entries": entries, "page": page, "has_more": result["has_more"]})

    def change(request, user, db, answer_id, send):
        owner = actor(request, user, db)
        answer, _ = _pair(db, owner, answer_id)
        _lock_actors(db, owner, int(answer["author_id"]))
        actor(request, user, db)
        answer, root = _pair(db, owner, answer_id)
        if send:
            visible = _visible(db, owner, parent=root["id"], entry_id=answer_id)["entries"]
            if not visible or not visible[0].get("can_thank"):
                raise HTTPException(404, "Ответ недоступен")
            previous = db.execute(
                "SELECT created_at FROM community_question_thanks WHERE answer_id=?",
                (answer_id,),
            ).fetchone()
            if previous is None:
                throttle(db, owner, "community-question-thanks", 60, 3600)
                db.execute(
                    """INSERT INTO community_question_thanks(answer_id,created_at)
                       VALUES(?,?) ON CONFLICT(answer_id) DO NOTHING""",
                    (answer_id, _now()),
                )
        else:
            # The question owner can withdraw their signal even if the answer
            # has since been hidden. No third-party data is returned.
            db.execute("DELETE FROM community_question_thanks WHERE answer_id=?", (answer_id,))
        return _private(_committed(db, {"answer_id": answer_id, "thanked": send}))

    @app.put("/api/community/questions/answers/{answer_id}/thanks")
    def thank(answer_id: str, request: Request,
              user: dict = Depends(community_user), db=Depends(get_connection)):
        return change(request, user, db, answer_id, True)

    @app.delete("/api/community/questions/answers/{answer_id}/thanks")
    def unthank(answer_id: str, request: Request,
                user: dict = Depends(community_user), db=Depends(get_connection)):
        return change(request, user, db, answer_id, False)
