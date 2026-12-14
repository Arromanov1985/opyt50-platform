"""Browser smoke for the candidate career overview."""
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.request import urlopen

from playwright.sync_api import sync_playwright, expect


ROOT = Path(__file__).resolve().parents[1]
URL = "http://127.0.0.1:8767"
HEADERS = {"X-Requested-With": "OPYT50"}


def seed_readiness_profiles(db_file):
    # Registration may leave a partial profile. Keep optional fields complete
    # so the old percentage gate cannot accidentally pass these required fields.
    with sqlite3.connect(db_file) as db:
        for email, profession, city in (
            ("buhgalter@demo.example", "", "Москва"),
            ("inzhen@demo.example", "Инженер", ""),
        ):
            user_id = db.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()[0]
            db.execute(
                "UPDATE candidate_profiles SET profession=?,city=?,about=? WHERE user_id=?",
                (profession, city, "Демонстрационный опыт для проверки кабинета.", user_id),
            )
            db.execute(
                "INSERT INTO account_controls(user_id,email_verified) VALUES(?,1) "
                "ON CONFLICT(user_id) DO UPDATE SET email_verified=1", (user_id,),
            )


def exercise_application_destinations(page, jobs):
    # Two real applications make the older target distinguishable from the
    # default newest-first queue. They use this test's existing temporary DB.
    applications = []
    for title in ("Бухгалтер", "Инженер по эксплуатации"):
        vacancy_id = next(job["id"] for job in jobs if job["title"] == title)
        response = page.request.post(
            URL + "/api/candidate/applications", headers=HEADERS,
            data={"vacancy_id": vacancy_id},
        )
        assert response.status == 201, response.text()
        applications.append(response.json()["id"])
    target_id = applications[0]
    before = page.request.get(URL + "/api/candidate/applications").json()["applications"]
    # API-created test records require a fresh dashboard load, not a tab switch.
    page.reload()
    expect(page.locator("[data-dashboard-tab-select]")).to_be_visible()
    page.locator("[data-dashboard-tab-select]").select_option("overview")
    stages = page.locator("#dashboard-main .candidate-stage-overview")
    expect(stages).to_be_visible()
    assert sum(int(card.locator("strong").inner_text()) for card in
               stages.locator(".candidate-stage-card").all()) == len({row["id"] for row in before})
    stages.locator('[data-filter="active"]').click()
    expect(page.locator(".candidate-application-toolbar")).to_be_visible()
    expect(page.locator('[data-candidate-app-action="filter"][data-filter="active"]')).to_have_attribute("aria-pressed","true")
    selector = page.locator("[data-dashboard-tab-select]")
    selector.select_option("overview")
    expect(page.locator(".candidate-stage-overview")).to_be_visible()
    selector.select_option("applications")
    expect(page.locator(".candidate-application-card:visible").first).to_have_attribute(
        "data-application-id", str(applications[1])
    )
    page.locator("#candidate-application-search").fill("несуществующая вакансия")
    page.locator("[data-candidate-app-action='filter'][data-filter='closed']").click()
    expect(page.locator(".candidate-application-card:visible")).to_have_count(0)
    selector.select_option("overview")
    page.locator(
        f".candidate-overview-item [data-v02-action='open-candidate-applications'][data-application-id='{target_id}']"
    ).click()
    expect(page.locator("#candidate-application-search")).to_have_value("")
    expect(page.locator("[data-candidate-app-action='filter'][data-filter='all']")).to_have_attribute(
        "aria-pressed", "true"
    )
    target = page.locator(f".candidate-application-card[data-application-id='{target_id}']")
    expect(target).to_be_visible()
    expect(target).to_be_focused()
    expect(page.locator(".candidate-application-card:visible").first).to_have_attribute(
        "data-application-id", str(target_id)
    )
    assert page.request.get(URL + "/api/candidate/applications").json()["applications"] == before

    assert page.request.post(URL + "/api/logout", headers=HEADERS).status == 200
    login(page, "company@demo.example")
    selector.select_option("applications")
    stale_vacancy = next(job["id"] for job in jobs if job["title"] == "Кладовщик")
    page.locator("#employer-applications-vacancy").select_option(str(stale_vacancy))
    page.locator("[data-v02-action='employer-application-filter'][data-filter='closed']").click()
    page.locator("#employer-application-search").fill("нет такого кандидата")
    expect(page.locator(".application-review-card:visible")).to_have_count(0)
    selector.select_option("overview")
    page.locator(".overview-priority [data-v02-action='open-employer-applications']").click()
    expect(page.locator("#employer-applications-vacancy")).to_have_value("all")
    expect(page.locator("#employer-application-search")).to_have_value("")
    expect(page.locator("[data-v02-action='employer-application-filter'][data-filter='attention']")).to_have_attribute(
        "aria-pressed", "true"
    )
    expect(page.locator(".application-review-card:visible")).to_have_count(2)
    for application_id in applications:
        expect(page.locator(f".application-review-card[data-application-id='{application_id}']")).to_be_visible()
    # These overview links only navigate; application decisions remain explicit.
    result = page.request.get(URL + "/api/employer/applications")
    assert result.status == 200, result.text()
    assert all(item["status"] == "applied" for item in result.json()["applications"])

    # Turn one application into an introduction and verify the unified feed
    # keeps it as one relationship instead of duplicating application + invitation.
    interest = page.request.post(
        URL + f"/api/employer/applications/{applications[0]}/interest",
        headers=HEADERS,
    )
    assert interest.status == 200, interest.text()
    assert page.request.post(URL + "/api/logout", headers=HEADERS).status == 200
    login(page, "kladovshik@demo.example")
    feed = page.locator("#dashboard-main .candidate-interaction-feed")
    expect(feed).to_be_visible()
    candidate_apps = page.request.get(URL + "/api/candidate/applications").json()["applications"]
    candidate_invites = page.request.get(URL + "/api/candidate/invitations").json()["invitations"]
    expected_feed_records = len({row["id"] for row in candidate_apps}) + sum(
        1 for row in candidate_invites if not row.get("application_id")
    )
    expect(feed.locator(".candidate-interaction-entry")).to_have_count(min(expected_feed_records, 6))


def exercise_profile_readiness(page):
    for email, field, heading in (
        ("buhgalter@demo.example", "profession", "Укажите профессию"),
        ("inzhen@demo.example", "city", "Укажите город"),
    ):
        assert page.request.post(URL + "/api/logout", headers=HEADERS).status == 200
        login(page, email)
        expect(page.locator(".overview-health")).to_contain_text("Основные сведения")
        expect(page.locator(".overview-health > strong")).to_have_text("50%")
        expect(page.locator(".overview-priority h3")).to_have_text(heading)
        profile_before = page.request.get(URL + "/api/me").json()["user"]["profile"]
        assert profile_before[field] == ""
        page.locator(
            f".overview-priority [data-action='open-candidate-profile'][data-profile-field='{field}']"
        ).click()
        expect(page.locator(f"#profile-{field}")).to_be_focused()
        expect(page.locator(f"#profile-{field}")).to_have_value("")
        assert page.request.get(URL + "/api/me").json()["user"]["profile"] == profile_before

    user = page.request.get(URL + "/api/me").json()["user"]
    profile = {key: user["profile"][key] for key in (
        "profession", "city", "skills", "salary_min", "schedule", "employment", "about",
    )}
    profile.update(city="Москва", is_active=False, phone=user["phone"],
                   skills="", about="", salary_min=0)
    response = page.request.put(URL + "/api/candidate/profile", headers=HEADERS, data=profile)
    assert response.status == 200, response.text()
    page.goto(URL, wait_until="networkidle")
    expect(page.locator(".overview-health > strong")).to_have_text("100%")
    expect(page.locator(".overview-priority h3")).to_have_text("Подбор на паузе")
    page.locator(
        ".overview-priority [data-action='open-candidate-profile'][data-profile-field='is_active']"
    ).click()
    expect(page.locator("#profile-active")).to_be_focused()
    expect(page.locator("#profile-active")).not_to_be_checked()
    assert page.request.get(URL + "/api/me").json()["user"]["profile"]["is_active"] == 0

    # Turning search back on with only profession/city must prioritize jobs,
    # not pressure the candidate to write optional experience a second time.
    profile["is_active"] = True
    response = page.request.put(URL + "/api/candidate/profile", headers=HEADERS, data=profile)
    assert response.status == 200, response.text()
    page.goto(URL, wait_until="networkidle")
    expect(page.locator(".overview-health > strong")).to_have_text("100%")
    first_task = page.locator(".overview-action-center .overview-action-item").first
    expect(first_task).to_contain_text("ваканси")


def login(page, email, password="DemoPass2026!"):
    response = page.request.post(
        URL + "/api/login",
        headers=HEADERS,
        data={"email": email, "password": password},
    )
    assert response.status == 200, response.text()
    page.goto(URL, wait_until="networkidle")


def exercise_saved_searches(page):
    assert page.request.post(URL + "/api/logout", headers=HEADERS).status == 200
    login(page, "kladovshik@demo.example")
    mobile_section = page.locator("[data-dashboard-tab-select]")
    expect(mobile_section).to_be_visible()
    mobile_section.select_option("favorites")
    panel = page.locator("#candidate-saved-searches")
    expect(panel).to_be_visible()
    form = panel.locator("#saved-search-form")
    expect(form).to_be_visible()
    form.locator("[name='q']").fill("Кладовщик")
    form.locator("[name='city']").fill("Подольск")
    form.locator("[name='alerts_enabled']").check()
    form.locator("button[type='submit']").click()
    row = panel.locator(".saved-search-row")
    expect(row).to_have_count(1)
    expect(row).to_contain_text("Кладовщик")
    expect(row).to_contain_text("Новых совпадений нет")
    row.locator("[data-saved-search-action='open']").click()
    expect(panel.locator("#saved-search-results .job-card").first).to_be_visible()
    assert page.evaluate("""() => {
      const element = document.querySelector('#candidate-saved-searches');
      return element && element.scrollWidth <= element.clientWidth + 3;
    }"""), "Saved searches must fit the mobile cabinet"
    mobile_section.select_option("overview")
    expect(page.locator("#saved-search-overview")).to_contain_text("Сохранённых поисков: 1")
    mobile_section.select_option("favorites")
    row = panel.locator(".saved-search-row")
    expect(row).to_have_count(1)
    row.locator("[data-saved-search-action='toggle']").click()
    expect(row).to_contain_text("Подписка выключена")
    page.once("dialog", lambda dialog: dialog.accept())
    row.locator("[data-saved-search-action='delete']").click()
    expect(panel.locator(".saved-search-row")).to_have_count(0)
    expect(panel.locator("#saved-search-message")).to_have_text("Поиск удалён.")


def exercise_task_opportunities(page):
    """Check the private preview contract separately from real catalogue API tests."""
    user = page.request.get(URL + "/api/me").json()["user"]
    root = page.locator("[data-today-tasks-content]")
    refresh = page.locator("[data-today-tasks-refresh]")
    expect(root).to_contain_text("активный опубликованный профиль")
    expect(root.get_by_role("link", name="Проверить мой профиль")).to_have_attribute(
        "href", "/community/profile"
    )
    expect(page.locator(".today-task-links a[href='/community/task-interests']")).to_be_visible()

    def task(task_id, title, status="approved"):
        return {"id":task_id, "title":title, "status":status,
                "company_name":"Учебная компания", "expected_result":"Понятный план работы отдела",
                "meeting_format":"online", "commitment":"one_off", "city":"Москва"}

    tasks = [task("0"*32, "Неодобренный черновик", "pending"),
             task("8"*32, "Настроить продажи <img src=x onerror=alert(1)>"),
             task("9"*32, "Обучить команду работе с заказами"),
             task("a"*32, "Третья задача за пределами обзора")]
    requested_actors = []

    def catalogue(route):
        requested_actors.append(route.request.headers.get("x-community-actor"))
        route.fulfill(json={"tasks":tasks, "page":1, "has_more":False})

    page.route("**/api/community/task-catalog", catalogue)
    refresh.click()
    cards = root.locator("[data-today-task]")
    expect(cards).to_have_count(2)
    expect(root).to_contain_text("Настроить продажи <img src=x onerror=alert(1)>")
    expect(root.locator("img")).to_have_count(0)
    expect(root).not_to_contain_text("Неодобренный черновик")
    expect(root).not_to_contain_text("Третья задача за пределами обзора")
    expect(cards.first.locator("a")).to_have_attribute(
        "href", "/community/task-catalog?task=" + "8"*32
    )
    assert requested_actors and set(requested_actors) == {str(user["id"])}, \
        "Every catalogue read must carry this dashboard's actor"
    expect(root).not_to_contain_text("подходящ")
    refresh.focus()
    page.keyboard.press("Tab")
    expect(cards.first.locator("a")).to_be_focused()
    page.set_viewport_size({"width":320,"height":844})
    page.locator("#reading-mode-toggle").click()
    assert root.evaluate("element => element.scrollWidth <= element.clientWidth + 3"), \
        "Project opportunities must reflow at 320px with large text"
    assert cards.first.locator("a").bounding_box()["height"] >= 44
    page.locator("#reading-mode-toggle").click()
    page.set_viewport_size({"width":390,"height":844})

    # A failed refresh must remove old private cards and must not claim an empty catalogue.
    page.unroute("**/api/community/task-catalog", catalogue)
    page.route("**/api/community/task-catalog", lambda route: route.fulfill(
        status=503,json={"detail":"Учебный сетевой сбой"}
    ))
    refresh.click()
    expect(root).to_contain_text("Не удалось получить задачи")
    expect(cards).to_have_count(0)
    expect(root).not_to_contain_text("Одобренных задач пока нет")
    page.unroute("**/api/community/task-catalog")
    page.route("**/api/community/task-catalog", lambda route: route.fulfill(
        json={"tasks":[task("0"*32, "Неодобренный черновик", "pending")],"page":1,"has_more":False}
    ))
    refresh.click()
    expect(root).to_contain_text("Не удалось получить задачи")
    expect(root).not_to_contain_text("Одобренных задач пока нет")
    expect(cards).to_have_count(0)
    page.unroute("**/api/community/task-catalog")
    page.route("**/api/community/task-catalog", lambda route: route.fulfill(
        json={"tasks":[],"page":1,"has_more":False}
    ))
    refresh.click()
    expect(root).to_contain_text("Одобренных задач пока нет")
    page.unroute("**/api/community/task-catalog")

    # The response may belong to a session changed after the read was authorized.
    changed = {"value":False}

    def changing_catalogue(route):
        changed["value"] = True
        route.fulfill(json={"tasks":tasks,"page":1,"has_more":False})

    def changing_session(route):
        route.fulfill(json={"user":{**user, "id":user["id"]+100000} if changed["value"] else user})

    page.route("**/api/community/task-catalog", changing_catalogue)
    page.route("**/api/me", changing_session)
    refresh.click()
    expect(root).to_contain_text("Аккаунт изменился")
    expect(cards).to_have_count(0)
    page.unroute("**/api/me", changing_session)
    page.unroute("**/api/community/task-catalog", changing_catalogue)

    page.route("**/api/community/task-catalog", catalogue)
    refresh.click()
    expect(cards).to_have_count(2)
    page.evaluate("""() => {
      Object.defineProperty(document, 'hidden', {configurable:true, value:true});
      document.dispatchEvent(new Event('visibilitychange'));
    }""")
    expect(cards).to_have_count(0)
    expect(root).to_contain_text("Проверим задачи при возвращении")
    page.evaluate("""() => {
      delete document.hidden;
      document.dispatchEvent(new Event('visibilitychange'));
    }""")
    expect(cards).to_have_count(2)
    page.unroute("**/api/community/task-catalog", catalogue)
    refresh.click()
    expect(root).to_contain_text("активный опубликованный профиль")
    expect(cards).to_have_count(0)


def run_overview(page):
    browser_errors = []
    page.on("pageerror", lambda error: browser_errors.append(str(error)))
    navigation_writes = []
    page.on("request", lambda request: navigation_writes.append((request.method, request.url))
            if "/api/" in request.url and request.method not in {"GET", "HEAD", "OPTIONS"}
            else None)

    # A real pending invitation must beat an unverified email in the main CTA.
    # These are isolated fictional demo accounts in a temporary local database.
    employer = page.request.post(
        URL + "/api/login", headers=HEADERS,
        data={"email": "company@demo.example", "password": "DemoPass2026!"},
    )
    assert employer.status == 200, employer.text()
    vacancy_list = page.request.get(URL + "/api/employer/vacancies")
    assert vacancy_list.status == 200
    vacancy_id = next(
        job["id"] for job in vacancy_list.json()["jobs"] if job["title"] == "Кладовщик"
    )
    matches = page.request.get(URL + f"/api/employer/vacancies/{vacancy_id}/matches")
    assert matches.status == 200
    candidate_id = next(
        candidate["candidate_id"]
        for candidate in matches.json()["matches"]
        if candidate["profession"] == "Кладовщик"
    )
    invite = page.request.post(
        URL + "/api/employer/invitations", headers=HEADERS,
        data={"vacancy_id": vacancy_id, "candidate_id": candidate_id},
    )
    assert invite.status == 201, invite.text()
    assert page.request.post(URL + "/api/logout", headers=HEADERS).status == 200

    login(page, "kladovshik@demo.example")
    email_status = page.request.get(URL + "/api/account/email/status")
    assert email_status.status == 200
    assert email_status.json()["email_verified"] is False
    dashboard = page.locator("#dashboard-main")
    expect(dashboard.locator(".overview-priority h3")).to_have_text(
        "Ответьте на приглашение работодателя"
    )
    expect(dashboard.locator(".overview-priority [data-action='open-candidate-invitations']")).to_be_visible()
    expect(dashboard.locator(".candidate-status-row")).to_contain_text("Подтвердите email")
    expect(dashboard).to_contain_text("ВАШ СЛЕДУЮЩИЙ ШАГ")
    expect(dashboard.locator("#today-heading-title")).to_have_text("Мои возможности")
    expect(dashboard.locator(".today-date")).not_to_have_text("")
    expect(dashboard.locator(".today-card")).to_have_count(3)
    expect(dashboard.locator("[data-today-article-link]")).to_have_attribute("href", re.compile(r"^/journal/[a-z0-9-]+$"))
    expect(dashboard.locator(".today-card a[href='/community/questions']")).to_be_visible()
    expect(dashboard.locator(".today-card a[href='/academy']")).to_be_visible()
    expect(dashboard.locator(".today-more a[href='/community/projects']")).to_be_visible()
    expect(dashboard.locator(".overview-stat-card")).to_have_count(4)
    expect(dashboard.locator(".candidate-status-row")).to_be_visible()
    expect(dashboard.locator(".candidate-status-chip")).to_have_count(3)
    feed = dashboard.locator(".candidate-interaction-feed")
    expect(feed).to_be_visible()
    expect(feed.locator(".candidate-interaction-entry")).to_have_count(1)
    expect(feed.locator('[data-action="open-candidate-invitations"]')).to_have_count(1)
    assert not any(fragment in feed.inner_html() for fragment in ("mailto:", "tel:", "data-contact-phone", "data-contact-email"))
    expect(dashboard.locator(".candidate-overview-grid")).to_be_visible()
    expect(dashboard).to_contain_text("Вакансии для вас")
    expect(dashboard).to_contain_text("Сейчас в процессе")
    expect(dashboard.locator(".candidate-overview-section")).to_have_count(3)
    expect(dashboard.locator(".candidate-invitations-preview")).to_be_visible()
    tasks = dashboard.locator(".overview-action-center")
    expect(tasks).to_be_visible()
    expect(tasks).to_contain_text("Приглашения, ожидающие ответа")
    expect(tasks).to_contain_text("Подтвердить электронную почту")
    assert tasks.locator(".overview-action-item").count() >= 2
    expect(tasks.locator("[data-action='open-candidate-invitations']")).to_be_visible()
    expect(dashboard.locator(".candidate-stage-overview")).to_be_visible()
    expect(dashboard.locator(".candidate-stage-card")).to_have_count(3)

    # The overview must remain usable at the core mobile width.
    page.set_viewport_size({"width": 390, "height": 844})
    expect(dashboard.locator(".candidate-overview-grid")).to_be_visible()
    assert page.evaluate("""() => {
      const center = document.querySelector('#dashboard-main .overview-action-center');
      return center && center.scrollWidth <= center.clientWidth + 3;
    }"""), "Candidate action center must fit a 390px viewport"
    expect(dashboard.locator(".candidate-status-row")).to_be_visible()
    expect(dashboard.locator(".candidate-status-chip").first).to_be_visible()
    for width in (390, 320):
        page.set_viewport_size({"width": width, "height": 844})
        assert page.evaluate("""() => {
          const daily = document.querySelector(".today-daily");
          return daily && daily.scrollWidth <= daily.clientWidth + 3 &&
            [...daily.querySelectorAll("a")].filter(a => a.getClientRects().length > 0)
            .every(a => a.getBoundingClientRect().height >= 44);
        }"""), f"Today links and content must remain readable at {width}px"
    page.set_viewport_size({"width": 390, "height": 844})
    mobile_section = page.locator("[data-dashboard-tab-select]")
    expect(mobile_section).to_be_visible()
    expect(mobile_section.locator("option")).to_have_count(9)
    expect(page.locator(".dashboard-tabs")).to_be_hidden()
    expect(page.locator(".mobile-quick-nav")).to_be_hidden()
    expect(page.locator("#mobile-member-actions")).to_be_visible()

    # Primary overview actions stay direct; section navigation uses the compact mobile switcher.
    dashboard.locator("[data-tab='offers']").first.click()
    expect(dashboard).to_contain_text("Подходящие вакансии")
    recommendation = dashboard.locator(".job-card").first
    expect(recommendation.locator(".match-score")).to_be_visible()
    expect(recommendation.locator(".match-score")).to_contain_text("%")
    explanation = recommendation.locator("details.match-explanation")
    expect(explanation).to_be_visible()
    explanation.locator("summary").click()
    expect(explanation.locator(".match-factor-row")).to_have_count(6)
    expect(explanation).to_contain_text("Возраст и другие личные характеристики не используются")
    mobile_section.select_option("overview")
    expect(dashboard.locator(".candidate-overview-grid")).to_be_visible()
    expect(dashboard.locator(".candidate-invitations-preview")).to_be_visible()
    assert page.evaluate("""() => {
      const invitation = document.querySelector('#dashboard-main .candidate-invitations-preview');
      const regular = document.querySelector('#dashboard-main .candidate-overview-grid');
      return invitation && regular &&
        invitation.getBoundingClientRect().top < regular.getBoundingClientRect().top;
    }"""), "Unanswered invitations must precede routine recommendations"
    assert page.evaluate("""() => {
      const stats = document.querySelector('#dashboard-main .overview-stat-grid');
      return stats && getComputedStyle(stats).gridTemplateColumns.trim().split(/\\s+/).length === 2;
    }"""), "Candidate KPIs must use two readable columns at 390px"
    assert page.evaluate("""() => {
      const chips = document.querySelector('#dashboard-main .candidate-status-row');
      return chips && getComputedStyle(chips).gridTemplateColumns.trim().split(/\\s+/).length === 2;
    }"""), "Candidate trust indicators must fit two columns at 390px"
    page.locator("#reading-mode-toggle").click()
    assert page.evaluate("""() => {
      const stats = document.querySelector('#dashboard-main .overview-stat-grid');
      return stats && getComputedStyle(stats).gridTemplateColumns.trim().split(/\\s+/).length === 1;
    }"""), "Large-text mode must retain full-width candidate KPI cards"
    page.locator("#reading-mode-toggle").click()

    # Account-security controls are available without leaving the dashboard.
    mobile_section.focus()
    mobile_section.select_option("security")
    expect(page.locator("[data-dashboard-tab-select]")).to_be_focused()
    expect(page.locator("[data-dashboard-tab-select]")).to_have_value("security")
    expect(dashboard).to_contain_text("БЕЗОПАСНОСТЬ АККАУНТА")
    expect(dashboard.locator("#security-password-form")).to_be_visible()
    expect(dashboard.locator("[data-action='revoke-other-sessions']")).to_be_visible()
    expect(dashboard.locator(".account-security-summary")).to_be_visible()

    exercise_application_destinations(page, vacancy_list.json()["jobs"])
    exercise_profile_readiness(page)
    assert not navigation_writes, "Overview navigation must not mutate account or application state: " + str(navigation_writes)

    exercise_saved_searches(page)
    # Explicit preference writes are tested after the read-only navigation assertion.
    assert page.request.post(URL + "/api/logout", headers=HEADERS).status == 200
    login(page, "kladovshik@demo.example")
    preferences = page.locator("[data-today-preferences]")
    expect(preferences.locator("summary")).to_be_visible()
    preferences.locator("summary").click()
    preferences.locator("input[value=learning]").check()
    preferences.locator("button[type=submit]").click()
    expect(preferences.locator("[role=status]")).to_contain_text("Интересы сохранены")
    expect(page.locator("[data-today-personal-action]")).to_contain_text("Освоить полезный навык")
    expect(page.locator("[data-today-personal-action] a")).to_have_attribute("href", "/academy")
    page.reload()
    expect(page.locator("[data-today-personal-action]")).to_contain_text("Освоить полезный навык")
    preferences.locator("summary").click()
    expect(preferences.locator("input[value=learning]")).to_be_checked()
    preferences.locator("[data-today-clear]").click()
    preferences.locator("button[type=submit]").click()
    expect(preferences.locator("[role=status]")).to_contain_text("Настройки удалены")
    expect(page.locator("[data-today-personal-action]")).to_be_hidden()
    exercise_task_opportunities(page)
    # Deterministic UI contract for an approved editorial response. Real API
    # publication/visibility is covered by the separate SQLite/PG regressions.
    page.route("**/api/public/today/editorial", lambda route: route.fulfill(json={
        "day":"2026-12-04","timezone":"Europe/Moscow",
        "article":{"title":"Материал по плану","description":"Проверка подборки","href":"/journal/kak-proverit-vakansiyu"},
        "topic":"Какой навык помогает вам сегодня?",
        "lesson":{"title":"Урок по плану","course":"Учебный курс","minutes":10,"href":"/academy/ai-basics/what-ai-does"},
        "event":{"title":"Учебная встреча","event_date":"2026-12-05","event_format":"online",
                 "organizer":"Вымышленный организатор","href":"/journal/test-event"},
    }))
    page.reload()
    expect(page.locator("[data-today-article-title]")).to_have_text("Материал по плану")
    expect(page.locator("[data-today-topic]")).to_have_text("Какой навык помогает вам сегодня?")
    expect(page.locator("[data-today-lesson-link]")).to_have_attribute("href","/academy/ai-basics/what-ai-does")
    expect(page.locator("[data-today-event]")).to_be_visible()
    event_link = page.locator("[data-today-event-link]")
    expect(event_link).to_be_visible()
    assert event_link.bounding_box()["height"] >= 44
    expect(page.locator("[data-today-editorial-date]")).to_contain_text("04.12.2026")
    page.unroute("**/api/public/today/editorial")
    root_id = "1" * 32
    # Synthetic response for the rendering contract only. Actual moderation and
    # ownership are exercised in API/PG tests.
    page.route("**/api/community/today/activity", lambda route: route.fulfill(json={
        "recent_days":7,
        "replies":{"entries":[{"post_id":root_id,"title":"Ответ на ваш вопрос","reply_id":"2"*32}],"has_more":False},
        "thanks":{"entries":[{"post_id":root_id,"title":"Ваш полезный совет","answer_id":"3"*32}],"has_more":False},
        "groups":{"entries":[{"post_id":root_id,"title":"Интересная поездка","group_name":"Путешествия и прогулки","group_slug":"travel"}],"has_more":False},
        "meetings":{"entries":[
            {"id":"4"*32,"title":"Прогулка по вечерней Москве",
             "starts_at":"2030-12-05T21:15:00.000000+00:00","format":"offline","city":"Москва"},
            {"id":"5"*32,"title":"Книжный клуб <img src=x onerror=alert(1)>",
             "starts_at":"2030-12-07T10:00:00.000000+00:00","format":"online","city":""},
            {"id":"6"*32,"title":"Обсуждение путешествия и очень длинного маршрута по городу",
             "starts_at":"2030-12-08T10:00:00.000000+00:00","format":"offline","city":"Екатеринбург"},
            {"id":"7"*32,"title":"Четвёртая встреча за пределами сводки",
             "starts_at":"2030-12-09T10:00:00.000000+00:00","format":"online","city":""},
        ],"has_more":True,"has_unavailable":True},
    }))
    page.reload()
    activity = page.locator("[data-today-activity-content]")
    expect(activity).to_contain_text("Непрочитанные ответы")
    expect(activity.get_by_role("link",name="Ответ на ваш вопрос")).to_have_attribute("href","/community/feed?thread="+root_id)
    expect(activity.get_by_role("link",name="Ваш полезный совет")).to_have_attribute("href","/community/questions?question="+root_id)
    expect(activity.get_by_role("link",name="Интересная поездка")).to_have_attribute("href","/community/feed?group=travel&thread="+root_id)
    expect(page.locator("a[href='/academy?view=active']")).to_be_visible()
    meetings = activity.locator("[data-today-meetings]")
    expect(meetings.get_by_role("heading",name="Ваши ближайшие встречи")).to_be_visible()
    expect(meetings.locator("li")).to_have_count(3)
    expect(meetings).to_contain_text("Прогулка по вечерней Москве")
    expect(meetings).to_contain_text("Книжный клуб <img src=x onerror=alert(1)>")
    expect(meetings.locator("img")).to_have_count(0)
    expect(meetings).not_to_contain_text("Четвёртая встреча за пределами сводки")
    expect(meetings.locator("time").first).to_have_attribute(
        "datetime", "2030-12-05T21:15:00.000000+00:00"
    )
    # The browser is deliberately outside Moscow. 21:15 UTC is 00:15 the next
    # day in Moscow, not 13:15 in the configured Los Angeles browser timezone.
    expect(meetings.locator("time").first).to_contain_text("00:15")
    expect(meetings.locator("time").first).to_contain_text("6 декабря 2030")
    expect(meetings).to_contain_text(re.compile("мск", re.IGNORECASE))
    expect(meetings).to_contain_text("Онлайн")
    expect(meetings).to_contain_text("Москва")
    expect(meetings).to_contain_text("отменённые или недоступные")
    meetings_link = meetings.get_by_role("link",name="Мои записи на встречи")
    expect(meetings_link).to_have_attribute("href","/community/meetings?view=joined")
    page.locator("[data-today-activity-refresh]").focus()
    for _ in range(12):
        page.keyboard.press("Tab")
        if meetings_link.evaluate("element => element === document.activeElement"):
            break
    expect(meetings_link).to_be_focused()
    page.set_viewport_size({"width":320,"height":844})
    page.locator("#reading-mode-toggle").click()
    assert meetings.evaluate("element => element.scrollWidth <= element.clientWidth + 3"), \
        "Personal meeting summary must reflow at 320px with large text"
    assert meetings_link.bounding_box()["height"] >= 44
    page.locator("#reading-mode-toggle").click()
    page.set_viewport_size({"width":390,"height":844})
    page.unroute("**/api/community/today/activity")
    page.route("**/api/community/today/activity",lambda route:route.fulfill(status=503,json={"detail":"Тестовый сбой"}))
    page.locator("[data-today-activity-refresh]").click()
    expect(activity).to_contain_text("Не удалось получить обновления")
    expect(activity).not_to_contain_text("Ваш полезный совет")
    expect(activity).not_to_contain_text("Прогулка по вечерней Москве")
    expect(meetings).to_have_count(0)
    page.unroute("**/api/community/today/activity")
    page.route("**/api/community/today/activity",lambda route:route.fulfill(json={
        "recent_days":7,
        "replies":{"entries":[],"has_more":False},
        "thanks":{"entries":[],"has_more":False},
        "groups":{"entries":[],"has_more":False},
        "meetings":{"entries":[],"has_more":False,"has_unavailable":True},
    }))
    page.locator("[data-today-activity-refresh]").click()
    expect(meetings).to_be_visible()
    expect(meetings.locator("li")).to_have_count(0)
    expect(meetings).to_contain_text("отменённые или недоступные")
    expect(meetings_link).to_be_visible()
    expect(activity).not_to_contain_text("Прогулка по вечерней Москве")
    page.unroute("**/api/community/today/activity")
    page.route("**/api/community/today/activity",lambda route:route.fulfill(json={
        "recent_days":7,
        "replies":{"entries":[],"has_more":False},
        "thanks":{"entries":[],"has_more":False},
        "groups":{"entries":[],"has_more":False},
        "meetings":{"entries":[],"has_more":False,"has_unavailable":False},
    }))
    page.locator("[data-today-activity-refresh]").click()
    expect(activity).to_contain_text("Пока нет предстоящих записей на встречи")
    expect(meetings).to_have_count(0)
    expect(activity).not_to_contain_text("отменённые или недоступные")
    page.unroute("**/api/community/today/activity")
    # New personal accounts can begin with clubs, with no hiring profile
    # or publication. Same account returns to Today and can open work later.
    assert page.request.post(URL + "/api/logout", headers=HEADERS).status == 200
    page.goto(URL + "/", wait_until="networkidle")
    page.locator("#register-open").click()
    page.locator("#auth-start").select_option("communication")
    page.locator("#auth-name").fill("Учебный участник")
    page.locator("#auth-email").fill("club-start@example.invalid")
    page.locator("#auth-password").fill("Synthetic club password 2026!")
    page.locator("#auth-submit").click()
    expect(page).to_have_url(re.compile(r"/community/groups\?view=clubs$"))
    expect(page.locator("#groups-filter")).to_have_value("clubs")
    member = page.request.get(URL + "/api/me").json()["user"]
    assert member["role"] == "candidate" and not member["profile"]["profession"]
    assert not member["profile"]["city"]
    own = page.request.get(URL + "/api/community/profile").json()
    assert own["profile"]["version"] == 0 and not own["public_visible"]
    page.goto(URL + "/#account", wait_until="networkidle")
    expect(page.locator("#today-paths-title")).to_be_visible()
    expect(page.locator(".today-path-grid article")).to_have_count(3)
    expect(page.locator(".overview-stat-grid")).to_be_hidden()
    expect(page.locator(".today-path-grid a[href='/academy']")).to_be_visible()
    expect(page.locator(".today-path-grid a[href='/community/profile']")).to_be_visible()
    page.locator(".today-path-grid button[data-tab='offers']").click()
    expect(page.locator("#dashboard-main")).to_contain_text("Укажите профессию и город")
    assert page.request.get(URL + "/api/me").json()["user"]["id"] == member["id"]
    if browser_errors:
        raise AssertionError("Uncaught browser errors: " + " | ".join(browser_errors))


def main():
    with tempfile.TemporaryDirectory(prefix="stazhno-candidate-overview-") as tmp:
        env = dict(
            os.environ,
            OPYT50_DB_PATH=str(Path(tmp) / "demo.db"),
            OPYT50_PREVIEW_SEED_DEMO="0",
            OPYT50_COOKIE_SECURE="0",
        )
        subprocess.run(
            [sys.executable, "scripts/seed_demo.py", "--db", env["OPYT50_DB_PATH"]],
            cwd=ROOT,
            env=env,
            check=True,
            capture_output=True,
        )
        server_log_path = Path(tmp) / "uvicorn.log"
        server_log = server_log_path.open("w", encoding="utf-8")
        server = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                "8767",
            ],
            cwd=ROOT,
            env=env,
            stdout=server_log,
            stderr=subprocess.STDOUT,
        )
        try:
            for _ in range(80):
                try:
                    with urlopen(URL + "/api/health", timeout=1) as response:
                        if response.status == 200:
                            break
                except Exception:
                    time.sleep(.25)
            else:
                raise RuntimeError("Local server did not become ready")

            seed_readiness_profiles(env["OPYT50_DB_PATH"])
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
                try:
                    context = browser.new_context(
                        viewport={"width": 1280, "height": 820}, locale="ru-RU",
                        timezone_id="America/Los_Angeles",
                    )
                    page = context.new_page()
                    try:
                        run_overview(page)
                    except Exception:
                        page.screenshot(path=str(Path(tmp) / "failure.png"), full_page=True)
                        server_log.flush()
                        print(
                            "Uvicorn server error log:\n"
                            + server_log_path.read_text(encoding="utf-8")[-12000:],
                            file=sys.stderr,
                        )
                        raise
                    finally:
                        context.close()
                finally:
                    browser.close()
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
            finally:
                server_log.close()

    print("Browser candidate overview smoke: desktop, mobile and tab navigation PASSED")


if __name__ == "__main__":
    main()
