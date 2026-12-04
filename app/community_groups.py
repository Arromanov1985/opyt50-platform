"""Curated, open professional groups and interest clubs; membership is private.

Groups are not private chat rooms. Every authenticated active reader can read
moderated discussions, while only joined, published candidates can contribute.
"""
from fastapi import Depends, HTTPException

from .community import _active_account, _committed, _lock_actors, _now
from .community_group_schema import CLUB_SLUGS

GROUPS = {
    "engineering": ("Инженерия и производство", "Технические задачи, качество, эксплуатация и производственный опыт"),
    "management": ("Управление и предпринимательство", "Руководство командами, бизнес-процессы и развитие бизнеса"),
    "sales": ("Продажи и работа с клиентами", "Переговоры, B2B, сервис и развитие клиентских отношений"),
    "education": ("Образование и наставничество", "Обучение сотрудников, передача знаний и методики"),
    "finance": ("Финансы и бухгалтерия", "Учёт, финансовые процессы и практические вопросы"),
    "technology": ("ИТ и цифровые технологии", "Автоматизация, цифровые инструменты и освоение технологий"),
    "operations": ("Логистика и операционная работа", "Снабжение, склады, транспорт и организация процессов"),
    "career": ("Карьера и новый профессиональный этап", "Смена направления, развитие навыков и профессиональный обмен"),
    "travel": ("Путешествия и прогулки", "Маршруты, впечатления, интересные места и подготовка к поездкам."),
    "garden": ("Сад и дача", "Садоводство, растения, дачные находки и полезный бытовой опыт."),
    "culture": ("Культура, книги и кино", "Книги, спектакли, выставки, кино и обмен впечатлениями."),
    "cars": ("Автомобили и дороги", "Автомобильный опыт, уход за машиной, маршруты и культура вождения."),
    "digital-life": ("Технологии в повседневной жизни", "Смартфоны, полезные приложения, цифровые навыки и безопасность."),
    "hobbies": ("Творчество и увлечения", "Рукоделие, музыка, фотография, коллекции и новые занятия."),
    "active-life": ("Активный образ жизни", "Прогулки, досуг, доступные активности и поддержка полезных привычек."),
}

# Editorial suggestions are not posts, events, or actual participant activity.
CLUB_TOPICS = {
    "travel": (
        "Какое место в России вас приятно удивило?",
        "Как вы планируете путешествие без лишней спешки?",
        "Какая прогулка или поездка запомнилась вам надолго?",
    ),
    "garden": (
        "Какое растение вам особенно нравится выращивать?",
        "Как вы упрощаете работу в саду?",
        "Какая дачная находка оказалась самой полезной?",
    ),
    "culture": (
        "Какую книгу вы хотели бы обсудить с другими?",
        "Какой фильм оставил у вас сильное впечатление?",
        "Какое культурное событие вы посоветовали бы посетить?",
    ),
    "cars": (
        "Что помогает вам подготовиться к дальней поездке?",
        "Какой автомобильный опыт вы передали бы новичку?",
        "Какие привычки помогают спокойно вести себя за рулём?",
    ),
    "digital-life": (
        "Какое приложение стало для вас по-настоящему полезным?",
        "Какой цифровой навык вы хотели бы освоить?",
        "Что помогает вам распознавать подозрительные сообщения?",
    ),
    "hobbies": (
        "Какое увлечение приносит вам особую радость?",
        "Какое творческое занятие вы посоветовали бы попробовать?",
        "Что вам нравится создавать своими руками?",
    ),
    "active-life": (
        "Как вы находите время для любимой активности?",
        "Какая прогулка помогает вам сменить обстановку?",
        "Какое новое занятие вы хотели бы попробовать?",
    ),
}


def group_info(slug):
    if slug not in GROUPS:
        raise HTTPException(404, "Тематическая группа не найдена")
    name, description = GROUPS[slug]
    return {"slug": slug, "name": name, "description": description,
            "category": "club" if slug in CLUB_SLUGS else "professional",
            "conversation_starters": list(CLUB_TOPICS.get(slug, ()))}


def group_member(db, owner, slug):
    return db.execute(
        "SELECT 1 FROM community_group_memberships WHERE user_id=? AND group_slug=?",
        (owner, slug),
    ).fetchone() is not None


def install_group_routes(app, community_user, throttle, get_connection, reader, allowed):
    # Deferred import avoids a circular module import.
    from .community_feed import _private

    @app.get("/api/community/groups")
    def list_groups(user: dict = Depends(community_user), db=Depends(get_connection)):
        active = _active_account(db, user["id"])
        if active or user["role"] != "candidate":
            reader(user, db)
        memberships = db.execute(
            "SELECT group_slug FROM community_group_memberships WHERE user_id=?", (user["id"],),
        ).fetchall()
        joined = {row["group_slug"] for row in memberships}
        return _private({"groups": [{**group_info(slug), "joined": slug in joined}
                                    for slug in GROUPS if active or slug in joined],
                         "can_join": active and user["role"] == "candidate",
                         "can_read": active})

    @app.put("/api/community/groups/{slug}/membership")
    def join(slug: str, user: dict = Depends(community_user), db=Depends(get_connection)):
        allowed(user, "candidate")
        group_info(slug)
        owner = user["id"]
        _lock_actors(db, owner)
        if not _active_account(db, owner):
            raise HTTPException(403, "Участие недоступно при ограничении обработки данных")
        if not group_member(db, owner, slug):
            throttle(db, owner, "community-group-join", 30, 3600)
            db.execute(
                """INSERT INTO community_group_memberships(user_id,group_slug,created_at)
                   VALUES(?,?,?) ON CONFLICT(user_id,group_slug) DO NOTHING""", (owner, slug, _now()),
            )
        return _committed(db, {"group": {**group_info(slug), "joined": True}})

    @app.delete("/api/community/groups/{slug}/membership")
    def leave(slug: str, user: dict = Depends(community_user), db=Depends(get_connection)):
        allowed(user, "candidate")
        group_info(slug)
        owner = user["id"]
        _lock_actors(db, owner)
        db.execute("DELETE FROM community_group_memberships WHERE user_id=? AND group_slug=?",
                   (owner, slug))
        return _committed(db, {"group": {**group_info(slug), "joined": False}})
