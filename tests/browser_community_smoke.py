"""Professional community acceptance on an isolated, fictional local database.

Exercises the rendered desktop/mobile UI and the protected API boundary. No live
accounts, external email, Timeweb data, or existing applications are involved.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.request import urlopen
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[1]
HEADERS = {"X-Requested-With": "OPYT50"}
OUTPUT = Path(os.getenv("STAZHNO_COMMUNITY_REVIEW_DIR", "community-review"))
PROGRAM_COURSE_KEY = str(uuid4())
PROGRAM_TEST_SLUG = "course-" + PROGRAM_COURSE_KEY.replace("-", "")
PROGRAM_FIXTURE = {
    "slug":"test-digital-work", "title":"Учебная программа цифровых навыков",
    "description":"Два опубликованных курса для проверки последовательного обучения.",
    "goal":"Научиться применять цифровые инструменты.",
    "steps":(("ai-basics",1),(PROGRAM_TEST_SLUG,4)),
}


def checked(response, statuses=(200, 201)):
    assert response.status in statuses, f"{response.status}: {response.text()}"
    return response.json()


def profile_payload(name, headline, *, version=0, about="Делюсь практическим опытом."):
    return {
        "expected_version": version,
        "public_name": name,
        "headline": headline,
        "city": "Москва",
        "skills": "Организация работы, наставничество, обучение",
        "about": about,
        "goal": "mentoring",
    }


def api_profile(page, base, admin, name, headline):
    profile = checked(page.request.put(
        base + "/api/community/profile", headers=HEADERS,
        data=profile_payload(name, headline),
    ))["profile"]
    profile = checked(page.request.post(
        base + "/api/community/profile/submit", headers=HEADERS,
        data={"expected_version": profile["version"], "publish_consent": True},
    ))["profile"]
    return checked(admin.request.patch(
        base + "/api/admin/community/profiles/" + profile["public_id"],
        headers=HEADERS,
        data={"expected_version": profile["version"], "decision": "approve", "reason": ""},
    ))["profile"]


def no_overflow(page):
    geometry = page.evaluate("""() => {
      const root = document.documentElement;
      const overflowing = [...document.querySelectorAll('body *')].filter(node => {
        const box = node.getBoundingClientRect();
        return box.width > 0 && (box.left < -2 || box.right > root.clientWidth + 2);
      }).slice(0, 8).map(node => ({tag:node.tagName,id:node.id,className:node.className}));
      return {scrollWidth:root.scrollWidth,clientWidth:root.clientWidth,overflowing};
    }""")
    assert geometry["scrollWidth"] <= geometry["clientWidth"] + 2, (
        "Community page must fit the viewport without horizontal scrolling: " + json.dumps(geometry)
    )


def capture(page, filename):
    no_overflow(page)
    page.evaluate("window.scrollTo(0, 0)")
    page.screenshot(path=str(OUTPUT / filename), full_page=True)


def assert_private_values_absent(text):
    for value in (
        "Александр Демонстрационный", "Наталья Демонстрационная",
        "kladovshik@demo.example", "buhgalter@demo.example",
        "+70000000001", "+70000000002", "password_hash", "salary_min",
    ):
        assert value not in text, f"Private account/resume value leaked: {value}"


def exercise_task_interest_flow(candidate, employer, admin, base, task_id, errors):
    """Use a separate fictional participant so the existing circle stays unchanged."""
    published = api_profile(candidate, base, admin, "Татьяна Проекты", "Эксперт по развитию продаж")
    owner = employer.context.new_page()
    owner.on("pageerror", lambda error: errors.append(str(error)))
    original_viewport = candidate.viewport_size
    candidate_reading = owner_reading = False
    try:
        candidate.bring_to_front()
        candidate.goto(base + "/community/task-catalog?task=" + task_id, wait_until="networkidle")
        candidate_reading = candidate.locator("#market-reading-mode").get_attribute("aria-pressed") == "true"
        if not candidate_reading:
            candidate.locator("#market-reading-mode").click()
        candidate.set_viewport_size({"width": 320, "height": 740})
        task = candidate.locator(f'[data-market-task="{task_id}"]')
        task.locator("[data-open-proposal]").click()
        proposal = task.locator(".task-interest-form")
        note = "Помогу подготовить план изменений. <svg onload=window.taskInterestXss=1>"
        proposal.locator('[name="note"]').fill(note)
        expect(proposal.locator('[name="discussion_consent"]')).not_to_be_checked()
        proposal.locator('[type="submit"]').click()
        expect(candidate.locator("#market-status")).to_contain_text("Подтвердите передачу предложения")
        proposal.locator('[name="discussion_consent"]').check()
        capture(candidate, "task-interest-proposal-320-large.png")

        # A failed request keeps the note and consent for this account; the
        # browser must not retry the uncertain POST on its own.
        interest_url = base + "/api/community/task-catalog/" + task_id + "/interest"
        def fail_proposal(route):
            route.abort("failed")
        candidate.route(interest_url, fail_proposal)
        proposal.locator('[type="submit"]').click()
        expect(candidate.locator("#market-status")).to_contain_text("Нет подтверждения от сервера")
        expect(proposal.locator('[name="note"]')).to_have_value(note)
        expect(proposal.locator('[name="discussion_consent"]')).to_be_checked()
        candidate.unroute(interest_url, fail_proposal)
        writes = []
        candidate.on("request", lambda request: writes.append(request)
                     if request.url == interest_url and request.method == "POST" else None)
        with candidate.expect_response(lambda response: response.url == interest_url and response.request.method == "POST") as proposed:
            proposal.locator('[type="submit"]').evaluate("button => { button.click(); button.click(); }")
        interest = checked(proposed.value)["interest"]
        assert interest["status"] == "pending" and interest["can_message"] is False
        expect(task).to_contain_text("Ожидает решения компании")
        assert len(writes) == 1, "A double click must create only one task proposal"
        assert_private_values_absent(proposed.value.text())
        assert candidate.evaluate("window.taskInterestXss || 0") == 0

        candidate.goto(base + "/community/task-interests", wait_until="networkidle")
        own = candidate.locator(f'[data-interest-id="{interest["id"]}"]')
        expect(own).to_contain_text(note)
        expect(own).to_contain_text("Следующий шаг — решение компании")
        expect(own.locator('a[href*="?thread="]')).to_have_count(0)
        capture(candidate, "task-interest-pending-320-large.png")

        owner.bring_to_front()
        owner.goto(base + "/community/task-interests", wait_until="networkidle")
        owner_reading = owner.locator("#market-reading-mode").get_attribute("aria-pressed") == "true"
        if not owner_reading:
            owner.locator("#market-reading-mode").click()
        owner.set_viewport_size({"width": 320, "height": 740})
        incoming = owner.locator(f'[data-interest-id="{interest["id"]}"]')
        expect(incoming).to_contain_text("Татьяна Проекты")
        expect(incoming).to_contain_text(note)
        assert owner.evaluate("window.taskInterestXss || 0") == 0
        incoming.locator('button[value="accept"]').click()
        expect(owner.locator("#market-status")).to_contain_text("Подтвердите готовность")
        incoming.locator('[name="discussion_consent"]').check()
        capture(owner, "task-interest-employer-consent-320-large.png")
        with owner.expect_response(lambda response: response.url.endswith(interest["id"] + "/respond") and response.request.method == "POST") as accepted:
            incoming.locator('button[value="accept"]').click()
        accepted_interest = checked(accepted.value)["interest"]
        connection_id = accepted_interest["connection_id"]
        assert accepted_interest["status"] == "accepted" and accepted_interest["can_message"] is True
        assert connection_id
        thread_href = "/community/connections?thread=" + connection_id
        expect(incoming.locator('a[href*="?thread="]')).to_have_attribute("href", thread_href)
        incoming.locator('a[href*="?thread="]').click()
        expect(owner.locator("#community-message-form")).to_be_visible()

        candidate.bring_to_front()
        candidate.reload(wait_until="networkidle")
        expect(own).to_contain_text("Взаимный интерес")
        expect(own.locator('a[href*="?thread="]')).to_have_attribute("href", thread_href)
        capture(candidate, "task-interest-accepted-320-large.png")
        candidate.once("dialog", lambda dialog: dialog.accept())
        with candidate.expect_response(lambda response: response.url.endswith(interest["id"] + "/cancel") and response.request.method == "POST") as cancelled:
            own.locator("[data-cancel-interest]").click()
        assert checked(cancelled.value)["interest"]["status"] == "cancelled"
        expect(own).to_contain_text("Предложение отозвано")
        expect(own.locator("[data-cancel-interest]")).to_have_count(0)
        expect(own.locator('a[href*="?thread="]')).to_have_count(0)
        connection = checked(candidate.request.get(base + "/api/community/connections/" + connection_id))["connection"]
        assert connection["status"] == "accepted", "Withdrawing a proposal must preserve separately agreed conversations"

        # Withdraw the temporary profile. Own notes remain readable, while the
        # employer's history must redact the now unavailable participant.
        checked(candidate.request.delete(base + "/api/community/profile/publication", headers=HEADERS,
                                         data={"expected_version": published["version"]}))
        candidate.reload(wait_until="networkidle")
        expect(own).to_contain_text("Задача сейчас недоступна")
        expect(own).to_contain_text(note)
        owner.bring_to_front()
        owner.goto(base + "/community/task-interests", wait_until="networkidle")
        expect(incoming).to_contain_text("Участник недоступен")
        expect(incoming).not_to_contain_text(note)
        expect(incoming).not_to_contain_text("Татьяна Проекты")
        expect(incoming.locator('a[href^="/people/"]')).to_have_count(0)
        capture(owner, "task-interest-unavailable-320-large.png")
    finally:
        # Restore preferences in the shared contexts for the remaining smoke.
        if candidate.locator("#market-reading-mode").count():
            if (candidate.locator("#market-reading-mode").get_attribute("aria-pressed") == "true") != candidate_reading:
                candidate.locator("#market-reading-mode").click()
        if original_viewport:
            candidate.set_viewport_size(original_viewport)
        if owner.locator("#market-reading-mode").count():
            if (owner.locator("#market-reading-mode").get_attribute("aria-pressed") == "true") != owner_reading:
                owner.locator("#market-reading-mode").click()
        owner.close()


def run_browser(browser, base, database, password):
    errors = []
    contexts = []

    def page_for(email=None):
        context = browser.new_context(viewport={"width": 1366, "height": 900}, locale="ru-RU")
        contexts.append(context)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        if email:
            checked(page.request.post(
                base + "/api/login", headers=HEADERS,
                data={"email": email, "password": password},
            ))
        return page

    visitor = page_for()
    anna = page_for("kladovshik@demo.example")
    boris = page_for("buhgalter@demo.example")
    outsider = page_for("inzhen@demo.example")
    employer = page_for("company@demo.example")
    admin = page_for("admin@demo.example")
    try:
        # Isolated private employer draft UI; no publication or candidate data.
        task_page = employer.context.new_page()
        try:
            task_page.goto(base + "/community/employer-tasks", wait_until="networkidle")
            expect(task_page.locator("#task-new")).to_be_visible()
            task_page.locator("#task-new").click()
            form = task_page.locator("#task-form")
            form.locator('[name="title"]').fill("Настроить складской учёт")
            # A long unbroken skill must wrap in cards at narrow widths.
            form.locator('[name="skills"]').fill("Логистика и учёт " + "Компетенция" * 16)
            form.locator('[name="problem"]').fill("Нужно описать действующие складские процессы.")
            form.locator('[name="expected_result"]').fill("Подготовить понятный план изменений.")
            form.locator('[name="meeting_format"]').select_option("online")
            form.locator('[name="commitment"]').select_option("one_off")
            form.locator('[type="submit"]').click()
            expect(task_page.locator("#task-list")).to_contain_text("Настроить складской учёт")
            task_page.reload(wait_until="networkidle")
            card = task_page.locator("#task-list [data-task-id]")
            expect(card).to_have_count(1)
            card.locator('[data-action="edit"]').click()
            expect(task_page.locator('[name="title"]')).to_have_value("Настроить складской учёт")
            task_page.locator('[name="title"]').fill("Улучшить складской учёт")
            task_page.locator('#task-form [type="submit"]').click()
            expect(card).to_contain_text("Улучшить складской учёт")
            task_page.set_viewport_size({"width":390,"height":844})
            capture(task_page, "employer-task-draft-mobile.png")
            card.locator('[data-action="archive"]').click()
            expect(card).to_contain_text("В архиве")
            card.locator('[data-action="restore"]').click()
            expect(card).to_contain_text("Черновик")
            assert visitor.request.get(base + "/api/community/employer-tasks").status == 401
            assert anna.request.get(base + "/api/community/employer-tasks").status == 403
            public_shell = checked(visitor.request.get(base + "/api/community/people"))
            assert "Улучшить складской учёт" not in str(public_shell)
            # The old owner authorized a GET, but the shared session changes
            # before its response is delivered. No focus/pagehide event is
            # needed to reject the already received private payload.
            switch_probe = page_for("company@demo.example")
            try:
                switch_probe.goto(base + "/community/employer-tasks", wait_until="networkidle")
                expect(switch_probe.locator("#task-list")).to_contain_text("Улучшить складской учёт")
                def switch_during_read(route):
                    response = route.fetch()
                    assert "Улучшить складской" in response.json()["tasks"][0]["title"]
                    checked(switch_probe.request.post(
                        base + "/api/login", headers=HEADERS,
                        data={"email":"buhgalter@demo.example","password":password},
                    ))
                    route.fulfill(response=response)
                switch_probe.route("**/api/community/employer-tasks", switch_during_read)
                switch_probe.locator("#task-refresh").click()
                expect(switch_probe.locator("#task-status")).to_contain_text("Аккаунт изменился")
                expect(switch_probe.locator("#task-workspace")).to_be_hidden()
                expect(switch_probe.locator("#task-workspace")).to_be_empty()
                switch_probe.unroute("**/api/community/employer-tasks", switch_during_read)
                switch_probe.locator("#task-retry").click()
                expect(switch_probe.locator("#task-status")).to_contain_text("Раздел доступен работодателям")
            finally:
                switch_probe.close()
        finally:
            task_page.close()
        login_probe = page_for()
        login_probe.goto(base + "/community/connections", wait_until="networkidle")
        login_form = login_probe.locator("#community-login-form")
        expect(login_form).to_be_visible()
        login_form.locator('[name="email"]').fill("manager@demo.example")
        login_form.locator('[name="password"]').fill(password)
        login_form.locator('[type="submit"]').click()
        expect(login_probe.locator("#community-connections-list")).to_be_visible()
        with sqlite3.connect(database) as db:
            initial_notices = db.execute("SELECT COUNT(*) FROM email_outbox").fetchone()[0]
        catalog_security_notices = 0
        session_security_notices = 0

        # Existing resumes must never automatically become discoverable people.
        assert checked(visitor.request.get(base + "/api/community/people"))["total"] == 0
        visitor.goto(base + "/community", wait_until="networkidle")
        expect(visitor.locator("#community-people")).to_be_visible()
        capture(visitor, "community-empty-desktop.png")

        anna.goto(base + "/community/profile", wait_until="networkidle")
        form = anna.locator("#professional-profile-form")
        expect(form).to_be_visible()
        assert form.locator('[name="public_name"]').input_value() == ""
        payload = profile_payload("Анна «Опыт»", "Наставник складской команды")
        for field in ("public_name", "headline", "city", "skills", "about"):
            form.locator(f'[name="{field}"]').fill(payload[field])
        form.locator('[name="goal"]').select_option(payload["goal"])
        with anna.expect_response(lambda r: r.url.endswith("/api/community/profile") and r.request.method == "PUT") as saved:
            anna.locator("#save-professional-profile").click()
        profile = checked(saved.value)["profile"]
        assert profile["status"] == "draft"
        person_id = profile["public_id"]
        assert visitor.request.get(base + "/api/community/people/" + person_id).status == 404
        expect(anna.locator("#publish-consent")).not_to_be_checked()
        refused = anna.request.post(
            base + "/api/community/profile/submit", headers=HEADERS,
            data={"expected_version": profile["version"], "publish_consent": False},
        )
        assert refused.status in (400, 422)

        # A failed save preserves input, and a double-click cannot submit twice.
        about = "Обучаю коллег работе со складом. <svg onload=window.communityXss=1>"
        form.locator('[name="about"]').fill(about)
        anna.context.set_offline(True)
        anna.locator("#save-professional-profile").click()
        expect(anna.locator("#save-professional-profile")).to_be_enabled()
        expect(form.locator('[name="about"]')).to_have_value(about)
        anna.context.set_offline(False)
        writes = []
        anna.on("request", lambda r: writes.append(r) if r.url.endswith("/api/community/profile") and r.method == "PUT" else None)
        with anna.expect_response(lambda r: r.url.endswith("/api/community/profile") and r.request.method == "PUT") as retried:
            anna.locator("#save-professional-profile").evaluate("button => { button.click(); button.click(); }")
        profile = checked(retried.value)["profile"]
        assert len(writes) == 1, "A double click must send one profile save"
        assert profile["about"] == about
        assert anna.evaluate("window.communityXss || 0") == 0
        capture(anna, "community-profile-desktop.png")
        anna.set_viewport_size({"width": 390, "height": 844})
        anna.locator("#reading-mode-toggle").click()
        expect(anna.locator("body")).to_have_class(re.compile(r".*comfortable-view.*"))
        capture(anna, "community-profile-mobile-large.png")
        anna.locator("#reading-mode-toggle").click()

        anna.locator("#publish-consent").check()
        with anna.expect_response(lambda r: r.url.endswith("/profile/submit") and r.request.method == "POST") as submitted:
            anna.locator("#submit-profile-review").click()
        pending = checked(submitted.value)["profile"]
        assert pending["status"] == "pending"
        assert visitor.request.get(base + "/api/community/people/" + person_id).status == 404
        admin.goto(base + "/community/moderation", wait_until="networkidle")
        candidate = admin.locator(f'#moderation-list [data-profile-id="{person_id}"]')
        expect(candidate).to_be_visible()
        capture(admin, "community-moderation-pending-desktop.png")
        candidate.locator('[data-action="approve-profile"]').click()
        with admin.expect_response(lambda r: r.url.endswith("/profiles/" + person_id) and r.request.method == "PATCH") as approved:
            admin.locator("#confirm-community-action").click()
        published = checked(approved.value)["profile"]
        assert published["status"] == "published"

        # Review a synthetic employer task through the real owner/moderator
        # UI, then verify catalogue filtering and immediate withdrawal.
        owner_tasks = employer.context.new_page()
        review_tasks = admin.context.new_page()
        catalog_tasks = anna.context.new_page()
        try:
            catalog_actor = checked(anna.request.get(base + "/api/me"))["user"]["id"]
            catalog_headers = {"X-Community-Actor": str(catalog_actor)}
            owner_tasks.bring_to_front()
            owner_tasks.goto(base + "/community/employer-tasks",wait_until="networkidle")
            owner_card=owner_tasks.locator("#task-list [data-task-id]").filter(has_text="Улучшить складской учёт")
            expect(owner_card).to_have_count(1)
            task_id=owner_card.get_attribute("data-task-id")
            assert checked(anna.request.get(base+"/api/community/task-catalog", headers=catalog_headers))["tasks"] == []
            owner_tasks.once("dialog",lambda dialog: dialog.accept())
            owner_card.locator('[data-action="submit-review"]').click()
            expect(owner_card).to_contain_text("На проверке")
            assert checked(anna.request.get(base+"/api/community/task-catalog", headers=catalog_headers))["tasks"] == []
            review_tasks.bring_to_front()
            review_tasks.goto(base+"/community/employer-task-reviews",wait_until="networkidle")
            review_card=review_tasks.locator(f'[data-market-task="{task_id}"]')
            expect(review_card).to_contain_text("Улучшить складской учёт")
            review_tasks.once("dialog",lambda dialog: dialog.accept())
            review_card.locator('button[value="approve"]').click()
            expect(review_card).to_have_count(0)
            catalog_tasks.bring_to_front()
            catalog_tasks.goto(base+"/community/task-catalog",wait_until="networkidle")
            catalog_card=catalog_tasks.locator(f'[data-market-task="{task_id}"]')
            expect(catalog_card).to_contain_text("Улучшить складской учёт")
            # Editing a search must survive revalidation without silently
            # applying the new draft values or retaining private cards hidden.
            catalog_tasks.locator("#market-q").fill("Несуществующая компетенция")
            catalog_tasks.locator("#market-city").fill("Тула")
            catalog_tasks.locator("#market-format").select_option("online")
            catalog_tasks.locator("#market-term").select_option("one_off")
            catalog_tasks.evaluate("window.dispatchEvent(new Event('blur'))")
            with catalog_tasks.expect_response(lambda r: r.url.startswith(base+"/api/community/task-catalog?") and r.request.method == "GET") as refreshed:
                catalog_tasks.evaluate("window.dispatchEvent(new Event('focus'))")
            checked(refreshed.value)
            expect(catalog_tasks.locator("#market-list")).to_have_attribute("aria-busy", "false")
            expect(catalog_tasks.locator("#market-q")).to_have_value("Несуществующая компетенция")
            expect(catalog_tasks.locator("#market-city")).to_have_value("Тула")
            expect(catalog_card).to_be_visible()
            # Simulate the visibility event deterministically: a background
            # tab clears private DOM, then restores this account's input only.
            catalog_tasks.evaluate("""() => {
                Object.defineProperty(document, 'hidden', {configurable:true, value:true});
                document.dispatchEvent(new Event('visibilitychange'));
            }""")
            expect(catalog_tasks.locator("#market-list")).to_be_empty()
            expect(catalog_tasks.locator("#market-controls")).to_be_empty()
            with catalog_tasks.expect_response(lambda r: r.url.startswith(base+"/api/community/task-catalog?") and r.request.method == "GET") as returned:
                catalog_tasks.evaluate("""() => {
                    delete document.hidden;
                    document.dispatchEvent(new Event('visibilitychange'));
                }""")
            checked(returned.value)
            expect(catalog_tasks.locator("#market-list")).to_have_attribute("aria-busy", "false")
            expect(catalog_tasks.locator("#market-q")).to_have_value("Несуществующая компетенция")
            expect(catalog_tasks.locator("#market-city")).to_have_value("Тула")
            expect(catalog_tasks.locator("#market-format")).to_have_value("online")
            expect(catalog_tasks.locator("#market-term")).to_have_value("one_off")
            expect(catalog_card).to_be_visible()
            catalog_tasks.locator("#market-city").fill("")
            catalog_tasks.locator("#market-q").press("Enter")
            expect(catalog_tasks.locator("#market-list")).to_contain_text("По этим условиям задач пока нет.")
            expect(catalog_tasks.locator("#market-q")).to_have_value("Несуществующая компетенция")
            catalog_tasks.locator("#market-q").fill("ЛОГИСТИКА")
            catalog_tasks.locator("#market-q").press("Enter")
            expect(catalog_card).to_be_visible()
            catalog_tasks.set_viewport_size({"width":390,"height":844})
            capture(catalog_tasks,"employer-task-catalog-mobile.png")
            large_text_before = catalog_tasks.locator("#market-reading-mode").get_attribute("aria-pressed") == "true"
            if not large_text_before:
                catalog_tasks.locator("#market-reading-mode").click()
            expect(catalog_tasks.locator("body")).to_have_class(re.compile(r".*comfortable-view.*"))
            catalog_tasks.set_viewport_size({"width":320,"height":740})
            # Exercise the longest visible select label without applying it.
            catalog_tasks.locator("#market-term").select_option("flexible")
            capture(catalog_tasks,"employer-task-catalog-320-large.png")
            for selector in ("#market-q", "#market-city", "#market-format", "#market-term", '#market-filter [type="submit"]'):
                control = catalog_tasks.locator(selector)
                control.scroll_into_view_if_needed()
                expect(control).to_be_visible()
                expect(control).to_be_enabled()
                box = control.bounding_box()
                assert box and box["x"] >= 0 and box["x"] + box["width"] <= 322, "Catalogue controls must fit a 320 CSS px viewport"
                assert box["height"] >= 44, "Catalogue controls need a usable touch target"
            catalog_tasks.locator("#market-term").select_option("one_off")
            catalog_tasks.locator("#market-q").focus()
            for selector in ("#market-city", "#market-format", "#market-term", '#market-filter [type="submit"]'):
                catalog_tasks.keyboard.press("Tab")
                expect(catalog_tasks.locator(selector)).to_be_focused()
            catalog_tasks.keyboard.press("Enter")
            expect(catalog_card).to_be_visible()
            if not large_text_before:
                catalog_tasks.locator("#market-reading-mode").click()
            catalog_tasks.set_viewport_size({"width":390,"height":844})
            # A different candidate in the same cookie jar must not inherit
            # a previous account's cards or applied/draft search values.
            with sqlite3.connect(database) as db:
                assert db.execute("SELECT COUNT(*) FROM email_outbox").fetchone()[0] == initial_notices
                before_catalog_switch = db.execute("SELECT COALESCE(MAX(id),0) FROM email_outbox").fetchone()[0]
            try:
                checked(catalog_tasks.request.post(base + "/api/login", headers=HEADERS,
                        data={"email":"inzhen@demo.example", "password":password}))
                with catalog_tasks.expect_response(lambda r: r.url.startswith(base+"/api/community/task-catalog?") and r.request.method == "GET") as switched:
                    catalog_tasks.evaluate("window.dispatchEvent(new Event('focus'))")
                assert switched.value.status == 403
                expect(catalog_tasks.locator("#market-list")).to_have_attribute("aria-busy", "false")
                expect(catalog_tasks.locator("[data-market-task]")).to_have_count(0)
                expect(catalog_tasks.locator("body")).not_to_contain_text("Улучшить складской учёт")
            finally:
                checked(catalog_tasks.request.post(base + "/api/login", headers=HEADERS,
                        data={"email":"kladovshik@demo.example", "password":password}))
            with sqlite3.connect(database) as db:
                catalog_notices = db.execute(
                    "SELECT event,to_email FROM email_outbox WHERE id>? ORDER BY id",
                    (before_catalog_switch,),
                ).fetchall()
                # The engineer's account has not used this browser's device
                # cookie before; the original account has. Only the former
                # login may enqueue an alert, and no feature mail is allowed.
                assert catalog_notices == [("new_device_login", "inzhen@demo.example")], catalog_notices
                catalog_security_notices = len(catalog_notices)
            with catalog_tasks.expect_response(lambda r: r.url.startswith(base+"/api/community/task-catalog?") and r.request.method == "GET") as restored:
                catalog_tasks.evaluate("window.dispatchEvent(new Event('focus'))")
            checked(restored.value)
            expect(catalog_tasks.locator("#market-list")).to_have_attribute("aria-busy", "false")
            for selector in ("#market-q", "#market-city", "#market-format", "#market-term"):
                expect(catalog_tasks.locator(selector)).to_have_value("")
            expect(catalog_card).to_be_visible()
            exercise_task_interest_flow(login_probe, employer, admin, base, task_id, errors)
            owner_tasks.bring_to_front()
            owner_tasks.reload(wait_until="networkidle")
            expect(owner_card).to_contain_text("В каталоге")
            owner_tasks.once("dialog",lambda dialog: dialog.accept())
            owner_card.locator('[data-action="withdraw-review"]').click()
            expect(owner_card).to_contain_text("Отозвано")
            catalog_tasks.bring_to_front()
            catalog_tasks.reload(wait_until="networkidle")
            expect(catalog_card).to_have_count(0)
            assert visitor.request.get(base+"/api/community/task-catalog").status == 401
        finally:
            catalog_tasks.close()
            review_tasks.close()
            owner_tasks.close()

        public_response = visitor.request.get(base + "/people/" + person_id)
        assert public_response.status == 200, public_response.text()
        assert "no-store" in public_response.headers.get("cache-control", "")
        assert_private_values_absent(public_response.text())
        public_api = visitor.request.get(base + "/api/community/people/" + person_id)
        assert_private_values_absent(public_api.text())
        visitor.goto(base + "/people/" + person_id, wait_until="networkidle")
        assert visitor.evaluate("window.communityXss || 0") == 0
        expect(visitor.locator(".person-facts dt")).to_have_text(["Город", "Цель знакомства"])
        expect(visitor.locator(".person-skills")).to_contain_text("Организация работы")
        assert_private_values_absent(visitor.locator("body").inner_text())
        capture(visitor, "community-person-desktop.png")
        visitor.locator("#reading-mode-toggle").click()
        for width in (390, 320):
            visitor.set_viewport_size({"width": width, "height": 844})
            expect(visitor.locator("#reading-mode-toggle")).to_have_attribute("aria-pressed", "true")
            assert visitor.evaluate("""() => {
              const facts = document.querySelector('.person-facts').getBoundingClientRect();
              const skills = document.querySelector('.person-skills').getBoundingClientRect();
              const next = document.querySelector('#person-next-step').getBoundingClientRect();
              const story = document.querySelector('.person-story').getBoundingClientRect();
              return facts.bottom <= next.top + 2 && skills.bottom <= next.top + 2
                && next.bottom <= story.top + 2;
            }"""), "Mobile profile should explain facts and interests before the request, then show the detailed story"
            capture(visitor, f"community-person-{width}-large.png")
        visitor.locator("#reading-mode-toggle").click()
        visitor.set_viewport_size({"width": 390, "height": 844})

        # Portfolio drafts are independently consented and moderated.
        anna.goto(base + "/community/portfolio", wait_until="networkidle")
        anna.locator("#portfolio-add").click()
        editor = anna.locator("#portfolio-form")
        editor.locator('[name="kind"]').select_option("project")
        editor.locator('[name="title"]').fill("Внедрение складского учёта")
        editor.locator('[name="period"]').fill("2020–2024")
        editor.locator('[name="contribution"]').fill("Обучила коллег. <img src=x onerror=window.portfolioXss=1>")
        editor.locator('[name="result"]').fill("Снизили количество ошибок.")
        anna.context.set_offline(True)
        editor.locator('[type="submit"]').click()
        expect(editor.locator(".form-error")).to_be_visible()
        expect(editor.locator('[name="title"]')).to_have_value("Внедрение складского учёта")
        anna.context.set_offline(False)
        with anna.expect_response(lambda r: r.url.endswith("/api/community/portfolio") and r.request.method == "POST") as portfolio_saved:
            editor.locator('[type="submit"]').click()
        portfolio = checked(portfolio_saved.value)["entry"]
        portfolio_id = portfolio["id"]
        card = anna.locator(f'#portfolio-list [data-portfolio-id="{portfolio_id}"]')
        expect(card).to_contain_text("Черновик")
        assert checked(visitor.request.get(base + "/api/community/people/" + person_id + "/portfolio"))["entries"] == []
        card.locator('[data-action="submit-portfolio"]').click()
        consent = anna.locator("#portfolio-submit-form")
        consent.locator('[name="publish_consent"]').check()
        with anna.expect_response(lambda r: r.url.endswith("/portfolio/" + portfolio_id + "/submit")) as portfolio_submitted:
            consent.locator('[type="submit"]').click()
        assert checked(portfolio_submitted.value)["entry"]["status"] == "pending"
        expect(card).to_contain_text("На проверке")
        capture(anna, "community-portfolio-owner-mobile.png")
        admin.goto(base + "/community/portfolio", wait_until="networkidle")
        admin.locator(f'#portfolio-review-list [data-portfolio-id="{portfolio_id}"] [data-action="approve-portfolio"]').click()
        with admin.expect_response(lambda r: r.url.endswith("/api/admin/community/portfolio/" + portfolio_id) and r.request.method == "PATCH") as portfolio_approved:
            admin.locator('#portfolio-review-form [type="submit"]').click()
        assert checked(portfolio_approved.value)["entry"]["status"] == "published"
        visitor.goto(base + "/people/" + person_id, wait_until="networkidle")
        expect(visitor.locator(f'.person-portfolio [data-portfolio-id="{portfolio_id}"]')).to_contain_text("Внедрение складского учёта")
        assert visitor.evaluate("window.portfolioXss || 0") == 0
        visitor.locator("#share-person").click()
        expect(visitor.locator("#share-profile-url")).to_have_value(base + "/people/" + person_id)
        visitor.keyboard.press("Escape")
        capture(visitor, "community-public-portfolio-mobile.png")
        anna.reload(wait_until="networkidle")
        card.locator('[data-action="edit-portfolio"]').click()
        editor.locator('[name="result"]').fill("Уточнённый результат работы.")
        with anna.expect_response(lambda r: r.url.endswith("/api/community/portfolio/" + portfolio_id) and r.request.method == "PUT") as portfolio_edited:
            editor.locator('[type="submit"]').click()
        assert checked(portfolio_edited.value)["entry"]["status"] == "draft"
        assert checked(visitor.request.get(base + "/api/community/people/" + person_id + "/portfolio"))["entries"] == []
        assert visitor.request.get(base + "/people/" + person_id).status == 200

        boris_profile = api_profile(boris, base, admin, "Борис Проекты", "Координатор проектов")
        outsider_profile = api_profile(outsider, base, admin, "Виктор Мастер", "Мастер производственного обучения")
        # Curated groups: private membership, scoped moderation and safe exit.
        anna.set_viewport_size({"width": 390, "height": 844})
        anna.goto(base + "/community/groups", wait_until="networkidle")
        group_card = anna.locator('[data-group-slug="engineering"]')
        expect(group_card).to_contain_text("Инженерия и производство")
        with anna.expect_response(lambda r: r.url.endswith("/groups/engineering/membership") and r.request.method == "PUT") as group_joined:
            group_card.locator('[data-action="join-group"]').click()
        assert checked(group_joined.value)["group"]["joined"] is True
        expect(group_card).to_contain_text("Вы участник")
        anna.locator("#groups-filter").select_option("mine")
        expect(anna.locator("#groups-list [data-group-slug]")).to_have_count(1)
        capture(anna, "community-groups-mobile.png")
        group_card.locator('a[href*="group=engineering"]').click()
        group_form = anna.locator("#feed-compose-form")
        expect(group_form).to_be_visible()
        group_form.locator('[name="title"]').fill("Технический обмен опытом")
        group_form.locator('[name="body"]').fill("Практические вопросы организации производства")
        group_form.locator('[name="publish_consent"]').check()
        with anna.expect_response(lambda r: r.url.endswith("/api/community/feed") and r.request.method == "POST") as group_sent:
            group_form.locator('[type="submit"]').click()
        group_entry = checked(group_sent.value)["entry"]
        group_id = group_entry["id"]
        assert group_entry["group_slug"] == "engineering"
        assert checked(boris.request.get(base + "/api/community/feed?group_slug=engineering"))["entries"] == []
        admin.goto(base + "/community/feed", wait_until="networkidle")
        group_review = admin.locator(f'#feed-review-list [data-feed-id="{group_id}"]')
        expect(group_review).to_contain_text("Инженерия и производство")
        group_review.locator('[data-action="approve-feed"]').click()
        with admin.expect_response(lambda r: r.url.endswith("/api/admin/community/feed/" + group_id) and r.request.method == "PATCH") as group_approved:
            admin.locator('#feed-review-form [type="submit"]').click()
        group_entry = checked(group_approved.value)["entry"]
        boris.goto(base + "/community/feed?group=engineering", wait_until="networkidle")
        expect(boris.locator("#feed-compose-form")).to_have_count(0)
        group_post = boris.locator(f'#feed-list [data-feed-id="{group_id}"]')
        expect(group_post).to_contain_text("Технический обмен опытом")
        group_post.locator('[data-action="open-feed-thread"]').click()
        expect(boris.locator("#feed-discussion")).to_contain_text("вступите в группу")
        expect(boris.locator("#feed-comment-form")).to_have_count(0)
        assert checked(boris.request.get(base + "/api/community/feed?group_slug=sales"))["entries"] == []
        anna.goto(base + "/community/groups", wait_until="networkidle")
        group_card = anna.locator('[data-group-slug="engineering"]')
        with anna.expect_response(lambda r: r.url.endswith("/groups/engineering/membership") and r.request.method == "DELETE") as group_left:
            group_card.locator('[data-action="leave-group"]').click()
        assert checked(group_left.value)["group"]["joined"] is False
        assert checked(boris.request.get(base + "/api/community/feed?group_slug=engineering"))["entries"][0]["id"] == group_id
        checked(anna.request.delete(base + "/api/community/feed/" + group_id, headers=HEADERS,
                                    data={"expected_version": group_entry["version"]}))
        assert checked(boris.request.get(base + "/api/community/feed?group_slug=engineering"))["entries"] == []

        # Interest clubs reuse the same membership and moderation workflow.
        anna.bring_to_front()
        anna.set_viewport_size({"width":390,"height":844})
        anna.goto(base+"/community/groups?view=clubs",wait_until="networkidle")
        expect(anna.locator("#groups-filter")).to_have_value("clubs")
        expect(anna.locator("#groups-list [data-group-category='club']")).to_have_count(7)
        expect(anna.locator("#groups-list [data-group-category='professional']")).to_have_count(0)
        travel = anna.locator('[data-group-slug="travel"]')
        expect(travel).to_contain_text("Путешествия и прогулки")
        travel.locator('[data-action="join-group"]').click()
        expect(travel).to_contain_text("Вы участник")
        anna.locator("#groups-filter").select_option("mine")
        expect(travel).to_be_visible()
        travel.locator('a[href*="group=travel"]').click()
        expect(anna.locator("h1")).to_have_text("Обсуждения клуба")
        expect(anna.locator("#club-topic-title")).to_be_visible()
        club_topic = anna.locator("#club-topic-title").inner_text()
        club_form = anna.locator("#feed-compose-form")
        club_form.locator('[name="body"]').fill("Не терять уже введённый текст.")
        anna.locator('[data-action="use-club-topic"]').click()
        expect(club_form.locator('[name="body"]')).to_have_value("Не терять уже введённый текст.")
        expect(club_form.locator('[name="title"]')).to_have_value("")
        club_form.locator('[name="body"]').fill("")
        anna.locator('[data-action="use-club-topic"]').click()
        expect(club_form.locator('[name="kind"]')).to_have_value("question")
        expect(club_form.locator('[name="title"]')).to_have_value(club_topic)
        club_form.locator('[name="body"]').fill("Расскажите о своём опыте.")
        club_form.locator('[name="publish_consent"]').check()
        with anna.expect_response(lambda r:r.url.endswith("/api/community/feed") and r.request.method=="POST") as club_sent:
            club_form.locator('[type="submit"]').click()
        club_entry=checked(club_sent.value)["entry"]
        assert club_entry["status"]=="pending" and club_entry["group_slug"]=="travel"
        assert checked(boris.request.get(base+"/api/community/feed?group_slug=travel"))["entries"]==[]
        approved_club=checked(admin.request.patch(base+"/api/admin/community/feed/"+club_entry["id"],headers=HEADERS,
                  data={"expected_version":club_entry["version"],"decision":"approve"}))["entry"]
        assert checked(boris.request.get(base+"/api/community/feed?group_slug=travel"))["entries"][0]["id"]==club_entry["id"]
        checked(anna.request.delete(base+"/api/community/feed/"+club_entry["id"],headers=HEADERS,
                  data={"expected_version":approved_club["version"]}))
        checked(anna.request.delete(base+"/api/community/groups/travel/membership",headers=HEADERS))
        # Professional feed: an explicit, moderated submission and discussion.
        anna.set_viewport_size({"width": 390, "height": 844})
        anna.goto(base + "/community/feed", wait_until="networkidle")
        composer = anna.locator("#feed-compose-form")
        expect(composer).to_be_visible()
        composer.locator('[name="kind"]').select_option("mentoring")
        composer.locator('[name="title"]').fill("Как передавать опыт")
        feed_body = "Начинаю с учебного плана. <img src=x onerror=window.communityXss=1>"
        composer.locator('[name="body"]').fill(feed_body)
        composer.locator('[name="publish_consent"]').check()
        anna.context.set_offline(True)
        composer.locator('[type="submit"]').click()
        expect(composer.locator(".form-error")).to_be_visible()
        expect(composer.locator('[name="body"]')).to_have_value(feed_body)
        anna.context.set_offline(False)
        with anna.expect_response(lambda r: r.url.endswith("/api/community/feed") and r.request.method == "POST") as feed_sent:
            composer.locator('[type="submit"]').click()
        feed_entry = checked(feed_sent.value)["entry"]
        feed_id = feed_entry["id"]
        expect(anna.locator(f'#feed-mine-list [data-feed-id="{feed_id}"]')).to_contain_text("На проверке")
        assert checked(boris.request.get(base + "/api/community/feed"))["entries"] == []
        admin.goto(base + "/community/feed", wait_until="networkidle")
        admin.locator(f'#feed-review-list [data-feed-id="{feed_id}"] [data-action="approve-feed"]').click()
        with admin.expect_response(lambda r: r.url.endswith("/api/admin/community/feed/" + feed_id) and r.request.method == "PATCH") as feed_approved:
            admin.locator('#feed-review-form [type="submit"]').click()
        assert checked(feed_approved.value)["entry"]["status"] == "published"
        boris.set_viewport_size({"width": 390, "height": 844})
        boris.goto(base + "/community/feed", wait_until="networkidle")
        post = boris.locator(f'#feed-list [data-feed-id="{feed_id}"]')
        expect(post).to_contain_text(feed_body)
        assert boris.evaluate("window.communityXss || 0") == 0
        with boris.expect_response(lambda r: r.url.endswith("/api/community/feed/follows") and r.request.method == "POST") as followed:
            post.locator('[data-action="follow-author"]').click()
        assert checked(followed.value)["following"] is True
        expect(boris.locator("#feed-follows-list")).to_contain_text("Анна")
        boris.locator("#feed-following").select_option("true")
        boris.locator('#feed-filter [type="submit"]').click()
        expect(post.locator('[data-action="unfollow-author"]')).to_be_visible()
        post.locator('[data-action="open-feed-thread"]').click()
        reply_form = boris.locator("#feed-comment-form")
        expect(reply_form).to_be_visible()
        reply_form.locator('[name="body"]').fill("Полезный подход к обучению.")
        reply_form.locator('[name="publish_consent"]').check()
        with boris.expect_response(lambda r: r.url.endswith("/api/community/feed") and r.request.method == "POST") as reply_sent:
            reply_form.locator('[type="submit"]').click()
        reply = checked(reply_sent.value)["entry"]
        expect(boris.locator(f'#feed-mine-list [data-feed-id="{reply["id"]}"]')).to_contain_text("На проверке")
        assert checked(anna.request.get(base + "/api/community/feed/" + feed_id + "/comments"))["entries"] == []
        admin.reload(wait_until="networkidle")
        admin.locator(f'#feed-review-list [data-feed-id="{reply["id"]}"] [data-action="approve-feed"]').click()
        with admin.expect_response(lambda r: r.url.endswith("/api/admin/community/feed/" + reply["id"]) and r.request.method == "PATCH") as reply_approved:
            admin.locator('#feed-review-form [type="submit"]').click()
        assert checked(reply_approved.value)["entry"]["status"] == "published"
        boris.reload(wait_until="networkidle")
        boris.locator(f'#feed-list [data-feed-id="{feed_id}"] [data-action="open-feed-thread"]').click()
        expect(boris.locator("#feed-comments")).to_contain_text("Полезный подход к обучению.")
        anna.reload(wait_until="networkidle")
        expect(anna.locator("#feed-alert-badge")).to_have_text("1")
        expect(anna.locator("#feed-alerts-list")).to_contain_text("Полезный подход к обучению.")
        anna.locator('#feed-alerts-list [data-action="open-feed-thread"]').click()
        expect(anna.locator("#feed-comments")).to_contain_text("Полезный подход к обучению.")
        expect(anna.locator("#feed-alert-badge")).to_have_text("1")
        with anna.expect_response(lambda r: r.url.endswith("/alerts/" + reply["id"] + "/read")) as read_alert:
            anna.locator('#feed-alerts-list [data-action="read-feed-alert"]').click()
        assert checked(read_alert.value)["read"] is True
        expect(anna.locator("#feed-alert-badge")).to_be_hidden()
        capture(anna, "community-feed-notifications-mobile.png")

        anna.locator(f'#feed-comments [data-feed-id="{reply["id"]}"] [data-action="report-feed"]').click()
        anna.locator('#feed-report-form [name="details"]').fill("Проверка обработки жалобы")
        with anna.expect_response(lambda r: r.url.endswith("/" + reply["id"] + "/reports") and r.request.method == "POST") as reported:
            anna.locator('#feed-report-form [type="submit"]').click()
        report_id = checked(reported.value)["report"]["id"]
        admin.reload(wait_until="networkidle")
        report_card = admin.locator(f'[data-feed-report-id="{report_id}"]')
        expect(report_card).to_contain_text("Проверка обработки жалобы")
        report_card.locator('[data-action="dismiss-feed-report"]').click()
        with admin.expect_response(lambda r: r.url.endswith("/reports/" + report_id) and r.request.method == "PATCH") as decided:
            admin.locator('#feed-report-review-form [type="submit"]').click()
        assert checked(decided.value)["report"]["status"] == "dismissed"
        capture(boris, "community-feed-mobile.png")
        # Questions are an alternate view of the same moderated feed, with
        # private, revocable gratitude rather than a public popularity metric.
        anna.bring_to_front()
        anna.goto(base + "/community/questions", wait_until="networkidle")
        expect(anna.locator("h1")).to_have_text("Спросите опытного")
        expect(anna.locator(f'#feed-list [data-feed-id="{feed_id}"]')).to_have_count(0)
        question_form = anna.locator("#feed-compose-form")
        expect(question_form.locator('[name="kind"]')).to_have_value("question")
        question_form.locator('[name="title"]').fill("Как обучать начинающих коллег?")
        question_form.locator('[name="body"]').fill("Поделитесь практическим подходом.")
        question_form.locator('[name="publish_consent"]').check()
        with anna.expect_response(lambda r: r.url.endswith("/api/community/feed") and r.request.method == "POST") as asked:
            question_form.locator('[type="submit"]').click()
        question = checked(asked.value)["entry"]
        assert question["kind"] == "question"
        question_id = question["id"]
        expect(anna.locator(f'#feed-mine-list [data-feed-id="{question_id}"]')).to_contain_text("На проверке")
        assert checked(boris.request.get(base+"/api/community/feed?kind=question"))["entries"] == []
        checked(admin.request.patch(base+"/api/admin/community/feed/"+question_id, headers=HEADERS,
                                    data={"expected_version":question["version"],"decision":"approve"}))
        boris.bring_to_front()
        boris.goto(base+"/community/questions",wait_until="networkidle")
        boris.locator(f'#feed-list [data-feed-id="{question_id}"] [data-action="open-feed-thread"]').click()
        answer_form=boris.locator("#feed-comment-form")
        expect(answer_form).to_be_visible()
        answer_form.locator('[name="body"]').fill("Начните с простого практического задания.")
        answer_form.locator('[name="publish_consent"]').check()
        with boris.expect_response(lambda r: r.url.endswith("/api/community/feed") and r.request.method=="POST") as answered:
            answer_form.locator('[type="submit"]').click()
        answer=checked(answered.value)["entry"]
        answer_id=answer["id"]
        checked(admin.request.patch(base+"/api/admin/community/feed/"+answer_id,headers=HEADERS,
                                    data={"expected_version":answer["version"],"decision":"approve"}))
        anna.bring_to_front()
        anna.goto(base+"/community/questions?question="+question_id,wait_until="networkidle")
        thanks=anna.locator(f'#feed-comments [data-feed-id="{answer_id}"] [data-action="question-thank"]')
        expect(thanks).to_have_attribute("aria-pressed","false")
        thanks.click()
        expect(thanks).to_have_attribute("aria-pressed","true")
        boris.bring_to_front()
        boris.goto(base+"/community/questions",wait_until="networkidle")
        expect(boris.locator("#question-thanks-list")).to_contain_text("Как обучать начинающих коллег?")
        boris.locator("#question-thanks-list [data-action='open-feed-thread']").click()
        expect(boris.locator("#feed-comments")).to_contain_text("Автор вопроса поблагодарил вас")
        anna.bring_to_front()
        anna.goto(base+"/community/questions?question="+question_id,wait_until="networkidle")
        thanks.click()
        expect(thanks).to_have_attribute("aria-pressed","false")
        boris.bring_to_front()
        boris.reload(wait_until="networkidle")
        expect(boris.locator("#question-thanks-list")).not_to_contain_text("Как обучать начинающих коллег?")
        # Clean up this synthetic question so other feed-count regressions stay unchanged.
        question_current=next(item for item in checked(anna.request.get(base+"/api/community/feed/mine"))["entries"] if item["id"]==question_id)
        checked(anna.request.delete(base+"/api/community/feed/"+question_id,headers=HEADERS,
                                    data={"expected_version":question_current["version"]}))
        # Dedicated opportunity pages reuse moderation and show structured filters.
        anna.goto(base + "/community/mentoring", wait_until="networkidle")
        expect(anna.locator("h1")).to_have_text("Наставничество")
        opportunity = anna.locator("#feed-compose-form")
        opportunity.locator('[name="intent"]').select_option("offer")
        opportunity.locator('[name="meeting_format"]').select_option("online")
        opportunity.locator('[name="commitment"]').select_option("regular")
        opportunity.locator('[name="title"]').fill("Обучение учёту на складе")
        opportunity.locator('[name="body"]').fill("Готов помочь коллеге освоить учёт.")
        opportunity.locator('[name="publish_consent"]').check()
        with anna.expect_response(lambda r: r.url.endswith("/api/community/feed") and r.request.method == "POST") as opportunity_sent:
            opportunity.locator('[type="submit"]').click()
        offer = checked(opportunity_sent.value)["entry"]
        offer_id = offer["id"]
        expect(anna.locator(f'#feed-mine-list [data-feed-id="{offer_id}"]')).to_contain_text("На проверке")
        admin.goto(base + "/community/feed", wait_until="networkidle")
        offer_review = admin.locator(f'#feed-review-list [data-feed-id="{offer_id}"]')
        expect(offer_review).to_contain_text("Готов быть наставником")
        offer_review.locator('[data-action="approve-feed"]').click()
        with admin.expect_response(lambda r: r.url.endswith("/api/admin/community/feed/" + offer_id) and r.request.method == "PATCH") as offer_approved:
            admin.locator('#feed-review-form [type="submit"]').click()
        assert checked(offer_approved.value)["entry"]["status"] == "published"
        # Passport exposes the same moderated offers only to signed-in users.
        visitor.goto(base + "/people/" + person_id, wait_until="networkidle")
        expect(visitor.locator("#person-opportunities [data-action='person-opportunities-login']")).to_be_visible()
        expect(visitor.locator("#person-opportunities [data-person-opportunity-id]")).to_have_count(0)
        boris.goto(base + "/people/" + person_id, wait_until="networkidle")
        passport_offer = boris.locator(f'#person-opportunities [data-person-opportunity-id="{offer_id}"]')
        expect(passport_offer).to_contain_text("Обучение учёту на складе")
        expect(passport_offer).to_contain_text("Онлайн")
        passport_offer.locator('[data-action="respond-opportunity"]').click()
        passport_request = boris.locator("#connection-request-form")
        expect(passport_request.locator('[name="purpose"]')).to_have_value("mentoring")
        expect(passport_request.locator('[name="purpose"]')).to_be_disabled()
        assert "Обучение" in passport_request.locator('[name="note"]').input_value()
        boris.keyboard.press("Escape")
        capture(boris, "community-passport-opportunities-mobile.png")
        # A separate tab can change the shared browser session while the
        # passport remains open. A focus event must revalidate before reuse.
        with sqlite3.connect(database) as db:
            before_session_notices = db.execute("SELECT COUNT(*) FROM email_outbox").fetchone()[0]
            assert before_session_notices == initial_notices + catalog_security_notices
            before_device_notices = db.execute(
                "SELECT COUNT(*) FROM email_outbox WHERE event='new_device_login'"
            ).fetchone()[0]
        session_probe = page_for("buhgalter@demo.example")
        session_probe.goto(base + "/people/" + person_id, wait_until="networkidle")
        session_offer = session_probe.locator(f'#person-opportunities [data-person-opportunity-id="{offer_id}"]')
        expect(session_offer).to_be_visible()
        session_offer.locator('[data-action="respond-opportunity"]').click()
        expect(session_probe.locator('#connection-request-form')).to_be_visible()
        assert "Обучение" in session_probe.locator('#connection-note').input_value()
        # A pagehide must clear private text synchronously, before any
        # revalidation or new network response can arrive.
        session_probe.evaluate("window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true}))")
        expect(session_probe.locator('#community-dialog')).to_be_hidden()
        expect(session_probe.locator('#connection-note')).to_have_count(0)
        expect(session_probe.locator('#community-dialog-content')).to_be_empty()
        expect(session_offer).to_have_count(0)
        other_tab = session_probe.context.new_page()
        checked(other_tab.request.post(base + "/api/logout", headers=HEADERS, data={}))
        session_probe.bring_to_front()
        session_probe.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(session_probe.locator("#person-opportunities [data-action='person-opportunities-login']")).to_be_visible()
        expect(session_offer).to_have_count(0)
        checked(other_tab.request.post(base + "/api/login", headers=HEADERS,
                data={"email":"company@demo.example","password":password}))
        session_probe.evaluate("window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}))")
        expect(session_offer).to_be_visible()
        expect(session_offer.locator('[data-action="respond-opportunity"]')).to_be_visible()
        session_offer.locator('[data-action="respond-opportunity"]').click()
        expect(session_probe.locator('#connection-request-form')).to_be_visible()
        session_probe.route("**/api/me",lambda route: route.fulfill(
            status=503,content_type="application/json",body='{"detail":"test unavailable"}'))
        session_probe.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(session_probe.locator("#person-opportunities [role='alert']")).to_contain_text("Предложения скрыты")
        expect(session_offer).to_have_count(0)
        expect(session_probe.locator('#community-dialog')).to_be_hidden()
        expect(session_probe.locator('#community-dialog-content')).to_be_empty()
        session_probe.unroute("**/api/me")
        session_probe.locator("#person-opportunities [data-action='person-opportunities-refresh']").click()
        expect(session_offer).to_be_visible()
        other_tab.close()
        session_probe.close()
        with sqlite3.connect(database) as db:
            after_device_notices = db.execute(
                "SELECT COUNT(*) FROM email_outbox WHERE event='new_device_login'"
            ).fetchone()[0]
            session_security_notices = after_device_notices - before_device_notices
            assert session_security_notices == 2, "Two new account/device logins must enqueue security alerts"
            assert db.execute("SELECT COUNT(*) FROM email_outbox").fetchone()[0] == before_session_notices + session_security_notices
        boris.bring_to_front()
        boris.goto(base + "/community/mentoring", wait_until="networkidle")
        offer_card = boris.locator(f'#feed-list [data-feed-id="{offer_id}"]')
        expect(offer_card).to_contain_text("Онлайн")
        expect(boris.locator(f'#feed-list [data-feed-id="{feed_id}"]')).to_have_count(0)
        boris.locator("#opp-filter-format").select_option("offline")
        boris.locator('#feed-filter [type="submit"]').click()
        expect(offer_card).to_have_count(0)
        boris.locator("#opp-filter-format").select_option("online")
        boris.locator('#feed-filter [type="submit"]').click()
        expect(offer_card).to_be_visible()
        offer_card.locator('[data-action="respond-opportunity"]').click()
        offer_request = boris.locator("#connection-request-form")
        expect(offer_request.locator('[name="purpose"]')).to_have_value("mentoring")
        expect(offer_request.locator('[name="purpose"]')).to_be_disabled()
        assert "Обучение" in offer_request.locator('[name="note"]').input_value()
        boris.keyboard.press("Escape")
        capture(boris, "community-mentoring-mobile.png")
        with boris.expect_response(lambda r: r.url.endswith("/saved/" + offer_id) and r.request.method == "PUT") as bookmark:
            offer_card.locator('[data-action="save-entry"]').click()
        assert checked(bookmark.value)["saved"] is True
        expect(offer_card.locator('[data-action="remove-saved"]')).to_have_attribute("aria-pressed", "true")
        boris.goto(base + "/community/saved", wait_until="networkidle")
        expect(boris.locator(f'#saved-list [data-feed-id="{offer_id}"]')).to_contain_text("Обучение учёту")
        capture(boris, "community-saved-mobile.png")
        boris.goto(base + "/community/recommendations", wait_until="networkidle")
        expect(boris.locator("#discovery-results")).to_be_hidden()
        preferences = boris.locator("#discovery-preferences")
        preferences.locator('[name="keyword"]').fill("склад")
        preferences.locator('[name="focus"]').select_option("mentoring")
        with boris.expect_response(lambda r: r.url.endswith("/recommendations/preferences") and r.request.method == "PUT") as discovery_saved:
            preferences.locator('[type="submit"]').click()
        assert checked(discovery_saved.value)["settings"]["focus"] == "mentoring"
        expect(boris.locator("#discovery-people")).to_contain_text("Анна")
        expect(boris.locator(f'#discovery-feed [data-feed-id="{offer_id}"]')).to_contain_text("Обучение учёту")
        expect(boris.locator(f'#discovery-feed [data-feed-id="{offer_id}"] [data-action="remove-saved"]')).to_be_visible()
        capture(boris, "community-recommendations-mobile.png")
        boris.reload(wait_until="networkidle")
        expect(boris.locator("#discovery-keyword")).to_have_value("склад")
        expect(boris.locator(f'#discovery-feed [data-feed-id="{offer_id}"]')).to_be_visible()
        boris.goto(base + "/community/projects", wait_until="networkidle")
        expect(boris.locator("h1")).to_have_text("Совместные проекты")
        expect(boris.locator("#opp-intent")).to_contain_text("Собираю команду")
        capture(boris, "community-projects-mobile.png")
        boris.set_viewport_size({"width": 1366, "height": 900})
        boris.goto(base + "/community/feed", wait_until="networkidle")
        capture(boris, "community-feed-desktop.png")
        anna.set_viewport_size({"width": 1366, "height": 900})

        visitor.goto(base + "/community", wait_until="networkidle")
        expect(visitor.locator("#community-people [data-person-id]")).to_have_count(3)
        capture(visitor, "community-directory-mobile.png")
        boris.goto(base + "/people/" + person_id, wait_until="networkidle")
        boris.locator("#request-connection").click()
        request_form = boris.locator("#connection-request-form")
        expect(request_form).to_be_visible()
        request_form.locator('[name="purpose"]').select_option("mentoring")
        request_form.locator('[name="note"]').fill("Хочу обсудить обучение коллег работе на складе.")
        with boris.expect_response(lambda r: r.url.endswith("/api/community/connections") and r.request.method == "POST") as requested:
            request_form.locator('[type="submit"]').click()
        connection = checked(requested.value)["connection"]
        connection_id = connection["id"]
        assert connection["status"] == "pending"
        assert_private_values_absent(requested.value.text())
        for path in ("", "/messages"):
            assert outsider.request.get(base + "/api/community/connections/" + connection_id + path).status in (403, 404)
        assert boris.request.post(
            base + "/api/community/connections/" + connection_id + "/messages", headers=HEADERS,
            data={"body": "Не должно отправиться до согласия", "client_key": str(uuid4())},
        ).status in (403, 409)

        anna.goto(base + "/community/connections", wait_until="networkidle")
        incoming = anna.locator(f'#community-connections-list [data-connection-id="{connection_id}"]')
        expect(incoming).to_contain_text("Борис Проекты")
        # A task proposal can point to an older pending acquaintance outside
        # the current list page. Hide only that list row: detail and consent
        # remain real server requests, and no extra relationships are created.
        connection_list_url = re.compile(re.escape(base) + r"/api/community/connections(?:\?.*)?$")
        def pending_outside_list_page(route):
            response = route.fetch()
            data = checked(response)
            data["connections"] = [row for row in data["connections"] if row["id"] != connection_id]
            route.fulfill(response=response, body=json.dumps(data, ensure_ascii=False))
        anna.route(connection_list_url, pending_outside_list_page)
        try:
            anna.goto(base + "/community/connections?thread=" + connection_id, wait_until="networkidle")
            expect(incoming).to_have_count(0)
            detail = anna.locator("#community-thread")
            expect(detail).to_contain_text("Борис Проекты")
            expect(detail).to_contain_text("Хочу обсудить обучение коллег работе на складе.")
            expect(detail.locator('[data-action="accept-connection"]')).to_be_visible()
            expect(detail.locator('[data-action="decline-connection"]')).to_be_visible()
            expect(detail.locator("#community-message-form")).to_have_count(0)
            capture(anna, "community-pending-deep-link.png")
            with anna.expect_response(lambda r: r.url.endswith(connection_id + "/respond") and r.request.method == "POST") as accepted:
                detail.locator('[data-action="accept-connection"]').click()
            assert checked(accepted.value)["connection"]["status"] == "accepted"
            expect(detail.locator("#community-message-form")).to_be_visible()
        finally:
            anna.unroute(connection_list_url, pending_outside_list_page)

        # One private circle, without a second social graph or automatic messaging.
        anna.bring_to_front()
        anna.goto(base+"/community/circle",wait_until="networkidle")
        expect(anna.locator("h1")).to_have_text("Мой круг")
        expect(anna.locator("#circle-connections")).to_contain_text("Борис Проекты")
        expect(anna.locator("#circle-connections a")).to_have_attribute("href","/community/connections?thread="+connection_id)
        expect(anna.locator("#circle-people")).to_contain_text("Без вашего запроса")
        anna.locator("#circle-search input[name=q]").fill(boris_profile["headline"])
        anna.locator("#circle-search button[type=submit]").click()
        expect(anna.locator("#circle-people")).to_contain_text("Борис Проекты")
        card=anna.locator("#circle-people .circle-person").filter(has_text="Борис Проекты")
        expect(card.locator('[data-action="circle-follow"]')).to_be_visible()
        card.locator('[data-action="circle-follow"]').click()
        expect(card.locator('[data-action="circle-unfollow"]')).to_be_visible()
        expect(anna.locator("#circle-follows")).to_contain_text("Борис Проекты")
        anna.set_viewport_size({"width":320,"height":740})
        assert anna.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 3")
        anna.set_viewport_size({"width":1280,"height":820})
        anna.get_by_role("link",name="Читать публикации авторов").click()
        expect(anna.locator("#feed-following")).to_have_value("true")
        anna.goto(base+"/community/circle",wait_until="networkidle")
        anna.locator("#circle-follows .circle-row").filter(has_text="Борис Проекты").locator('[data-action="circle-unfollow"]').click()
        expect(anna.locator("#circle-follows")).not_to_contain_text("Борис Проекты")
        # A real moderated meeting, distinct from automatic online rooms.
        from datetime import datetime, timedelta, timezone
        anna.goto(base+"/community/meetings",wait_until="networkidle")
        expect(anna.locator("h1")).to_have_text("Давайте вместе")
        anna.locator("#meeting-new").click()
        meeting_form=anna.locator("#meeting-form")
        meeting_form.locator('[name="title"]').fill("Книжная встреча в парке")
        meeting_form.locator('[name="description"]').fill("Встретимся в общественном парке и поговорим о книгах.")
        meeting_form.locator('[name="category"]').select_option("books")
        meeting_form.locator('[name="city"]').fill("Москва")
        meeting_form.locator('[name="venue"]').fill("Главный вход в городской парк")
        meeting_form.locator('[name="start_local"]').fill((datetime.now(timezone(timedelta(hours=3)))+timedelta(days=7)).strftime("%Y-%m-%dT%H:%M"))
        with anna.expect_response(lambda r:r.url.endswith("/api/community/meetings") and r.request.method=="POST") as made:
            meeting_form.locator('[type="submit"]').click()
        meetup=checked(made.value)["meeting"]
        meetup_path="/api/community/meetings/"+meetup["id"]
        card=anna.locator('[data-meeting-id="'+meetup["id"]+'"]')
        expect(card).to_contain_text("Черновик")
        card.locator('[data-action="meeting-submit"]').click()
        consent=anna.locator("#meeting-dialog-form")
        consent.locator('[name="publish_consent"]').check()
        consent.locator('[name="safety_confirmed"]').check()
        with anna.expect_response(lambda r:r.url.endswith(meetup_path+"/submit")) as submitted:
            consent.locator('[type="submit"]').click()
        pending=checked(submitted.value)["meeting"]
        assert pending["status"]=="pending"
        moderator_headers={**HEADERS,"X-Community-Actor":str(checked(admin.request.get(base+"/api/me"))["user"]["id"])}
        approved=checked(admin.request.patch(base+"/api/admin/community/meetings/"+meetup["id"],headers=moderator_headers,
                       data={"decision":"approve","expected_version":pending["version"]}))["meeting"]
        boris.bring_to_front()
        boris.goto(base+"/community/meetings",wait_until="networkidle")
        boris_card=boris.locator('[data-meeting-id="'+meetup["id"]+'"]')
        expect(boris_card).to_contain_text("Книжная встреча")
        boris_card.locator('[data-action="meeting-join"]').click()
        join_form=boris.locator("#meeting-dialog-form")
        join_form.locator('[name="join_consent"]').check()
        join_form.locator('[type="submit"]').click()
        expect(boris_card).to_contain_text("Вы записаны")
        boris.locator("#meeting-view").select_option("joined")
        expect(boris_card).to_be_visible()
        boris.set_viewport_size({"width":320,"height":740})
        assert boris.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 3")
        boris.set_viewport_size({"width":1280,"height":820})
        anna_headers={**HEADERS,"X-Community-Actor":str(checked(anna.request.get(base+"/api/me"))["user"]["id"])}
        checked(anna.request.post(base+meetup_path+"/cancel",headers=anna_headers,data={"expected_version":approved["version"]}))
        boris.locator('[data-action="meeting-refresh"]').click()
        expect(boris_card).to_contain_text("Отменено")
        boris_card.locator('[data-action="meeting-leave"]').click()
        boris.locator('#meeting-dialog-form [type="submit"]').click()
        expect(boris_card).to_have_count(0)
        anna.bring_to_front()
        # Colleague recommendation: accepted relationship, offline draft,
        # separate recipient consent, independent moderation, public rendering.
        anna.goto(base + "/community/connections", wait_until="networkidle")
        anna.locator(f'[data-connection-id="{connection_id}"] a[href*="/community/reputation?connection="]').click()
        recommendation_form = anna.locator("#recommendation-form")
        expect(recommendation_form).to_be_visible()
        recommendation_form.locator('[name="skill"]').fill("Организация обучения")
        recommendation_form.locator('[name="context"]').fill("Вместе организовывали учебный проект")
        recommendation_form.locator('[name="body"]').fill("Коллега понятно объясняет задачи. <img src=x onerror=window.reputationXss=1>")
        recommendation_form.locator('[name="publish_consent"]').check()
        anna.context.set_offline(True)
        recommendation_form.locator('[type="submit"]').click()
        expect(recommendation_form.locator(".form-error")).to_be_visible()
        expect(recommendation_form.locator('[name="skill"]')).to_have_value("Организация обучения")
        anna.context.set_offline(False)
        with anna.expect_response(lambda r: r.url.endswith("/api/community/reputation") and r.request.method == "POST") as recommendation_sent:
            recommendation_form.locator('[type="submit"]').click()
        recommendation = checked(recommendation_sent.value)["entry"]
        recommendation_id = recommendation["id"]
        assert checked(visitor.request.get(base + "/api/community/people/" + boris_profile["public_id"] + "/reputation"))["entries"] == []
        boris.goto(base + "/community/reputation", wait_until="networkidle")
        recommendation_card = boris.locator(f'#reputation-list [data-recommendation-id="{recommendation_id}"]')
        expect(recommendation_card).to_contain_text("Ожидает согласия")
        recommendation_card.locator('[data-action="accept-reputation"]').click()
        recommendation_consent = boris.locator("#reputation-consent-form")
        recommendation_consent.locator('[name="publish_consent"]').check()
        with boris.expect_response(lambda r: r.url.endswith("/reputation/" + recommendation_id + "/respond")) as recommendation_accepted:
            recommendation_consent.locator('[type="submit"]').click()
        assert checked(recommendation_accepted.value)["entry"]["status"] == "pending"
        expect(recommendation_card).to_contain_text("На проверке")
        capture(boris, "community-recommendations-mobile.png")
        admin.goto(base + "/community/reputation", wait_until="networkidle")
        admin.locator(f'#reputation-list [data-recommendation-id="{recommendation_id}"] [data-action="approve-reputation"]').click()
        with admin.expect_response(lambda r: r.url.endswith("/api/admin/community/reputation/" + recommendation_id) and r.request.method == "PATCH") as recommendation_approved:
            admin.locator('#reputation-review-form [type="submit"]').click()
        assert checked(recommendation_approved.value)["entry"]["status"] == "published"
        visitor.goto(base + "/people/" + boris_profile["public_id"], wait_until="networkidle")
        expect(visitor.locator(f'[data-recommendation-id="{recommendation_id}"]')).to_contain_text("Организация обучения")
        assert visitor.evaluate("window.reputationXss || 0") == 0
        capture(visitor, "community-public-recommendation-mobile.png")
        anna.goto(base + "/community/profile", wait_until="networkidle")
        anna.locator('[data-action="invite-colleague"]').click()
        expect(anna.locator("#share-profile-url")).to_have_value(base + "/people/" + person_id)
        anna.keyboard.press("Escape")
        boris.reload(wait_until="networkidle")
        recommendation_card.locator('[data-action="withdraw-reputation"]').click()
        with boris.expect_response(lambda r: r.url.endswith("/reputation/" + recommendation_id + "/publication") and r.request.method == "DELETE") as recommendation_withdrawn:
            boris.locator("#confirm-community-action").click()
        assert checked(recommendation_withdrawn.value)["entry"]["status"] == "hidden"
        assert checked(visitor.request.get(base + "/api/community/people/" + boris_profile["public_id"] + "/reputation"))["entries"] == []

        boris.goto(base + "/community/connections", wait_until="networkidle")
        outgoing = boris.locator(f'#community-connections-list [data-connection-id="{connection_id}"]')
        outgoing.locator('[data-action="open-thread"]').click()
        message_form = boris.locator("#community-message-form")
        expect(message_form).to_be_visible()
        message_body = "Предлагаю начать с учебного плана. <img src=x onerror=window.communityXss=1>"
        message_form.locator('[name="body"]').fill(message_body)
        outgoing.locator('[data-action="open-thread"]').click()
        expect(message_form.locator('[name="body"]')).to_have_value(message_body)
        boris.context.set_offline(True)
        message_form.locator('[type="submit"]').click()
        expect(message_form.locator('[type="submit"]')).to_be_enabled()
        expect(message_form.locator('[name="body"]')).to_have_value(message_body)
        boris.context.set_offline(False)
        sends = []
        boris.on("request", lambda r: sends.append(r) if r.url.endswith(connection_id + "/messages") and r.method == "POST" else None)
        with boris.expect_response(lambda r: r.url.endswith(connection_id + "/messages") and r.request.method == "POST") as sent:
            message_form.locator('[type="submit"]').evaluate("button => { button.click(); button.click(); }")
        message = checked(sent.value)["message"]
        assert len(sends) == 1
        expect(boris.locator(f'#thread-history [data-message-id="{message["id"]}"]')).to_contain_text(message_body)
        expect(boris.locator("#community-notice")).to_have_text("Сообщение отправлено.")
        expect(boris.locator("#community-notice")).not_to_have_class(re.compile(r".*\berror\b.*"))
        assert boris.evaluate("window.communityXss || 0") == 0
        replay = checked(boris.request.post(
            base + "/api/community/connections/" + connection_id + "/messages", headers=HEADERS,
            data=sends[0].post_data_json,
        ))["message"]
        assert replay["id"] == message["id"]
        thread = checked(anna.request.get(base + "/api/community/connections/" + connection_id + "/messages"))
        assert [item["body"] for item in thread["messages"]].count(message_body) == 1
        assert_private_values_absent(str(thread))

        # Account overview opens the actual actionable community inbox.
        anna.set_viewport_size({"width": 390, "height": 844})
        anna.goto(base + "/", wait_until="networkidle")
        overview = anna.locator("#community-attention-overview")
        expect(overview).to_be_visible()
        expect(overview).to_contain_text("Непрочитанные сообщения: 1")
        overview.locator("a").click()
        expect(anna.locator("#connection-filter")).to_have_value("attention")
        incoming = anna.locator(f'[data-connection-id="{connection_id}"]')
        expect(incoming).to_contain_text("Непрочитанных: 1")
        incoming.locator('[data-action="open-thread"]').click()
        expect(anna.locator("#community-mark-read")).to_be_visible()
        capture(anna, "community-attention-mobile.png")
        with anna.expect_response(lambda r: r.url.endswith(connection_id + "/read") and r.request.method == "POST") as read:
            anna.locator("#community-mark-read").click()
        assert checked(read.value)["unread_count"] == 0
        expect(anna.locator("#community-notice")).to_have_text("Разговор отмечен прочитанным.")
        expect(anna.locator("#community-connections-list")).to_contain_text("Новых действий нет")
        expect(anna.locator("#community-mark-read")).to_be_hidden()
        anna.set_viewport_size({"width": 1366, "height": 900})
        boris.set_viewport_size({"width": 390, "height": 844})
        capture(boris, "community-chat-mobile.png")

        # A failed details refresh leaves the current composer fully usable.
        # Failed selection must not invalidate its active send/history token.
        detail_url = base + "/api/community/connections/" + connection_id

        def abort_details(route):
            route.abort("failed")

        boris.route(detail_url, abort_details)
        with boris.expect_event("requestfailed", predicate=lambda request: request.url == detail_url):
            boris.locator('#community-thread [data-action="refresh-thread"]').click()
        boris.unroute(detail_url, abort_details)
        expect(boris.locator("#community-notice")).to_have_class(re.compile(r".*\berror\b.*"))
        after_refresh_message = "Продолжаю разговор после временной ошибки обновления."
        boris.locator('#community-message-form [name="body"]').fill(after_refresh_message)
        with boris.expect_response(lambda response: response.url == detail_url + "/messages" and response.request.method == "POST") as after_refresh_send:
            boris.locator('#community-message-form [type="submit"]').click()
        checked(after_refresh_send.value)
        expect(boris.locator("#thread-history")).to_contain_text(after_refresh_message)
        expect(boris.locator('#community-message-form [name="body"]')).to_have_value("")
        expect(boris.locator("#community-notice")).to_have_text("Сообщение отправлено.")
        expect(boris.locator("#community-notice")).not_to_have_class(re.compile(r".*\berror\b.*"))

        # A late history response from thread A must neither replace thread B
        # nor attach A's submit handler to B's composer.
        second_connection = checked(outsider.request.post(
            base + "/api/community/connections", headers=HEADERS,
            data={"public_id": boris_profile["public_id"], "purpose": "exchange", "note": "Обсудим обучение мастеров"},
        ))["connection"]
        second_id = second_connection["id"]
        checked(boris.request.post(
            base + "/api/community/connections/" + second_id + "/respond", headers=HEADERS,
            data={"decision": "accept"},
        ))
        first_history = checked(boris.request.get(base + "/api/community/connections/" + connection_id + "/messages"))
        boris.goto(base + "/community/connections", wait_until="networkidle")
        held_routes = []
        first_url = base + "/api/community/connections/" + connection_id + "/messages"

        def hold_first_history(route):
            held_routes.append(route)

        boris.route(first_url, hold_first_history)
        with boris.expect_request(lambda request: request.url == first_url and request.method == "GET"):
            boris.locator(f'[data-connection-id="{connection_id}"] [data-action="open-thread"]').click()
        expect(boris.locator("#community-thread h2")).to_have_text("Анна «Опыт»")
        assert len(held_routes) == 1
        second_url = base + "/api/community/connections/" + second_id + "/messages"
        with boris.expect_response(lambda response: response.url == second_url and response.request.method == "GET") as second_history:
            boris.locator(f'[data-connection-id="{second_id}"] [data-action="open-thread"]').click()
        checked(second_history.value)
        expect(boris.locator("#community-thread h2")).to_have_text("Виктор Мастер")
        with boris.expect_response(lambda response: response.url == first_url):
            held_routes[0].fulfill(status=200, content_type="application/json", body=json.dumps(first_history))
        boris.unroute(first_url, hold_first_history)
        # Allow the fulfilled response's microtasks to complete before the next
        # actual user action, without a timing-dependent sleep.
        boris.evaluate("() => new Promise(resolve => requestAnimationFrame(resolve))")
        expect(boris.locator("#community-thread h2")).to_have_text("Виктор Мастер")
        race_posts = []

        def record_thread_post(request):
            if request.url.endswith("/messages") and request.method == "POST":
                race_posts.append(request.url)

        boris.on("request", record_thread_post)
        race_message = "Сообщение только для Виктора, а не для Анны."
        boris.locator('#community-message-form [name="body"]').fill(race_message)
        with boris.expect_response(lambda response: response.url == second_url and response.request.method == "POST") as raced_send:
            boris.locator('#community-message-form [type="submit"]').click()
        checked(raced_send.value)
        expect(boris.locator("#thread-history")).to_contain_text(race_message)
        boris.remove_listener("request", record_thread_post)
        assert race_posts == [second_url], "A late response must not send thread B's text to thread A"
        unchanged_history = checked(boris.request.get(first_url))
        assert [item["id"] for item in unchanged_history["messages"]] == [item["id"] for item in first_history["messages"]]
        capture(boris, "community-multiple-conversations-mobile.png")

        # Recipient controls continuation; blocking makes both write directions fail.
        anna.reload(wait_until="networkidle")
        incoming = anna.locator(f'#community-connections-list [data-connection-id="{connection_id}"]')
        incoming.locator('[data-action="open-thread"]').click()
        anna.locator('#community-thread [data-action="block-connection"]').click()
        with anna.expect_response(lambda r: r.url.endswith(connection_id + "/block") and r.request.method == "POST") as blocked:
            anna.locator("#confirm-community-action").click()
        assert checked(blocked.value)["connection"]["status"] == "blocked"
        for participant in (anna, boris):
            assert participant.request.post(
                base + "/api/community/connections/" + connection_id + "/messages", headers=HEADERS,
                data={"body": "После блокировки", "client_key": str(uuid4())},
            ).status in (403, 409)
        assert boris.request.post(
            base + "/api/community/connections", headers=HEADERS,
            data={"public_id": person_id, "purpose": "exchange", "note": "Повторный запрос"},
        ).status == 409

        # Decline and sender cancellation must remain terminal, too.
        employer_request = checked(employer.request.post(
            base + "/api/community/connections", headers=HEADERS,
            data={"public_id": boris_profile["public_id"], "purpose": "projects", "note": "Обсудим учебный проект"},
        ))["connection"]
        boris.goto(base + "/community/connections", wait_until="networkidle")
        employer_card = boris.locator(f'[data-connection-id="{employer_request["id"]}"]')
        employer_card.locator('[data-action="decline-connection"]').click()
        with boris.expect_response(lambda r: r.url.endswith(employer_request["id"] + "/respond") and r.request.method == "POST") as declined:
            boris.locator("#confirm-community-action").click()
        assert checked(declined.value)["connection"]["status"] == "declined"
        cancel_request = checked(employer.request.post(
            base + "/api/community/connections", headers=HEADERS,
            data={"public_id": outsider_profile["public_id"], "purpose": "projects", "note": "Пробный запрос"},
        ))["connection"]
        cancelled = checked(employer.request.post(
            base + "/api/community/connections/" + cancel_request["id"] + "/cancel", headers=HEADERS,
        ))["connection"]
        assert cancelled["status"] == "cancelled"

        report = checked(outsider.request.post(
            base + "/api/community/reports", headers=HEADERS,
            data={"public_id": boris_profile["public_id"], "reason": "other", "details": "Учебная проверка жалоб"},
        ))["report"]
        admin.goto(base + "/community/moderation", wait_until="networkidle")
        expect(admin.locator("#moderation-reports")).to_contain_text("Учебная проверка жалоб")
        capture(admin, "community-moderation-desktop.png")
        with admin.expect_response(lambda r: r.url.endswith("/reports/" + report["id"]) and r.request.method == "PATCH") as resolved:
            admin.locator(f'[data-action="resolve-report"][data-id="{report["id"]}"]').click()
        checked(resolved.value)

        # Course studio: complete a real course without code, save and publish.
        admin.set_viewport_size({"width": 390, "height": 844})
        admin.goto(base + "/community/courses", wait_until="networkidle")
        expect(admin.locator(".studio-catalog")).to_contain_text("Искусственный интеллект с нуля")
        expect(admin.locator(".studio-overview")).to_be_visible()
        admin.locator("#studio-query").fill("неизвестное название учебного курса")
        with admin.expect_response(lambda r: "/api/community/courses?" in r.url and r.request.method == "GET") as searched:
            admin.locator('#studio-filter-form button[type="submit"]').click()
        assert checked(searched.value)["overview"]["matching"] == 0
        expect(admin.locator(".studio-catalog")).to_contain_text("Курсы не найдены")
        expect(admin.locator("#studio-match-count")).to_contain_text("Найдено: 0")
        admin.locator('[data-studio="filter-reset"]').click()
        expect(admin.locator(".studio-catalog")).to_contain_text("Искусственный интеллект с нуля")
        capture(admin, "course-studio-overview-mobile.png")
        # Pin the fictional course ID for the test-only editorial program.
        def program_course_key(route):
            payload = route.request.post_data_json
            payload["client_key"] = PROGRAM_COURSE_KEY
            route.continue_(post_data=json.dumps(payload))
        admin.route(base + "/api/community/courses", program_course_key, times=1)
        with admin.expect_response(lambda r: r.url.endswith("/api/community/courses") and r.request.method == "POST") as made:
            admin.locator('[data-studio="new"]').click()
        course = checked(made.value)["course"]
        assert course["slug"] == PROGRAM_TEST_SLUG
        program_url = base + "/academy/programs/test-digital-work"
        assert visitor.request.get(program_url).status == 404
        course_url = base + "/academy/" + course["slug"]
        admin.locator("#studio-title").fill("Работа с учебной таблицей")
        admin.locator("#studio-description").fill("Научитесь проверять данные и оформлять простой учебный отчёт.")
        admin.locator("#studio-audience").fill("Для начинающих пользователей")
        admin.locator("#studio-outcomes").fill("Проверять данные в таблице")
        admin.locator("#studio-category").select_option("professional")
        admin.locator("#studio-level").select_option("intermediate")
        admin.locator('[data-studio="next"]').click()
        admin.locator('[data-studio="add-lesson"]').first.click()
        expect(admin.locator('[data-studio-completion="0"]')).to_have_text("0 из 3 разделов")
        expect(admin.locator("#studio-workspace")).to_contain_text("Учебные файлы")
        expect(admin.locator("#studio-workspace")).to_contain_text("Загрузка и публикация файлов пока не подключены")
        admin.locator("#studio-lessons-0-title").fill("Первый урок")
        admin.locator("#studio-lessons-0-goal").fill("Научиться проверять данные")
        admin.locator("#studio-lessons-0-sections-0-0").fill("Исходные значения")
        admin.locator("#studio-body-0").fill("Проверьте учебные данные перед расчётом.")
        expect(admin.locator('[data-studio-completion="0"]')).to_have_text("1 из 3 разделов")
        expect(admin.locator('[data-studio-section-completion="content"]')).to_have_text("Заполнено")
        admin.locator('[data-studio="step"][data-step="publish"]').click()
        with admin.expect_response(lambda r: r.url.endswith("/api/community/courses/" + course["slug"]) and r.request.method == "PUT") as incomplete:
            admin.locator("#studio-save").click()
        incomplete_course = checked(incomplete.value)["course"]
        assert incomplete_course["issues"]
        expect(admin.locator('[data-studio="fix-issue"]').first).to_be_visible()
        admin.locator('[data-studio="fix-issue"]').filter(has_text="Перейти к полю").first.click()
        expect(admin.locator("#studio-lessons-0-example")).to_be_focused()
        admin.locator('[data-studio="lesson-step"][data-step="content"]').click()
        capture(admin, "course-studio-content-mobile.png")
        admin.locator('[data-studio="lesson-step"][data-step="practice"]').click()
        admin.locator("#studio-lessons-0-example").fill("Три учебные строки с числами.")
        admin.locator("#studio-lessons-0-practice").fill("Составьте учебную таблицу и проверьте итог.")
        admin.locator('[data-studio="lesson-step"][data-step="quiz"]').click()
        admin.locator("#studio-lessons-0-questions-0-text").fill("Что нужно сделать сначала?")
        for i, value in enumerate(("Проверить данные", "Удалить данные", "Скопировать результат")):
            admin.locator(f"#studio-lessons-0-questions-0-options-{i}").fill(value)
        admin.locator('[data-studio-correct="0"][value="0"]').check()
        admin.locator("#studio-lessons-0-questions-0-feedback").fill("Проверка данных помогает избежать ошибок.")
        expect(admin.locator('[data-studio-completion="0"]')).to_have_text("3 из 3 разделов")
        capture(admin, "course-studio-quiz-mobile.png")
        admin.locator('[data-studio="duplicate-lesson"]').click()
        expect(admin.locator(".studio-lesson-select")).to_have_count(2)
        admin.locator('[data-studio="move-up"]').click()
        admin.locator('[data-studio="remove-lesson"]').click()
        admin.locator("#confirm-community-action").click()
        expect(admin.locator(".studio-lesson-select")).to_have_count(1)
        admin.locator('[data-studio="step"][data-step="preview"]').click()
        expect(admin.locator(".studio-preview")).to_contain_text("Проверить данные")
        expect(admin.locator(".studio-preview")).to_contain_text("Правильный ответ")
        admin.locator('[data-studio="preview-mode"][data-mode="student"]').click()
        expect(admin.locator(".studio-preview")).not_to_contain_text("Правильный ответ")
        expect(admin.locator('[data-studio="trial-check"]')).to_be_disabled()
        admin.locator('[data-studio-trial="0"][value="1"]').check()
        admin.locator('[data-studio="trial-check"]').click()
        expect(admin.locator("#studio-trial-result")).to_contain_text("Верных ответов: 0 из 1")
        expect(admin.locator('[data-studio-feedback="0"]')).to_contain_text("Попробуйте ещё раз")
        admin.locator('[data-studio-trial="0"][value="0"]').check()
        expect(admin.locator('[data-studio-feedback="0"]')).to_be_hidden()
        admin.locator('[data-studio="trial-check"]').click()
        expect(admin.locator("#studio-trial-result")).to_contain_text("Все ответы верны")
        capture(admin, "course-studio-student-preview-mobile.png")
        # Leaving preview via numbered steps or the forward button must
        # discard trial answers, without changing the real draft.
        admin.locator('[data-studio="step"][data-step="info"]').click()
        admin.locator('[data-studio="step"][data-step="preview"]').click()
        expect(admin.locator('[data-studio-trial="0"]:checked')).to_have_count(0)
        expect(admin.locator("#studio-trial-result")).to_have_text("")
        admin.locator('[data-studio-trial="0"][value="0"]').check()
        admin.locator('[data-studio="trial-check"]').click()
        admin.locator('[data-studio="next"]').click()
        admin.locator('[data-studio="step"][data-step="preview"]').click()
        expect(admin.locator('[data-studio-trial="0"]:checked')).to_have_count(0)
        expect(admin.locator("#studio-trial-result")).to_have_text("")
        admin.locator('[data-studio-trial="0"][value="1"]').check()
        admin.locator('[data-studio="trial-reset"]').click()
        expect(admin.locator('[data-studio="trial-check"]')).to_be_disabled()
        expect(admin.locator('[data-studio-trial="0"]:checked')).to_have_count(0)
        admin.locator('[data-studio="preview-mode"][data-mode="author"]').click()
        expect(admin.locator(".studio-preview")).to_contain_text("Правильный ответ")
        admin.context.set_offline(True)
        admin.locator("#studio-save").click()
        expect(admin.locator(".form-error:visible")).to_contain_text("Не удалось связаться с сервером")
        expect(admin.locator(".studio-preview")).to_contain_text("Исходные значения")
        admin.context.set_offline(False)
        with admin.expect_response(lambda r: r.url.endswith("/api/community/courses/" + course["slug"]) and r.request.method == "PUT") as course_saved:
            admin.locator("#studio-save").click()
        saved_course = checked(course_saved.value)["course"]
        assert not saved_course["issues"], saved_course["issues"]
        assert saved_course["classification"] == {"category":"professional","level":"intermediate"}
        assert visitor.request.get(course_url).status == 404
        admin.locator('[data-studio="step"][data-step="publish"]').click()
        expect(admin.locator(".studio-ready")).to_be_visible()
        admin.locator('[data-studio="submit"]').click()
        admin.locator('#studio-consent-form input[name="consent"]').check()
        with admin.expect_response(lambda r: r.url.endswith("/courses/" + course["slug"] + "/submit")) as course_published:
            admin.locator('#studio-consent-form button[type="submit"]').click()
        published_course = checked(course_published.value)["course"]
        assert published_course["state"] == "published"
        assert published_course["version"] == PROGRAM_FIXTURE["steps"][1][1]
        visitor.goto(program_url, wait_until="networkidle")
        expect(visitor.locator("[data-ac-program-progress]")).to_contain_text("Курсов пройдено: 0 из 2")
        expect(visitor.locator("[data-ac-program-resume]")).to_have_attribute("href", "/academy/ai-basics")
        expect(visitor.locator(".ac-program-step")).to_have_count(2)
        visitor.goto(course_url, wait_until="networkidle")
        expect(visitor.locator("h1")).to_have_text("Работа с учебной таблицей")
        visitor.locator("[data-ac-resume]").click()
        expect(visitor.locator("#ac-quiz")).to_contain_text("Что нужно сделать сначала?")
        # Exercise the real catalog with two simultaneously published courses.
        # Only the isolated test browser receives these progress records.
        quiz = visitor.locator("#ac-quiz")
        quiz.locator('input[data-ac-correct="true"]').check()
        quiz.locator('button[type="submit"]').click()
        expect(visitor.locator("#ac-quiz-result")).to_contain_text("Урок пройден")
        visitor.goto(base + "/academy", wait_until="networkidle")
        builtin = visitor.locator('.ac-course-card[data-ac-course="ai-basics"]')
        created = visitor.locator('.ac-course-card[data-ac-course="' + course["slug"] + '"]')
        expect(builtin).to_be_visible()
        expect(created).to_be_visible()
        builtin_key = "stazhno-academy-v1:ai-basics:" + builtin.get_attribute("data-ac-revision")
        first_lesson = builtin.get_attribute("data-ac-lessons").split()[0]
        visitor.evaluate("([key, lesson]) => localStorage.setItem(key, JSON.stringify([lesson]))",
                         [builtin_key, first_lesson])
        visitor.reload(wait_until="networkidle")
        expect(visitor.locator('[data-ac-filter="all"]')).to_contain_text("(2)")
        visitor.locator('[data-ac-filter="active"]').click()
        expect(builtin).to_be_visible()
        expect(created).to_be_hidden()
        expect(visitor.locator('[data-ac-filter="active"]')).to_contain_text("(1)")
        visitor.locator('[data-ac-filter="complete"]').click()
        expect(created).to_be_visible()
        expect(builtin).to_be_hidden()
        expect(visitor.locator('[data-ac-filter="complete"]')).to_contain_text("(1)")
        program_page = visitor.context.new_page()
        try:
            program_page.goto(program_url, wait_until="networkidle")
            expect(program_page.locator("[data-ac-program-progress]")).to_contain_text("Курсов пройдено: 1 из 2")
            expect(program_page.locator("[data-ac-program-resume]")).to_have_attribute("href", "/academy/ai-basics/clear-prompts")
            all_lessons = builtin.get_attribute("data-ac-lessons").split()
            visitor.evaluate("([key, lessons]) => localStorage.setItem(key, JSON.stringify(lessons))",
                             [builtin_key, all_lessons])
            expect(program_page.locator("[data-ac-program-progress]")).to_contain_text("Курсов пройдено: 2 из 2")
            expect(program_page.locator("[data-ac-program-resume]")).to_contain_text("Повторить программу")
            visitor.evaluate("([key, lesson]) => localStorage.setItem(key, JSON.stringify([lesson]))",
                             [builtin_key, first_lesson])
            expect(program_page.locator("[data-ac-program-resume]")).to_have_attribute("href", "/academy/ai-basics/clear-prompts")
            for width in (360,390,768,1280):
                program_page.set_viewport_size({"width":width,"height":844})
                assert program_page.locator("[data-ac-program]").evaluate(
                    "node => node.scrollWidth <= node.clientWidth + 2")
            program_page.set_viewport_size({"width":390,"height":844})
            capture(program_page,"academy-program-mobile.png")
        finally:
            program_page.close()
        # Discovery combines with learning status, searches case-insensitively
        # and never modifies browser progress or sends search terms to a server.
        visitor.locator("#ac-category").select_option("digital")
        expect(visitor.locator("#ac-learning-empty")).to_contain_text("Курсы не найдены")
        visitor.locator('[data-ac-filter="active"]').click()
        expect(builtin).to_be_visible()
        expect(created).to_be_hidden()
        visitor.locator("#ac-level").select_option("intermediate")
        expect(visitor.locator("#ac-learning-empty")).to_be_visible()
        visitor.locator("#ac-reset-filters").click()
        expect(builtin).to_be_visible()
        expect(created).to_be_visible()
        visitor.locator("#ac-course-search").fill("УЧЕБНОЙ ТАБЛИЦЕЙ")
        expect(created).to_be_visible()
        expect(builtin).to_be_hidden()
        visitor.locator("#ac-course-search").fill("несуществующий учебный запрос")
        expect(visitor.locator("#ac-learning-empty")).to_contain_text("Курсы не найдены")
        visitor.locator('[data-ac-show-all]').click()
        expect(visitor.locator("#ac-course-search")).to_have_value("")
        expect(visitor.locator("#ac-category")).to_have_value("all")
        expect(visitor.locator("#ac-level")).to_have_value("all")
        expect(builtin).to_be_visible()
        expect(created).to_be_visible()
        admin.locator('[data-studio="withdraw"]').click()
        with admin.expect_response(lambda r: r.url.endswith("/courses/" + course["slug"] + "/publication") and r.request.method == "DELETE") as course_hidden:
            admin.locator("#confirm-community-action").click()
        assert checked(course_hidden.value)["course"]["state"] == "hidden"
        assert visitor.request.get(course_url).status == 404
        assert visitor.request.get(program_url).status == 404
        visitor.reload(wait_until="networkidle")
        expect(visitor.locator("#ac-programs")).to_have_count(0)
        expect(created).to_have_count(0)
        expect(visitor.locator('[data-ac-filter="complete"]')).to_contain_text("(0)")
        expect(visitor.locator('[data-ac-filter="all"]')).to_contain_text("(1)")
        visitor.evaluate("key => localStorage.removeItem(key)", builtin_key)

        # A ready-made outline is still private and incomplete, even for an administrator.
        admin.locator('[data-studio="back"]').click()
        expect(admin.locator("#studio-template")).to_be_visible()
        # A fully reviewed editorial source is visible only as an admin creation
        # option, and creates a single private draft without auto-publication.
        admin.locator("#studio-template").select_option("editorial-spreadsheets")
        with admin.expect_response(lambda r: r.url.endswith("/api/community/courses") and r.request.method == "POST") as editorial:
            admin.locator('[data-studio="new"]').click()
        ready = checked(editorial.value)["course"]
        assert ready["slug"] == "spreadsheets-basics" and ready["state"] == "draft"
        assert not ready["issues"] and ready["lesson_count"] == 6
        expect(admin.locator("#studio-title")).to_have_value("Электронные таблицы с нуля")
        expect(admin.locator("#studio-category")).to_have_value("digital")
        assert visitor.request.get(base + "/academy/spreadsheets-basics").status == 404
        admin.locator('[data-studio="back"]').click()
        admin.locator("#studio-template").select_option("editorial-spreadsheets")
        with admin.expect_response(lambda r: r.url.endswith("/api/community/courses") and r.request.method == "POST") as reopened:
            admin.locator('[data-studio="new"]').click()
        assert checked(reopened.value)["course"] == ready
        admin.locator('[data-studio="back"]').click()
        admin.locator("#studio-template").select_option("professional")
        admin.context.set_offline(True)
        admin.locator('[data-studio="new"]').click()
        expect(admin.locator(".form-error:visible")).to_contain_text("Не удалось связаться с сервером")
        expect(admin.locator("#studio-template")).to_be_disabled()
        expect(admin.locator('[data-studio="new"]')).to_have_text("Повторить создание")
        admin.context.set_offline(False)
        with admin.expect_response(lambda r: r.url.endswith("/api/community/courses") and r.request.method == "POST") as templated:
            admin.locator('[data-studio="new"]').click()
        outline = checked(templated.value)["course"]
        assert outline["state"] == "draft" and outline["issues"] and outline["lesson_count"] == 4
        assert visitor.request.get(base + "/academy/" + outline["slug"]).status == 404
        admin.locator('[data-studio="next"]').click()
        expect(admin.locator(".studio-lesson-select")).to_have_count(4)
        expect(admin.locator(".studio-lesson-select").first).to_contain_text("Введение в тему")
        expect(admin.locator('[data-studio-completion="0"]')).to_have_text("0 из 3 разделов")
        capture(admin, "course-studio-template-mobile.png")
        # Manual AI assistant: no external call, checked JSON and explicit append.
        admin.locator('[data-studio="assistant"]').click()
        assistant = admin.locator("#studio-assistant-form")
        assistant.locator("#studio-ai-kind").select_option("lesson")
        assistant.locator("#studio-ai-topic").fill("Проверка учебной таблицы")
        assistant.locator("#studio-ai-audience").fill("Начинающие")
        assistant.locator("#studio-ai-generate").click()
        expect(assistant.locator("#studio-ai-prompt")).to_have_value(re.compile("Подготовь черновик одного учебного урока"))
        assistant.locator("#studio-ai-source").fill("bad json")
        assistant.locator('button[type="submit"]').click()
        expect(assistant.locator(".form-error")).to_be_visible()
        assistant.locator("#studio-ai-source").fill('{"title":"Дополнительный урок","minutes":15,"goal":"Научиться проверять учебный результат","sections":[["Проверка","Сверьте исходные данные."]],"example":"Вымышленная таблица.","practice":"Сверьте две строки.","questions":[{"text":"Что проверить?","options":["Данные","Цвет"],"correct":0,"feedback":"Нужно сверить данные."}]}')
        with admin.expect_response(lambda r: r.url.endswith("/assistant/validate") and r.request.method == "POST") as imported:
            assistant.locator('button[type="submit"]').click()
        assert checked(imported.value)["lesson"]["title"] == "Дополнительный урок"
        expect(assistant.locator("#studio-ai-summary")).to_contain_text("Дополнительный урок")
        expect(assistant.locator("#studio-ai-apply")).to_be_disabled()
        assistant.locator("#studio-ai-confirm").check()
        assistant.locator("#studio-ai-apply").click()
        expect(admin.locator(".studio-lesson-select")).to_have_count(5)
        expect(admin.locator("#studio-lessons-4-title")).to_have_value("Дополнительный урок")
        expect(admin.locator("#studio-save")).to_be_enabled()
        assert visitor.request.get(base + "/academy/" + outline["slug"]).status == 404

        # Full AI course replacement: cancel, invalidate checked source, explicitly
        # apply, try both preview lessons, recover from offline save and reopen.
        endpoint = base + "/api/community/courses/" + outline["slug"]
        lesson_payload = {"title":"Новый первый урок","minutes":15,
                          "goal":"Научиться проверять учебный результат",
                          "sections":[["Проверка","Сверьте исходные данные."]],
                          "example":"Вымышленная таблица.","practice":"Сверьте две строки.",
                          "questions":[{"text":"Что проверить?","options":["Данные","Цвет"],
                                        "correct":0,"feedback":"Нужно сверить данные."}]}
        full_payload = {"title":"Новый учебный курс","description":"Практические задания по проверке данных.",
                        "audience":"Начинающие","outcomes":["Проверять учебные данные"],
                        "lessons":[lesson_payload, {**lesson_payload,"title":"Новый второй урок"}]}
        full_source = json.dumps(full_payload, ensure_ascii=False)
        admin.locator('[data-studio="assistant"]').click()
        assistant.locator("#studio-ai-kind").select_option("course")
        assistant.locator("#studio-ai-source").fill(full_source)
        admin.context.set_offline(True)
        assistant.locator('button[type="submit"]').click()
        expect(assistant.locator(".form-error")).to_contain_text("Не удалось связаться с сервером")
        expect(assistant.locator("#studio-ai-apply")).to_be_disabled()
        expect(assistant.locator("#studio-ai-source")).to_have_value(full_source)
        admin.context.set_offline(False)
        assistant.locator('button[type="submit"]').click()
        expect(assistant.locator("#studio-ai-replace-note")).to_contain_text("несохранённые изменения")
        assistant.locator("#studio-ai-confirm").check()
        expect(assistant.locator("#studio-ai-apply")).to_be_enabled()
        assistant.locator("#studio-ai-source").fill(full_source + " ")
        expect(assistant.locator("#studio-ai-apply")).to_be_disabled()
        expect(assistant.locator("#studio-ai-preview")).to_be_hidden()
        admin.keyboard.press("Escape")
        expect(admin.locator("#community-dialog")).to_be_hidden()
        expect(admin.locator(".studio-lesson-select")).to_have_count(5)
        assert checked(admin.request.get(endpoint))["course"] == outline
        admin.locator('[data-studio="assistant"]').click()
        assistant.locator("#studio-ai-source").fill(full_source)
        assistant.locator('button[type="submit"]').click()
        expect(assistant.locator("#studio-ai-summary")).to_contain_text("Новый второй урок")
        assistant.locator("#studio-ai-confirm").check()
        assistant.locator("#studio-ai-apply").click()
        expect(admin.locator("#studio-title")).to_have_value(full_payload["title"])
        assert checked(admin.request.get(endpoint))["course"] == outline
        admin.locator('[data-studio="step"][data-step="preview"]').click()
        admin.locator('[data-studio="preview-mode"][data-mode="student"]').click()
        admin.locator('[data-studio-trial="0"][value="0"]').check()
        admin.locator('[data-studio="trial-check"]').click()
        expect(admin.locator("#studio-trial-result")).to_contain_text("Все ответы верны")
        admin.locator('.studio-preview-navigation [data-index="1"]').click()
        expect(admin.locator(".studio-preview h2")).to_have_text("Новый второй урок")
        expect(admin.locator('[data-studio-trial="0"]:checked')).to_have_count(0)
        admin.locator('.studio-preview-navigation [data-index="0"]').click()
        expect(admin.locator('[data-studio-trial="0"]:checked')).to_have_count(0)
        admin.context.set_offline(True)
        admin.locator("#studio-save").click()
        expect(admin.locator(".form-error:visible")).to_contain_text("Не удалось связаться с сервером")
        expect(admin.locator("#studio-course-title")).to_have_text(full_payload["title"])
        admin.context.set_offline(False)
        with admin.expect_response(lambda r: r.url == endpoint and r.request.method == "PUT") as full_saved:
            admin.locator("#studio-save").click()
        saved_full = checked(full_saved.value)["course"]
        assert saved_full["draft"]["title"] == full_payload["title"]
        assert len(saved_full["draft"]["lessons"]) == 2
        assert not saved_full["issues"], saved_full["issues"]
        assert visitor.request.get(base + "/academy/" + outline["slug"]).status == 404
        admin.reload(wait_until="networkidle")
        admin.locator('[data-studio="open"][data-slug="'+outline["slug"]+'"]').click()
        expect(admin.locator("#studio-title")).to_have_value(full_payload["title"])
        admin.locator('[data-studio="next"]').click()
        expect(admin.locator(".studio-lesson-select")).to_have_count(2)
        expect(admin.locator(".studio-lesson-select").last).to_contain_text("Новый второй урок")

        # Author contribution: save, submit exact text, editorial approval and revoke.
        anna.set_viewport_size({"width": 390, "height": 844})
        anna.goto(base + "/community/author-articles", wait_until="networkidle")
        anna.locator("#author-add").click()
        form = anna.locator("#author-form")
        expect(form).to_be_visible()
        form.locator('[name="kind"]').select_option("case")
        form.locator('[name="title"]').fill("Опыт обучения новой команды")
        form.locator('[name="description"]').fill("Практический пример создания учебных материалов для сотрудников.")
        form.locator('[name="body_text"]').fill("## Постановка рабочей задачи\nМы разбирали типичные ошибки при подготовке новых сотрудников. Сначала составили список операций и описали, на что нужно обращать внимание во время работы.\n\n## Практический результат\nСотрудники получили понятную последовательность шагов. Теперь наставнику проще объяснять процесс, а новичок может сверить результат с учебным примером.")
        form.locator('[name="topics"][value="education"]').check()
        anna.context.set_offline(True)
        form.locator('[type="submit"]').click()
        expect(form.locator(".form-error")).to_be_visible()
        expect(form.locator('[name="title"]')).to_have_value("Опыт обучения новой команды")
        anna.context.set_offline(False)
        with anna.expect_response(lambda r: r.url.endswith("/api/community/author-articles") and r.request.method == "POST") as author_saved:
            form.locator('[type="submit"]').click()
        article = checked(author_saved.value)["entry"]
        article_id = article["id"]
        public_article = base + "/journal/author-" + article_id
        assert visitor.request.get(public_article).status == 404
        card = anna.locator(f'#author-list [data-author-id="{article_id}"]')
        expect(card).to_contain_text("Черновик")
        capture(anna, "community-author-draft-mobile.png")
        card.locator('[data-action="author-submit"]').click()
        consent = anna.locator("#author-consent-form")
        consent.locator('[name="publish_consent"]').check()
        with anna.expect_response(lambda r: r.url.endswith("/author-articles/" + article_id + "/submit")) as author_sent:
            consent.locator('[type="submit"]').click()
        assert checked(author_sent.value)["entry"]["status"] == "pending"
        assert visitor.request.get(public_article).status == 404
        admin.goto(base + "/community/author-articles", wait_until="networkidle")
        admin.locator(f'#author-list [data-author-id="{article_id}"] [data-action="author-approve"]').click()
        with admin.expect_response(lambda r: r.url.endswith("/api/admin/community/author-articles/" + article_id) and r.request.method == "PATCH") as author_approved:
            admin.locator('#author-review-form [type="submit"]').click()
        assert checked(author_approved.value)["entry"]["status"] == "published"
        visitor.goto(public_article, wait_until="networkidle")
        expect(visitor.locator("h1")).to_have_text("Опыт обучения новой команды")
        expect(visitor.locator(".jr-meta")).to_contain_text("Автор сообщества")
        capture(visitor, "community-author-article-mobile.png")
        anna.reload(wait_until="networkidle")
        expect(card).to_contain_text("Опубликован")
        card.locator('[data-action="author-withdraw"]').click()
        with anna.expect_response(lambda r: r.url.endswith("/author-articles/" + article_id + "/publication") and r.request.method == "DELETE") as author_hidden:
            anna.locator("#confirm-community-action").click()
        assert checked(author_hidden.value)["entry"]["status"] == "hidden"
        assert visitor.request.get(public_article).status == 404

        anna.goto(base + "/community/profile", wait_until="networkidle")
        anna.locator("#withdraw-profile").click()
        with anna.expect_response(lambda r: r.url.endswith("/profile/publication") and r.request.method == "DELETE") as withdrawn:
            anna.locator("#confirm-community-action").click()
        hidden = checked(withdrawn.value)["profile"]
        assert hidden["status"] == "hidden"
        assert hidden["consent_at"] is None
        assert visitor.request.get(base + "/people/" + person_id).status == 404
        assert visitor.request.get(base + "/api/community/people/" + person_id).status == 404
        assert anna.request.post(
            base + "/api/community/profile/submit", headers=HEADERS,
            data={"expected_version": published["version"], "publish_consent": True},
        ).status == 409, "A stale tab must not republish after withdrawal"
        with sqlite3.connect(database) as db:
            assert db.execute("SELECT COUNT(*) FROM email_outbox").fetchone()[0] == initial_notices + catalog_security_notices + session_security_notices
        # A stored published status is not permission to share an inaccessible profile.
        outsider.goto(base + "/community/profile", wait_until="networkidle")
        expect(outsider.locator('[data-action="share-profile"]')).to_be_visible()
        checked(outsider.request.put(base + "/api/community/groups/engineering/membership", headers=HEADERS))
        privacy_request = outsider.request.post(base + "/api/account/privacy-requests", headers=HEADERS,
                                               data={"kind": "stop_processing"})
        assert privacy_request.status == 201, privacy_request.text()
        assert visitor.request.get(base + "/people/" + outsider_profile["public_id"]).status == 404
        outsider.locator('[data-action="invite-colleague"]').click()
        expect(outsider.locator("#share-profile-url")).to_have_value(base + "/community")
        outsider.keyboard.press("Escape")
        outsider.locator('[data-action="share-profile"]').click()
        expect(outsider.locator("#community-notice")).to_contain_text("Профиль сейчас недоступен")
        expect(outsider.locator("#community-dialog")).to_be_hidden()
        expect(outsider.locator("#share-profile-url")).to_be_hidden()
        outsider.reload(wait_until="networkidle")
        expect(outsider.locator('[data-action="share-profile"]')).to_have_count(0)
        outsider.goto(base + "/community/reputation", wait_until="networkidle")
        outsider.locator('[data-action="invite-colleague"]').click()
        expect(outsider.locator("#share-profile-url")).to_have_value(base + "/community")
        outsider.keyboard.press("Escape")
        outsider.goto(base + "/community/groups", wait_until="networkidle")
        restricted_group = outsider.locator('[data-group-slug="engineering"]')
        expect(restricted_group.locator('[data-action="leave-group"]')).to_be_visible()
        expect(restricted_group.locator('a[href*="group=engineering"]')).to_have_count(0)
        expect(outsider.locator('[data-action="join-group"]')).to_have_count(0)
        with outsider.expect_response(lambda r: r.url.endswith("/groups/engineering/membership") and r.request.method == "DELETE") as restricted_left:
            restricted_group.locator('[data-action="leave-group"]').click()
        assert checked(restricted_left.value)["group"]["joined"] is False
        expect(restricted_group).to_have_count(0)
        assert not errors, "Uncaught browser errors: " + " | ".join(errors)
    except Exception:
        for index, context in enumerate(contexts):
            for page in context.pages:
                if not page.is_closed():
                    page.screenshot(path=str(OUTPUT / f"failure-{index}.png"), full_page=True)
        raise
    finally:
        for context in contexts:
            context.close()


def seed_temporary_database(database, env, password):
    """Replace all fixture credentials before this fresh database is served."""
    if Path(database).exists():
        raise ValueError("Community smoke requires a fresh temporary database")
    # The legacy fixture seeder has no password override. Its output stays
    # captured, and its initial credentials are replaced before uvicorn starts.
    subprocess.run([sys.executable, "scripts/seed_demo.py", "--db", database],
                   cwd=ROOT, env=env, check=True, capture_output=True)
    sys.path.insert(0, str(ROOT))
    from app.security import make_password_hash

    with sqlite3.connect(database) as db:
        users = db.execute("SELECT id FROM users ORDER BY id").fetchall()
        if len(users) != 6:
            raise RuntimeError("Unexpected community smoke fixture account count")
        db.executemany("UPDATE users SET password_hash=? WHERE id=?",
                       [(make_password_hash(password), row[0]) for row in users])


def main():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with socket.socket() as port_socket:
        port_socket.bind(("127.0.0.1", 0))
        port = port_socket.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(prefix="stazhno-community-smoke-") as temporary:
        database = str(Path(temporary) / "community.db")
        password = secrets.token_urlsafe(32)
        env = dict(os.environ, OPYT50_DB_PATH=database, OPYT50_ENV="development",
                   OPYT50_PREVIEW_SEED_DEMO="0", OPYT50_COOKIE_SECURE="0",
                   OPYT50_MAIL_WORKER_ENABLED="0", OPYT50_ADMIN_MFA_MODE="off",
                   OPYT50_SMTP_HOST="", OPYT50_MAIL_FROM="", OPYT50_PUBLIC_URL="",
                   OPYT50_PREVIEW_PASSWORD="", OPYT50_ALLOWED_HOSTS="")
        env.pop("DATABASE_URL", None)
        seed_temporary_database(database, env, password)
        log_path = Path(temporary) / "uvicorn.log"
        with log_path.open("w", encoding="utf-8") as log:
            server = subprocess.Popen(
                [sys.executable, "-c",
                 "from app import academy_programs; import uvicorn; academy_programs.PROGRAMS = "
                 + repr((PROGRAM_FIXTURE,)) +
                 "; uvicorn.run('app.main:app', host='127.0.0.1', port=" + str(port) + ")"],
                cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
            )
            try:
                for _ in range(80):
                    try:
                        with urlopen(base + "/api/health", timeout=1) as response:
                            if response.status == 200:
                                break
                    except OSError:
                        time.sleep(.25)
                else:
                    raise RuntimeError("Local community server did not become ready")
                with sync_playwright() as playwright:
                    launch_options = {"headless": True, "args": ["--no-sandbox"]}
                    if os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"):
                        launch_options["executable_path"] = os.environ["PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"]
                    browser = playwright.chromium.launch(**launch_options)
                    try:
                        run_browser(browser, base, database, password)
                    finally:
                        browser.close()
            except Exception:
                log.flush()
                print(log_path.read_text(encoding="utf-8")[-10000:], file=sys.stderr)
                raise
            finally:
                server.terminate()
                try:
                    server.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=5)
    print("Community browser smoke PASSED: opt-in, moderation, mobile/large text, consent, chat, privacy, blocking and withdrawal")


if __name__ == "__main__":
    main()
