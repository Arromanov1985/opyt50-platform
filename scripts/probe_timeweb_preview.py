"""Read-only external reachability check for the temporary Timeweb preview.

Only DNS + unauthenticated GET requests. Never uses credentials, cookies,
real user information, or mutation endpoints. The report is diagnostic, not
a PR pass/fail gate: an unavailable preview must not hide valid PR test results.
"""
import hashlib
import json
import os
import re
import socket
import ssl
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, HTTPRedirectHandler


JOURNAL_PROBE_SECONDS = 90
JOURNAL_PROBE_BYTES = 64 * 1024 * 1024

DEFAULT_BASE = "https://arromanov1985-opyt50-platform-fdd8.twc1.net"
BASE = os.getenv("STAZHNO_PREVIEW_URL", DEFAULT_BASE).rstrip("/")
REPORT = Path(os.getenv("STAZHNO_PREVIEW_REPORT", "preview-reachability.json"))
STATIC = Path(__file__).resolve().parents[1] / "app" / "static"
CLIENT_ASSETS = ("app.js", "release02.js", "vacancy-wizard.js", "release09-dashboard.css", "release09-mobile.css")
ADDITIONAL_ASSETS = ("journal.js", "growth-admin.css", "journal-admin.js", "journal-admin.css", "journal-home.js", "editorial-home.css")
# These styles belong to separate public pages, not the dashboard entrypoint.
# Verify their bytes without requiring references in static/index.html.
PUBLIC_PAGE_STYLES = ("journal.css", "vacancy-share.css", "employer-share.css", "employer-directory.css")
COMMUNITY_ASSETS = ("community.js", "community.css")
TASK_ASSETS = ("employer-tasks.js", "employer-tasks.css", "employer-task-market.js")
CHECKED_ASSETS = CLIENT_ASSETS + ADDITIONAL_ASSETS + PUBLIC_PAGE_STYLES + COMMUNITY_ASSETS + TASK_ASSETS
COMMUNITY_PRIVATE_ROUTES = {
    "profile": "/api/community/profile",
    "employer_tasks": "/api/community/employer-tasks",
    "employer_task_catalog": "/api/community/task-catalog",
    "employer_task_interests": "/api/community/task-interests",
    "employer_task_reviews": "/api/admin/community/employer-task-reviews",
    "connections": "/api/community/connections",
    "moderation_profiles": "/api/admin/community/profiles",
    "moderation_reports": "/api/admin/community/reports",
    "portfolio": "/api/community/portfolio",
    "reputation": "/api/community/reputation",
    "moderation_portfolio": "/api/admin/community/portfolio",
    "moderation_reputation": "/api/admin/community/reputation",
    "groups": "/api/community/groups",
    "author_articles": "/api/community/author-articles",
    "courses": "/api/community/courses",
    "moderation_author_articles": "/api/admin/community/author-articles",
}


# Private account, hiring and operational endpoints must never disclose
# their response bodies to this anonymous diagnostic, even on HTTP 200.
CORE_PRIVATE_ROUTES = {
    "account_export": "/api/account/data-export",
    "account_privacy": "/api/account/privacy-requests",
    "candidate_invitations": "/api/candidate/invitations",
    "employer_vacancies": "/api/employer/vacancies",
    "employer_invitations": "/api/employer/invitations",
    "admin_security": "/api/admin/security-status",
    "admin_privacy": "/api/admin/privacy-requests",
    "admin_growth": "/api/admin/growth",
    "admin_mail": "/api/admin/mail-diagnostics",
}


def probe_health():
    """Require a real health JSON response, not merely HTTP 200."""
    request = Request(BASE + "/api/health", method="GET",
                      headers={"User-Agent": "Stazhno-Preview-ReadOnly-Probe/1.0",
                               "Cache-Control": "no-cache"})
    try:
        with build_opener(NoRedirect).open(request, timeout=10) as response:
            if response.status != 200 or not response.headers.get("Content-Type", "").lower().startswith("application/json"):
                return {"status": response.status, "result": "invalid-health-response"}
            payload = response.read(4097)
            if len(payload) > 4096:
                return {"status": response.status, "result": "invalid-health-response"}
            data = json.loads(payload)
            healthy = isinstance(data, dict) and data.get("status") == "ok"
            return {"status": response.status, "result": "healthy" if healthy else "invalid-health-response"}
    except HTTPError as error:
        return {"status": error.code, "result": "http-error"}
    except (ValueError, TypeError, UnicodeError):
        return {"result": "invalid-health-response"}
    except (URLError, OSError, ssl.SSLError, TimeoutError):
        return {"result": "connection-error"}


def probe_prelaunch_guard():
    """Observe the deployed read-only registration notice and indexing guard.

    This is not a live POST test and cannot certify server enforcement.
    The latter is covered by isolated production-mode API regression tests.
    Never send credentials, registration data or mutation requests.
    """
    root = str(Path(__file__).resolve().parents[1])
    if root not in sys.path:
        sys.path.insert(0, root)
    from app.legal_config import legal_approved, legal_release_sha256
    from urllib.parse import urlsplit

    approved = legal_approved()
    expected_revision = legal_release_sha256()
    canonical = urlsplit(BASE).hostname in {"stazhno.ru", "www.stazhno.ru"}
    # Even after approval the technical host remains non-indexable.
    block_indexing = not approved or not canonical
    request = Request(BASE + "/?legal_revision_check=" + expected_revision[:16], method="GET",
                      headers={"User-Agent": "Stazhno-Preview-ReadOnly-Probe/1.0",
                               "Cache-Control": "no-cache", "Pragma": "no-cache"})
    try:
        with build_opener(NoRedirect).open(request, timeout=12) as response:
            if response.status != 200 or not response.headers.get("Content-Type", "").lower().startswith("text/html"):
                return {"status": response.status, "result": "invalid-home-response"}
            payload = response.read(1_000_001)
            if len(payload) > 1_000_000:
                return {"status": response.status, "result": "invalid-home-response"}
            html = payload.decode("utf-8", errors="replace")
            observed_revision = response.headers.get("X-Stazhno-Legal-Revision", "")
            ready = 'yes' if approved else 'no'
            signup_closed = 'name="prelaunch-signup-closed"' in html
            notice_present = 'id="prelaunch-public-notice"' in html
            robots = {token.strip() for token in response.headers.get("X-Robots-Tag", "").lower().split(",")}
            cache = {token.strip() for token in response.headers.get("Cache-Control", "").lower().split(",")}
            checks = {
                "legal_revision": observed_revision == expected_revision,
                "legal_profile_marker": f'name="legal-profile-ready" content="{ready}"' in html
                    and f'name="legal-profile-ready" content="{"no" if approved else "yes"}"' not in html,
                "signup_state": (not signup_closed) if approved else
                    'name="prelaunch-signup-closed" content="yes"' in html,
                "visible_notice_state": (not notice_present) if approved else
                    notice_present and "Регистрация закрыта" in html,
                "index_policy": ({"noindex", "nofollow"} <= robots) if block_indexing else
                    not ({"noindex", "nofollow"} & robots),
                "no_store": "no-store" in cache,
            }
            if not checks["legal_revision"]:
                result = "legal-revision-mismatch"
            elif not all(checks.values()):
                result = "approved-markers-missing" if approved else "prelaunch-markers-missing"
            else:
                result = "approved-markers-confirmed" if approved else "prelaunch-markers-confirmed"
            return {"status": response.status, "result": result, "checks": checks}
    except HTTPError as error:
        return {"status": error.code, "result": "http-error"}
    except (URLError, OSError, ssl.SSLError, TimeoutError):
        return {"result": "connection-error"}


def git_blob_revision(path):
    payload = path.read_bytes()
    return hashlib.sha1(
        f"blob {len(payload)}".encode("ascii") + bytes([0]) + payload,
        usedforsecurity=False,
    ).hexdigest()[:12]



class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


def probe(path):
    request = Request(
        BASE + path,
        headers={"User-Agent": "Stazhno-Preview-ReadOnly-Probe/1.0"},
        method="GET",
    )
    try:
        with build_opener(NoRedirect).open(request, timeout=10) as response:
            return {"status": response.status, "result": "reachable"}
    except HTTPError as error:
        # Preview login (HTTP Basic) is expected for / when enabled.
        return {
            "status": error.code,
            "result": "password-protected" if error.code == 401 else "http-error",
        }
    except (URLError, OSError, ssl.SSLError, TimeoutError) as error:
        return {"result": "connection-error", "type": type(error).__name__}



def probe_asset(path, local_path):
    """Compare exact public JS bytes against the checked-out release.

    A 200 status alone is not a revision check: a cached/older build can
    respond successfully. Do not save or print downloaded application code.
    """
    expected = hashlib.sha256(local_path.read_bytes()).hexdigest()
    request = Request(
        BASE + path + "?revision_check=" + expected[:16],
        headers={
            "User-Agent": "Stazhno-Preview-ReadOnly-Probe/1.0",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
        },
        method="GET",
    )
    try:
        with build_opener(NoRedirect).open(request, timeout=12) as response:
            payload = response.read(2_000_001)
            if len(payload) > 2_000_000:
                return {"status": response.status, "result": "asset-too-large"}
            content_type = response.headers.get("Content-Type", "").lower()
            if local_path.suffix == ".css":
                accepted = content_type.startswith("text/css")
                error_result = "not-stylesheet"
            else:
                accepted = content_type.startswith(
                    ("text/javascript", "application/javascript", "application/x-javascript")
                )
                error_result = "not-javascript"
            if not accepted:
                return {"status": response.status, "result": error_result}
            observed = hashlib.sha256(payload).hexdigest()
            return {
                "status": response.status,
                "result": "exact-match" if observed == expected else "mismatch",
                "expected_sha256": expected,
                "observed_sha256": observed,
                "bytes": len(payload),
            }
    except HTTPError as error:
        return {
            "status": error.code,
            "result": "password-protected" if error.code == 401 else "http-error",
        }
    except (URLError, OSError, ssl.SSLError, TimeoutError) as error:
        return {"result": "connection-error", "type": type(error).__name__}


def probe_index_revisions():
    """Ensure the actual public HTML references the new versioned JS/CSS URLs."""
    index = STATIC / "index.html"
    expected = {
        name: f"/static/{name}?v={git_blob_revision(STATIC / name)}"
        for name in CLIENT_ASSETS
    }
    digest = hashlib.sha256(index.read_bytes()).hexdigest()[:16]
    request = Request(
        BASE + "/?revision_check=" + digest,
        headers={
            "User-Agent": "Stazhno-Preview-ReadOnly-Probe/1.0",
            "Cache-Control": "no-cache", "Pragma": "no-cache",
        },
        method="GET",
    )
    try:
        with build_opener(NoRedirect).open(request, timeout=12) as response:
            content_type = response.headers.get("Content-Type", "").lower()
            payload = response.read(1_000_001)
            if len(payload) > 1_000_000:
                return {"status": response.status, "result": "html-too-large"}
            if not content_type.startswith("text/html"):
                return {"status": response.status, "result": "not-html"}
            html = payload.decode("utf-8", errors="replace")
            matches = {name: reference in html for name, reference in expected.items()}
            return {
                "status": response.status,
                "result": "exact-match" if all(matches.values()) else "mismatch",
                "asset_revisions": matches,
            }
    except HTTPError as error:
        return {"status": error.code, "result": "http-error"}
    except (URLError, OSError, ssl.SSLError, TimeoutError) as error:
        return {"result": "connection-error", "type": type(error).__name__}


def probe_private_route(path):
    """Unauthenticated read-only request. Protected API returns JSON 401, not 404."""
    request = Request(
        BASE + path,
        headers={"User-Agent": "Stazhno-Preview-ReadOnly-Probe/1.0"},
        method="GET",
    )
    try:
        with build_opener(NoRedirect).open(request, timeout=10) as response:
            # Do not read or retain a response that might contain private data.
            return {"status": response.status, "result": "unexpected-public-access"}
    except HTTPError as error:
        content_type = error.headers.get("Content-Type", "").lower()
        challenge = error.headers.get("WWW-Authenticate", "")
        if error.code in (401, 403) and "json" in content_type and "basic" not in challenge.lower():
            return {"status": error.code, "result": "present-and-protected"}
        if error.code == 404:
            return {"status": 404, "result": "route-not-found"}
        if error.code == 401:
            return {"status": 401, "result": "possibly-preview-auth-gate"}
        return {"status": error.code, "result": "unexpected-status"}
    except (URLError, OSError, ssl.SSLError, TimeoutError) as error:
        return {"result": "connection-error", "type": type(error).__name__}


def probe_private_draft_route():
    return probe_private_route("/api/employer/vacancy-drafts")


# GET on a PATCH/POST-only route is safe and never executes its mutation.
# Unlike a public release string, the 405 + Allow evidence confirms that the
# corresponding backend handler is actually deployed. No cookies or tokens.
BACKEND_ROUTE_CAPABILITIES = {
    "direct_invitation_outcome": ("/api/employer/invitations/0/outcome", "PATCH"),
    "candidate_invitation_response": ("/api/candidate/invitations/0/respond", "POST"),
    "employer_contact_unlock": ("/api/employer/invitations/0/demo-pay", "POST"),
    "growth_event": ("/api/growth/event", "POST"),
}


def probe_backend_route(path, expected_method):
    request = Request(
        BASE + path,
        headers={"User-Agent": "Stazhno-Preview-ReadOnly-Probe/1.0"},
        method="GET",
    )
    try:
        with build_opener(NoRedirect).open(request, timeout=10) as response:
            return {"status": response.status, "result": "unexpected-get-success"}
    except HTTPError as error:
        allow = {method.strip().upper() for method in error.headers.get("Allow", "").split(",")}
        content_type = error.headers.get("Content-Type", "").lower()
        if error.code == 405 and expected_method in allow and "json" in content_type:
            return {"status": 405, "result": "route-present-method-protected"}
        if error.code == 404:
            return {"status": 404, "result": "route-not-found"}
        if error.code in (401, 403):
            return {"status": error.code, "result": "possibly-preview-auth-gate"}
        return {"status": error.code, "result": "unexpected-response"}
    except (URLError, OSError, ssl.SSLError, TimeoutError) as error:
        return {"result": "connection-error", "type": type(error).__name__}



def _journal_article_slug(path):
    match = re.fullmatch(r"/journal/([a-z0-9]+(?:-[a-z0-9]+)*)", path)
    return match[1] if match and len(match[1]) <= 90 and match[1] != "paths" else None


def probe_public_journal_pages():
    """GET-only parity for published CMS pages, including later editor updates.

    A public manifest provides hashes for *currently published* pages.
    Matching renderer source digests tie those hashes to the checked-out code,
    while allowing editorial CMS content to change independently. An older
    server falls back to seed checks but cannot confirm the current release.
    No unpublished article, cookie or administrator API is ever requested.
    """
    root = str(Path(__file__).resolve().parents[1])
    if root not in sys.path:
        sys.path.insert(0, root)
    from app.journal import ARTICLES, journal_index, journal_article, journal_renderer_sha256, catalog_page_count, catalog_page_path
    from app.journal_paths import PATHS, path_detail, paths_index, visible_paths
    from app.journal_guide import GUIDE_PATHS, SECTIONS, guide_page
    from app.academy import academy_pages
    academy = academy_pages()

    route_urls = {"/journal/paths/" + item["slug"] for item in PATHS}

    static_expected = {"/journal": hashlib.sha256(journal_index().body).hexdigest()}
    static_expected.update({
        "/journal/" + article["slug"]:
            hashlib.sha256(journal_article(article["slug"]).body).hexdigest()
        for article in ARTICLES
    })
    static_expected["/journal/paths"] = hashlib.sha256(paths_index(ARTICLES).body).hexdigest()
    static_expected.update({
        "/journal/paths/" + item["slug"]:
            hashlib.sha256(path_detail(item["slug"], ARTICLES).body).hexdigest()
        for item in visible_paths(ARTICLES)
    })
    static_expected.update({"/journal/guide/" + section: hashlib.sha256(guide_page(section, ARTICLES).body).hexdigest()
                            for section in SECTIONS})
    static_expected.update({path: hashlib.sha256(page.body).hexdigest() for path, page in academy.items()})
    expected = static_expected
    source = "seed-catalog"
    manifest_result = "unavailable"
    renderer = {"result": "unverified", "expected_sha256": journal_renderer_sha256()}
    manifest_request = Request(
        BASE + "/api/public/journal/manifest",
        headers={"User-Agent": "Stazhno-Preview-ReadOnly-Probe/1.0",
                 "Cache-Control": "no-cache", "Pragma": "no-cache"},
        method="GET",
    )
    try:
        with build_opener(NoRedirect).open(manifest_request, timeout=12) as response:
            # Bound the response by bytes, not an arbitrary count of articles.
            raw = response.read(4_000_001)
            if len(raw) > 4_000_000:
                raise ValueError("Editorial manifest too large")
            manifest = json.loads(raw)
        if not isinstance(manifest, dict):
            raise ValueError("Invalid editorial manifest")
        pages = manifest.get("pages")
        if not isinstance(pages, dict) or not pages:
            raise ValueError("Invalid editorial manifest")
        declared_courses = manifest.get("academy_courses")
        if not isinstance(declared_courses, dict):
            raise ValueError("Missing academy catalog")
        academy_routes = {"/academy"}
        for slug, lessons in declared_courses.items():
            if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug) or len(slug) > 60 or not isinstance(lessons, list) or not 1 <= len(lessons) <= 30:
                raise ValueError("Invalid academy course")
            if not all(isinstance(lesson, str) and len(lesson) <= 60 and re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", lesson) for lesson in lessons) or len(set(lessons)) != len(lessons):
                raise ValueError("Invalid academy lesson list")
            academy_routes.add("/academy/" + slug)
            academy_routes.update("/academy/" + slug + "/" + lesson for lesson in lessons)
        # Derive every required program from the exact public course revisions.
        # An omitted eligible program must not silently shrink the release probe.
        revisions = manifest.get("academy_revisions")
        if (not isinstance(revisions, dict) or revisions.keys() != declared_courses.keys()
                or any(type(revision) is not int or revision < 1 for revision in revisions.values())):
            raise ValueError("Invalid academy revision list")
        from app.academy_programs import configured_programs
        expected_programs = {
            program["slug"]: [slug for slug, _revision in program["steps"]]
            for program in configured_programs()
            if all(revisions.get(slug) == revision for slug, revision in program["steps"])
        }
        declared_programs = manifest.get("academy_programs")
        if declared_programs != expected_programs:
            raise ValueError("Missing or invalid academy program list")
        academy_routes.update("/academy/programs/" + slug for slug in declared_programs)
        if not all(
            path in {"/journal", "/journal/paths", "/sitemap.xml"} or path in GUIDE_PATHS or path in academy_routes
            or path in route_urls or _journal_article_slug(path)
            or re.fullmatch(r"/journal(?:/guide/(?:personal|learning|news|events))?/page/[1-9][0-9]{0,5}", path)
            for path in pages
        ) or not all(
            isinstance(digest,str) and len(digest)==64
            and all(ch in "0123456789abcdef" for ch in digest)
            for digest in pages.values()
        ):
            raise ValueError("Invalid editorial page digests")
        published_slugs = {slug for path in pages if (slug := _journal_article_slug(path))}
        # Main and personal catalogs contain all published articles.
        # Other sections contain a subset; any additional pages must be contiguous.
        count = catalog_page_count(len(published_slugs))
        for base in ("/journal", "/journal/guide/personal", "/journal/guide/learning",
                     "/journal/guide/news", "/journal/guide/events"):
            actual = {path for path in pages if path.startswith(base + "/page/")}
            size = count if base in {"/journal", "/journal/guide/personal"} else len(actual) + 1
            if size > count or actual != {catalog_page_path(base, page) for page in range(2, size + 1)}:
                raise ValueError("Invalid editorial catalog pagination")
        required_routes = {
            "/journal/paths/" + item["slug"] for item in PATHS
            if any(slug in published_slugs for slug, _label in item["steps"])
        }
        if not ({"/journal", "/journal/paths"} | set(GUIDE_PATHS) | academy_routes) <= pages.keys() or (
            route_urls.intersection(pages) != required_routes
        ):
            raise ValueError("Editorial manifest omitted or added a journey")
        # The digest identifies the local renderer code, not the editable
        # article content; old code cannot confirm its own stale route HTML.
        observed_renderer = manifest.get("renderer_sha256")
        if isinstance(observed_renderer, str) and re.fullmatch(r"[0-9a-f]{64}", observed_renderer):
            renderer["observed_sha256"] = observed_renderer
            renderer["result"] = ("exact-match" if observed_renderer == renderer["expected_sha256"]
                                  else "mismatch")
        expected = {"/journal": pages["/journal"]}
        expected.update({path: digest for path, digest in pages.items()
                         if path not in {"/journal", "/sitemap.xml"}})
        source = "cms-public-manifest"
        manifest_result = "accepted"
    except (HTTPError, URLError, OSError, ssl.SSLError, TimeoutError, ValueError, TypeError, KeyError):
        # The fallback checks local current routes too. An incomplete manifest
        # must never silently reduce verification to articles alone.
        manifest_result = "unavailable-or-invalid"

    results = {}
    # Bound total work without imposing an arbitrary number of articles.
    # A partially checked catalog must never be reported as published.
    deadline = time.monotonic() + JOURNAL_PROBE_SECONDS
    bytes_read = 0
    for path, fingerprint in expected.items():
        remaining = deadline - time.monotonic()
        if remaining <= 0 or bytes_read >= JOURNAL_PROBE_BYTES:
            break
        request = Request(
            BASE + path + "?revision_check=" + fingerprint[:16],
            headers={"User-Agent":"Stazhno-Preview-ReadOnly-Probe/1.0",
                     "Cache-Control":"no-cache", "Pragma":"no-cache"},
            method="GET",
        )
        try:
            with build_opener(NoRedirect).open(request, timeout=min(12, remaining)) as response:
                limit = min(250_001, JOURNAL_PROBE_BYTES - bytes_read)
                payload = response.read(limit)
                bytes_read += len(payload)
                if time.monotonic() >= deadline or (limit < 250_001 and len(payload) == limit):
                    item = {"status":response.status,"result":"budget-exhausted"}
                elif len(payload) > 250_000:
                    item = {"status":response.status,"result":"html-too-large"}
                elif not response.headers.get("Content-Type", "").lower().startswith("text/html"):
                    item = {"status":response.status,"result":"not-html"}
                else:
                    observed = hashlib.sha256(payload).hexdigest()
                    item = {
                        "status":response.status,
                        "result":"exact-match" if observed==fingerprint else "mismatch",
                        "expected_sha256":fingerprint,"observed_sha256":observed,
                    }
        except HTTPError as error:
            item = {"status":error.code,
                    "result":"route-not-found" if error.code==404 else "http-error"}
        except (URLError, OSError, ssl.SSLError, TimeoutError) as error:
            item = {"result":"connection-error","type":type(error).__name__}
        results[path] = item
    return {
        "result": "exact-match" if (
            renderer["result"] == "exact-match" and manifest_result == "accepted"
            and len(results) == len(expected)
            and all(item["result"] == "exact-match" for item in results.values())
        ) else "unverified",
        "catalog_source":source,"manifest_result":manifest_result,"renderer":renderer,"pages":results,
        "unprobed_pages":len(expected) - len(results),
        "budget_exhausted":len(results) < len(expected) or any(
            item["result"] == "budget-exhausted" for item in results.values()
        ),
    }


def probe_public_community_page():
    """Compare only the public directory shell; never request member data.

    The server-rendered shell has no user-specific values. Its exact bytes also
    verify that the live HTML references this release's versioned JS and CSS.
    """
    root = str(Path(__file__).resolve().parents[1])
    if root not in sys.path:
        sys.path.insert(0, root)
    from app.community_pages import community_page

    fingerprint = hashlib.sha256(community_page(mode="directory").body).hexdigest()
    request = Request(
        BASE + "/community?revision_check=" + fingerprint[:16],
        headers={
            "User-Agent": "Stazhno-Preview-ReadOnly-Probe/1.0",
            "Cache-Control": "no-cache", "Pragma": "no-cache",
        },
        method="GET",
    )
    try:
        with build_opener(NoRedirect).open(request, timeout=12) as response:
            payload = response.read(250_001)
            if len(payload) > 250_000:
                return {"status": response.status, "result": "html-too-large"}
            if not response.headers.get("Content-Type", "").lower().startswith("text/html"):
                return {"status": response.status, "result": "not-html"}
            observed = hashlib.sha256(payload).hexdigest()
            return {
                "status": response.status,
                "result": "exact-match" if observed == fingerprint else "mismatch",
                "expected_sha256": fingerprint,
                "observed_sha256": observed,
            }
    except HTTPError as error:
        return {"status": error.code, "result": "route-not-found" if error.code == 404 else "http-error"}
    except (URLError, OSError, ssl.SSLError, TimeoutError) as error:
        return {"result": "connection-error", "type": type(error).__name__}



def probe_public_search_metadata():
    """Check robots/sitemap bytes and the noindex header on preview hosts."""
    root = str(Path(__file__).resolve().parents[1])
    if root not in sys.path:
        sys.path.insert(0, root)
    from app.journal import journal_sitemap
    from app.legal_config import legal_approved
    from urllib.parse import urlsplit

    host = urlsplit(BASE).hostname
    is_canonical = host in {"stazhno.ru", "www.stazhno.ru"} and legal_approved()
    robots = (
        "User-agent: *\nDisallow: /api/\nSitemap: https://stazhno.ru/sitemap.xml\n"
        if is_canonical else "User-agent: *\nDisallow: /\n"
    ).encode("utf-8")
    resources = {
        "/robots.txt": (robots, "text/plain"),
        "/sitemap.xml": (journal_sitemap().body, "application/xml"),
    }
    results = {}
    for path, (expected_body, mime) in resources.items():
        request = Request(
            BASE + path + "?revision_check=" + hashlib.sha256(expected_body).hexdigest()[:16],
            headers={
                "User-Agent": "Stazhno-Preview-ReadOnly-Probe/1.0",
                "Cache-Control": "no-cache", "Pragma": "no-cache",
            },
            method="GET",
        )
        try:
            with build_opener(NoRedirect).open(request, timeout=12) as response:
                payload = response.read(250_001)
                content_type = response.headers.get("Content-Type", "").lower()
                noindex = response.headers.get("X-Robots-Tag", "").lower()
                tag_ok = "noindex" not in noindex if is_canonical else "noindex" in noindex
                if len(payload) > 250_000:
                    status = "too-large"
                elif not content_type.startswith(mime):
                    status = "incorrect-content-type"
                elif not tag_ok:
                    status = "incorrect-robots-tag"
                elif payload != expected_body:
                    status = "mismatch"
                    # CMS may have hidden, published or edited articles after
                    # the release; use the public page manifest's sitemap hash.
                    if path == "/sitemap.xml":
                        manifest_req = Request(
                            BASE + "/api/public/journal/manifest",
                            headers={"User-Agent":"Stazhno-Preview-ReadOnly-Probe/1.0"},
                            method="GET",
                        )
                        try:
                            with build_opener(NoRedirect).open(manifest_req, timeout=12) as manifest_response:
                                digests = json.loads(manifest_response.read(40_001)).get("pages", {})
                            digest = digests.get("/sitemap.xml")
                            if isinstance(digest,str) and len(digest)==64 and (
                                hashlib.sha256(payload).hexdigest()==digest
                            ):
                                status = "exact-match"
                        except (HTTPError, URLError, OSError, ssl.SSLError, TimeoutError,
                                ValueError, TypeError, KeyError):
                            pass
                else:
                    status = "exact-match"
                item = {"status": response.status, "result": status}
        except HTTPError as error:
            item = {"status": error.code, "result": "route-not-found" if error.code == 404 else "http-error"}
        except (URLError, OSError, ssl.SSLError, TimeoutError) as error:
            item = {"result": "connection-error", "type": type(error).__name__}
        results[path] = item
    return {
        "result": "exact-match" if all(item["result"] == "exact-match" for item in results.values()) else "unverified",
        "resources": results,
    }


def main():
    host = BASE.removeprefix("https://").split("/", 1)[0].split(":", 1)[0]
    result = {"preview_url": BASE, "read_only": True, "dns": "unknown", "paths": {}}
    try:
        addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        result["dns"] = "resolved" if addresses else "no-addresses"
    except OSError:
        result["dns"] = "resolution-failed"
    if result["dns"] == "resolved":
        result["paths"]["/api/health"] = probe_health()
        result["paths"]["/"] = probe("/")
        result["prelaunch_guard"] = probe_prelaunch_guard()
        result["core_private_api"] = {
            name: probe_private_route(path) for name, path in CORE_PRIVATE_ROUTES.items()
        }
        result["deployed_assets"] = {
            name: probe_asset("/static/" + name, STATIC / name)
            for name in CHECKED_ASSETS
        }
        # Retain the original field for existing dashboards and logs.
        result["deployed_app_js"] = result["deployed_assets"]["app.js"]
        result["index_asset_revisions"] = probe_index_revisions()
        result["journal_pages"] = probe_public_journal_pages()
        result["community_page"] = probe_public_community_page()
        result["community_api"] = {
            name: probe_private_route(path)
            for name, path in COMMUNITY_PRIVATE_ROUTES.items()
        }
        result["search_metadata"] = probe_public_search_metadata()
        result["drafts_api"] = probe_private_draft_route()
        result["backend_routes"] = {
            name: probe_backend_route(path, method)
            for name, (path, method) in BACKEND_ROUTE_CAPABILITIES.items()
        }
    else:
        result["paths"] = {
            "/api/health": {"result": "not-tested-dns-failure"},
            "/": {"result": "not-tested-dns-failure"},
        }
        result["prelaunch_guard"] = {"result": "not-tested-dns-failure"}
        result["core_private_api"] = {
            name: {"result": "not-tested-dns-failure"} for name in CORE_PRIVATE_ROUTES
        }
        result["deployed_assets"] = {
            name: {"result": "not-tested-dns-failure"} for name in CHECKED_ASSETS
        }
        result["deployed_app_js"] = result["deployed_assets"]["app.js"]
        result["index_asset_revisions"] = {"result": "not-tested-dns-failure"}
        result["journal_pages"] = {"result": "not-tested-dns-failure", "pages": {}}
        result["community_page"] = {"result": "not-tested-dns-failure"}
        result["community_api"] = {
            name: {"result": "not-tested-dns-failure"}
            for name in COMMUNITY_PRIVATE_ROUTES
        }
        result["search_metadata"] = {"result": "not-tested-dns-failure", "resources": {}}
        result["drafts_api"] = {"result": "not-tested-dns-failure"}
        result["backend_routes"] = {
            name: {"result": "not-tested-dns-failure"}
            for name in BACKEND_ROUTE_CAPABILITIES
        }
    result["assessment"] = (
        "preview-health-reachable"
        if result["paths"]["/api/health"].get("result") == "healthy"
        else "preview-unverified"
    )
    asset_results = [item["result"] for item in result["deployed_assets"].values()]
    html_result = result["index_asset_revisions"]["result"]
    frontend_matches = (
        all(value == "exact-match" for value in asset_results)
        and html_result == "exact-match"
        and result["drafts_api"]["result"] == "present-and-protected"
    )
    journal_matches = result["journal_pages"]["result"] == "exact-match"
    community_matches = (
        result["community_page"]["result"] == "exact-match"
        and all(item["result"] == "present-and-protected" for item in result["community_api"].values())
    )
    search_matches = result["search_metadata"]["result"] == "exact-match"
    backend_matches = all(
        item["result"] == "route-present-method-protected"
        for item in result["backend_routes"].values()
    )
    prelaunch_matches = result["prelaunch_guard"]["result"] in {
        "prelaunch-markers-confirmed", "approved-markers-confirmed"
    }
    core_matches = all(item["result"] == "present-and-protected"
                       for item in result["core_private_api"].values())
    health_matches = result["paths"]["/api/health"]["result"] == "healthy"
    if result["dns"] != "resolved":
        result["release_evidence"] = "unverified"
    elif (frontend_matches and backend_matches and journal_matches and search_matches
            and community_matches and core_matches and prelaunch_matches and health_matches):
        result["release_evidence"] = "frontend-and-backend-match"
    elif not health_matches:
        result["release_evidence"] = "health-unverified"
    elif not core_matches:
        result["release_evidence"] = "private-api-unverified"
    elif not prelaunch_matches:
        result["release_evidence"] = "prelaunch-guard-unverified"
    elif "mismatch" in asset_results or html_result == "mismatch":
        result["release_evidence"] = "frontend-version-mismatch"
    elif frontend_matches and not backend_matches:
        result["release_evidence"] = "backend-version-unverified"
    elif frontend_matches and backend_matches and not journal_matches:
        result["release_evidence"] = "journal-version-unverified"
    elif frontend_matches and backend_matches and journal_matches and not search_matches:
        result["release_evidence"] = "search-metadata-unverified"
    elif frontend_matches and backend_matches and journal_matches and search_matches and not community_matches:
        result["release_evidence"] = "community-version-unverified"
    else:
        result["release_evidence"] = "unverified"
    REPORT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
