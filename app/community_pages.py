"""Public professional presence and private community workspace shells.

Public profiles use the same allowlisted service as the API. Account names,
resumes and contact fields are never used by this renderer.
"""
from __future__ import annotations

import hashlib
from html import escape
from pathlib import Path

from fastapi import Depends
from fastapi.responses import HTMLResponse

STATIC = Path(__file__).resolve().parent / "static"
GOALS = {
    "work": "Работа и подработка",
    "projects": "Совместные проекты",
    "mentoring": "Наставничество",
    "exchange": "Обмен опытом",
}


def _e(value) -> str:
    return escape(str(value or ""), quote=True)


def _asset(name: str) -> str:
    revision = hashlib.sha256((STATIC / name).read_bytes()).hexdigest()[:12]
    return f"/static/{name}?v={revision}"


PORTFOLIO_LABELS = {"project": "Реализованный проект", "achievement": "Достижение", "experience": "Практический опыт"}


def _portfolio_content(items: list[dict]) -> str:
    if not items:
        return ""
    cards = []
    for item in items:
        cards.append(f"""<article class="portfolio-public-card" data-portfolio-id="{_e(item['id'])}">
<span class="tag">{_e(PORTFOLIO_LABELS[item['kind']])}</span>
<h3>{_e(item['title'])}</h3>
<p class="help">{_e(item['period'])}</p>
<h4>Мой вклад</h4><p class="multiline">{_e(item['contribution'])}</p>
<h4>Результат</h4><p class="multiline">{_e(item['result'])}</p></article>""")
    return '<section class="panel person-portfolio" aria-labelledby="person-portfolio-title"><h2 id="person-portfolio-title">Портфолио и достижения</h2><p class="help">Опыт и результаты описаны самим участником, не подтверждены СТАЖНО.</p><div class="portfolio-public-grid">' + "".join(cards) + "</div></section>"


def _reputation_content(items: list[dict]) -> str:
    if not items:
        return ""
    cards = []
    for item in items:
        cards.append(f"""<article class="portfolio-public-card" data-recommendation-id="{_e(item['id'])}">
<span class="tag">Рекомендация коллеги</span><h3>{_e(item['skill'])}</h3>
<p class="help">Контекст: {_e(item['context'])}</p>
<p class="multiline">{_e(item['body'])}</p>
<p class="help">Автор: <a href="/people/{_e(item['author_public_id'])}">{_e(item['author_public_name'])}</a></p></article>""")
    return '<section class="panel person-portfolio" aria-labelledby="person-reputation-title"><h2 id="person-reputation-title">Рекомендации коллег</h2><p class="help">Личный профессиональный опыт общения, опубликованный по согласию обеих сторон. СТАЖНО не удостоверяет квалификацию.</p><div class="portfolio-public-grid">' + "".join(cards) + "</div></section>"


def _public_content(person: dict, portfolio: list[dict] | None = None,
                    reputation: list[dict] | None = None) -> str:
    return f"""<nav class="breadcrumbs" aria-label="Путь к странице"><a href="/community">Профессиональное сообщество</a><span aria-hidden="true">/</span><span>Профиль</span></nav>
<section class="person-layout">
  <article class="panel public-person" data-person-id="{_e(person['public_id'])}">
    <span class="eyebrow">ПРОФЕССИОНАЛЬНЫЙ ПАСПОРТ</span>
    <div class="person-identity"><div class="person-avatar" aria-hidden="true">{_e(person['public_name'][:1])}</div><div><h1>{_e(person['public_name'])}</h1><p class="person-role-label">Профессиональное направление</p><p class="person-headline">{_e(person['headline'])}</p></div></div>
    <dl class="person-facts"><div><dt>Город</dt><dd>{_e(person.get('city') or 'Не указан')}</dd></div><div><dt>Цель знакомства</dt><dd>{_e(GOALS.get(person.get('goal'), 'Не указана'))}</dd></div></dl>
    <section class="person-section person-skills"><h2>Навыки и темы</h2><p class="multiline">{_e(person.get('skills') or 'Участник пока не добавил навыки.')}</p></section>
    <p class="person-summary-note">Направление, цель и опыт указаны самим участником.</p>
  </article>
  <aside class="panel person-action" id="person-next-step" aria-labelledby="person-next-step-title">
    <span class="eyebrow">СЛЕДУЮЩИЙ ШАГ</span><h2 id="person-next-step-title">Начните с общего интереса</h2><p>Предложите обсудить проект, работу или обменяться опытом. В запросе коротко расскажите о задаче и о том, чем можете быть полезны.</p>
    <button class="button primary full" id="request-connection" type="button">Предложить знакомство</button><p id="person-action-hint" class="help" role="status"></p><div id="person-follow-slot"></div>
    <p class="help">Для запроса нужно войти в аккаунт. Переписка откроется только после принятия запроса участником.</p>
    <p class="help person-contact-note">Имя и контакты из аккаунта не передаются. Здесь показаны только сведения, выбранные самим участником.</p>
    <div class="person-share"><button type="button" class="button secondary full" id="share-person">Поделиться профилем</button><p class="help">Ссылка открывает только публичные сведения.</p></div>
  </aside>
  <section class="panel person-story" aria-labelledby="person-story-title"><h2 id="person-story-title">Чем могу быть полезен</h2><p class="multiline">{_e(person.get('about') or 'Участник пока не добавил описание опыта.')}</p></section>
  <aside class="panel safety-note person-safety"><h2>Как оценить профиль</h2><p>Модерация проверяет содержание профиля, но не подтверждает квалификацию и не гарантирует результат знакомства.</p><p>Обсудите конкретную задачу и ожидания до начала совместной работы.</p><button class="text-button" id="report-person" type="button">Сообщить о проблеме</button>
  </aside>
  {_portfolio_content(portfolio or [])}
  <section class="panel person-portfolio person-opportunities" id="person-opportunities" aria-labelledby="person-opportunities-title">
    <h2 id="person-opportunities-title">Предложения по проектам и наставничеству</h2>
    <p class="help">Здесь участники и работодатели могут обсудить конкретные предложения. Содержание доступно после входа; контакты и условия сотрудничества не раскрываются автоматически.</p>
    <div id="person-opportunities-list" aria-live="polite"><p class="help">Войдите в аккаунт участника или работодателя для просмотра предложений.</p></div>
  </section>
  {_reputation_content(reputation or [])}
</section>"""


def community_page(mode: str = "directory", person: dict | None = None,
                   portfolio: list[dict] | None = None,
                   reputation: list[dict] | None = None) -> HTMLResponse:
    titles = {
        "directory": "Профессиональное сообщество",
        "profile": "Мой профессиональный профиль",
        "portfolio": "Моё портфолио",
        "reputation": "Рекомендации коллег",
        "author-articles": "Авторские материалы",
        "courses": "Конструктор курсов",
        "feed": "Профессиональная лента",
        "questions": "Спросите опытного",
        "groups": "Группы и клубы по интересам",
        "circle": "Мой круг",
        "meetings": "Давайте вместе",
        "mentoring": "Наставничество",
        "projects": "Совместные проекты",
        "discovery": "Рекомендации для меня",
        "saved": "Сохранённое",
        "connections": "Профессиональные связи",
        "moderation": "Модерация сообщества",
        "person": str((person or {}).get("public_name", "Профессиональный профиль")),
    }
    title = titles[mode]
    content = _public_content(person, portfolio, reputation) if mode == "person" and person else '<div class="loading" role="status">Загружаем сообщество…</div>'
    intro = """<section class="community-hero"><div><span class="eyebrow">ПРОФЕССИОНАЛЬНОЕ СООБЩЕСТВО</span><h1>Опыт становится ценнее,<br> когда им делятся.</h1><p>Найдите коллег, займитесь интересным проектом, обсудите то, что важно, или освойте новый навык. Начните с того, что полезно вам сегодня.</p><div class="community-hero-actions"><a class="button light" href="#community-section-content">Посмотреть участников</a><a class="community-profile-link" href="/community/profile">Создать свой профиль</a></div><p class="community-entry-note">Вы можете познакомиться с разделами, прежде чем создавать профиль.</p></div><aside class="hero-note community-start" aria-labelledby="community-start-title"><h2 id="community-start-title">С чего начать сегодня?</h2><div class="community-start-links"><a href="/community/projects"><strong>Работа и проекты</strong><span>Совместные проекты и задачи компаний</span></a><a href="/community/groups?view=clubs"><strong>Общение и интересы</strong><span>Клубы и люди с общими увлечениями</span></a><a href="/academy"><strong>Обучение и развитие</strong><span>Открытые уроки в своём темпе</span></a></div></aside></section>""" if mode == "directory" else ""
    section_title = "Профессиональный профиль" if mode == "person" else title
    shortcut_label = "К списку участников" if mode == "directory" else "К содержанию раздела"
    markup = f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_e(title)} | СТАЖНО</title>
<meta name="description" content="Профессиональные профили, обмен опытом и знакомства по взаимному согласию на СТАЖНО.">
<meta name="robots" content="noindex, nofollow"><meta name="theme-color" content="#0b2d26">
<link rel="icon" href="/static/favicon.svg" type="image/svg+xml">
<link rel="stylesheet" href="{_asset('community.css')}"><script src="{_asset('community.js')}" defer></script>
</head><body data-community-page="{mode}" data-person-id="{_e((person or {}).get('public_id'))}">
<a class="skip-link" href="#community-section-content">К основному содержанию</a>
<header class="community-header"><div class="wrap header-row"><a class="brand" href="/" aria-label="СТАЖНО — на главную"><img src="/static/brand-symbol.svg" width="32" height="32" alt=""><span class="brand-word">стажно<span class="brand-dot">.</span>ру</span></a>
<nav aria-label="Основное меню"><a href="/#jobs">Вакансии</a><a href="/community" aria-current="page">Сообщество</a><a href="/journal">Журнал</a></nav>
<div class="header-actions"><button id="reading-mode-toggle" class="text-button reading-toggle" type="button" aria-pressed="false" aria-label="Включить крупный текст">Аа <span>Крупный текст</span></button><a class="button secondary compact" href="/#account">Мой кабинет</a></div></div></header>
<main id="community-main" class="wrap">{intro}
<div class="community-section-shortcut"><span>Раздел: <strong>{_e(section_title)}</strong></span><a href="#community-section-content">{shortcut_label}</a></div>
<nav class="community-tabs" aria-label="Разделы сообщества"><a href="/community"{' aria-current="page"' if mode == 'directory' else ''}>Участники</a><a href="/community/feed"{' aria-current="page"' if mode == 'feed' else ''}>Лента <span id="feed-alert-badge" class="count" hidden></span></a><a href="/community/questions"{' aria-current="page"' if mode == 'questions' else ''}>Спросите опытного</a><a href="/community/circle"{' aria-current="page"' if mode == 'circle' else ''}>Мой круг</a><a href="/community/meetings"{' aria-current="page"' if mode == 'meetings' else ''}>Давайте вместе</a><a href="/community/groups"{' aria-current="page"' if mode == 'groups' else ''}>Группы и клубы</a><a href="/community/mentoring"{' aria-current="page"' if mode == 'mentoring' else ''}>Наставничество</a><a href="/community/projects"{' aria-current="page"' if mode == 'projects' else ''}>Проекты</a><a href="/community/recommendations"{' aria-current="page"' if mode in ('discovery', 'saved') else ''}>Для меня</a><a href="/community/profile"{' aria-current="page"' if mode in ('profile', 'portfolio', 'reputation', 'author-articles', 'courses') else ''}>Мой профиль</a><a href="/community/connections"{' aria-current="page"' if mode == 'connections' else ''}>Мои связи <span id="community-unread" class="count" hidden></span></a><a href="/community/moderation" id="moderation-nav" hidden>Модерация</a></nav>
<section id="community-section-content" tabindex="-1" aria-label="{_e(section_title)}">
{'<section class="panel"><h2>Конкретные задачи компаний</h2><p>Работодатели готовят проектные задания, а специалисты с опубликованным профилем могут просматривать одобренные задачи.</p><div class="actions"><a class="button primary" href="/community/task-catalog">Каталог задач</a><a class="button secondary" href="/community/employer-tasks">Мои задачи компании</a></div></section>' if mode == "projects" else ''}
{'<p><a class="button secondary" href="/community/employer-task-reviews">Модерация задач компаний</a></p>' if mode == "moderation" else ''}
<p id="community-notice" class="notice" role="status" aria-live="polite" hidden></p>
<div id="community-content">{content}</div>
</section>
<noscript><div class="panel"><p>Для поиска участников и работы с профилем включите JavaScript. Публичный профиль можно прочитать без него.</p><a href="/journal">Перейти в журнал</a></div></noscript>
</main>
<footer class="community-footer wrap"><p><strong>СТАЖНО.</strong> Ваш опыт работает на вас.</p><div><a href="/academy">Обучение</a><a href="/community/courses">Создать курс</a><a href="/journal/guide/overview">Материалы и мероприятия</a><a href="/journal/kak-proverit-vakansiyu">Безопасное знакомство</a><a href="/">На главную</a></div></footer>
<dialog id="community-dialog" aria-labelledby="community-dialog-title"><div class="dialog-top"><h2 id="community-dialog-title"></h2><button class="icon-button" type="button" id="close-community-dialog" aria-label="Закрыть окно">×</button></div><div id="community-dialog-content"></div></dialog>
</body></html>"""
    return HTMLResponse(markup, headers={
        "Cache-Control": "no-store", "Pragma": "no-cache", "X-Robots-Tag": "noindex, nofollow",
    })


def install_community_pages(app) -> None:
    from .main import get_connection
    from .community import public_person

    @app.get("/community", include_in_schema=False)
    def community_directory():
        return community_page()

    @app.get("/community/feed", include_in_schema=False)
    def professional_feed():
        return community_page("feed")

    @app.get("/community/questions", include_in_schema=False)
    def community_questions():
        return community_page("questions")

    @app.get("/community/meetings", include_in_schema=False)
    def community_meetings():
        return community_page("meetings")

    @app.get("/community/circle", include_in_schema=False)
    def my_circle():
        return community_page("circle")

    @app.get("/community/groups", include_in_schema=False)
    def professional_groups():
        return community_page("groups")

    @app.get("/community/mentoring", include_in_schema=False)
    def community_mentoring():
        return community_page("mentoring")

    @app.get("/community/projects", include_in_schema=False)
    def community_projects():
        return community_page("projects")

    @app.get("/community/recommendations", include_in_schema=False)
    def community_recommendations():
        return community_page("discovery")

    @app.get("/community/saved", include_in_schema=False)
    def community_saved():
        return community_page("saved")

    @app.get("/community/profile", include_in_schema=False)
    def professional_profile():
        return community_page("profile")

    @app.get("/community/portfolio", include_in_schema=False)
    def professional_portfolio():
        return community_page("portfolio")

    @app.get("/community/reputation", include_in_schema=False)
    def professional_reputation():
        return community_page("reputation")

    @app.get("/community/author-articles", include_in_schema=False)
    def author_articles():
        return community_page("author-articles")

    @app.get("/community/courses", include_in_schema=False)
    def course_builder():
        return community_page("courses")

    @app.get("/community/connections", include_in_schema=False)
    def professional_connections():
        return community_page("connections")

    @app.get("/community/moderation", include_in_schema=False)
    def community_moderation():
        return community_page("moderation")

    @app.get("/people/{public_id}", include_in_schema=False)
    def public_professional_profile(public_id: str, db=Depends(get_connection)):
        from .community_portfolio import public_portfolio
        from .community_reputation import public_recommendations
        return community_page("person", public_person(db, public_id), public_portfolio(db, public_id),
                              public_recommendations(db, public_id))
