"""Read-only inventory for the known STAZHNO preview project.

Output is deliberately redacted: no resource IDs/names, addresses, environment
variables, API response bodies, credentials or raw exception messages.
Release provenance is limited to validated commit SHAs, fixed status values,
timestamps and whether the selected application's branch is main.
No create/update/delete calls, storage writes or paid-resource provisioning.
"""
from __future__ import annotations

from datetime import datetime, timezone
import http.client
import json
import math
import os
import re
import ssl


HOST = "api.timeweb.cloud"
APP = "opytno-production"
PROJECT = "Общий проект"
MAX_RESPONSE = 2 * 1024 * 1024
UUID_PATTERN = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
APP_STATUSES = frozenset({"active", "paused", "no_paid", "deploy", "failure", "startup_error", "new", "reboot"})
DEPLOY_STATUSES = frozenset({
    "created", "started", "preparing_environment", "cloning_code", "installing_dependencies",
    "building_code", "checking_ssl_certs", "cleaning_up", "running_container", "stopping",
    "stopped", "failure", "success", "access_error",
})


class InventoryError(ValueError):
    pass


def get_json(token, path):
    if not re.fullmatch(
        r"/api/v1/(?:apps(?:/[1-9][0-9]{0,15}(?:/deploys\?limit=5)?)?"
        r"|projects(?:/[1-9][0-9]{0,15}/resources/(?:buckets|servers))?)", path
    ):
        raise InventoryError("Unsupported API path")
    connection = http.client.HTTPSConnection(HOST, timeout=15, context=ssl.create_default_context())
    try:
        connection.request("GET", path, headers={
            "Authorization": "Bearer " + token, "Accept": "application/json",
        })
        response = connection.getresponse()
        status = response.status
        if status != 200:
            return status, None
        raw = response.read(MAX_RESPONSE + 1)
        if len(raw) > MAX_RESPONSE:
            return status, None
        data = json.loads(raw)
        return status, data if isinstance(data, dict) else None
    except Exception:
        return None, None
    finally:
        connection.close()


def collection(payload, key):
    if not isinstance(payload, dict) or not isinstance(payload.get(key), list):
        raise InventoryError("Unknown API response structure")
    rows = payload[key]
    if not all(isinstance(row, dict) for row in rows):
        raise InventoryError("Invalid API collection")
    meta = payload.get("meta")
    total = meta.get("total") if isinstance(meta, dict) else None
    if type(total) is not int or total < len(rows):
        raise InventoryError("Unknown collection total")
    return rows, total


def project_id(rows, total, explicit):
    if explicit:
        if not re.fullmatch(r"[1-9][0-9]{0,15}", explicit):
            raise InventoryError("Invalid project ID")
        matches = [r for r in rows if str(r.get("id")) == explicit and r.get("name") == PROJECT]
    else:
        # Do not choose the default arbitrarily or inspect unrelated projects.
        if total != len(rows):
            raise InventoryError("Project list is incomplete")
        matches = [r for r in rows if r.get("name") == PROJECT]
    if len(matches) != 1:
        raise InventoryError("Expected project not uniquely identified")
    value = str(matches[0].get("id"))
    if not re.fullmatch(r"[1-9][0-9]{0,15}", value):
        raise InventoryError("Invalid project ID")
    return value


def commit_sha(value):
    return value.lower() if isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{40}", value) else None


def timestamp(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})", value
    ):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat()
    except ValueError:
        return None


def branch_is_main(app):
    # App v1 documents branch_name; App v2 documents branch. A conflicting
    # alias is negative evidence even when the other spelling says main.
    known = [app[key] for key in ("branch_name", "branch") if isinstance(app.get(key), str)]
    return all(value == "main" for value in known) if known else None


def history_app_identity(value, app_id):
    # The API permits string history IDs and currently returns UUIDs. No
    # documented mapping attributes a UUID to the app's numeric ID: unknown
    # must neither prove a successful deployment nor assert a foreign app.
    if value is None or (isinstance(value, str) and UUID_PATTERN.fullmatch(value)):
        return None
    return (type(value) is int or isinstance(value, str)) and str(value) == app_id


def identity_diagnostics(rows, app_id, app_sha):
    """Return only fixed enums/booleans for at most five history records.

    Numeric equivalence is diagnostic only. It never changes the literal
    identity comparison or makes a conflicting record acceptable.
    """
    first_id = str(rows[0].get("app_id")) if rows else None
    diagnostics = []
    for row in rows[:5]:
        value = row.get("app_id")
        numeric = None
        if value is None:
            form = "missing"
        elif type(value) is int:
            form = "integer"
            numeric = str(value) if 0 <= value < 10**32 else None
        elif type(value) is float and math.isfinite(value) and 0 <= value <= 2**53 - 1 and value.is_integer():
            form, numeric = "integral-float", str(int(value))
        elif isinstance(value, str) and re.fullmatch(r"[0-9]{1,32}", value):
            form, numeric = "decimal-string", value
        elif isinstance(value, str) and re.fullmatch(r"[0-9]{1,32}\.0{1,32}", value):
            form, numeric = "zero-fraction-decimal-string", value.split(".", 1)[0]
        elif isinstance(value, str) and UUID_PATTERN.fullmatch(value):
            form = "uuid-string"
        else:
            form = "other-string" if isinstance(value, str) else "other"
        diagnostics.append({
            "id_form": form,
            "literal_match": value is not None and str(value) == app_id,
            "decimal_equivalent": numeric is not None and int(numeric) == int(app_id),
            "same_id_as_first": str(value) == first_id,
            "same_app_commit": app_sha is not None and commit_sha(row.get("commit_sha")) == app_sha,
        })
    return diagnostics


def release_provenance(fetch, selected_app, result):
    """Read only the uniquely selected app; never serialize a provider object.

    The list response can omit deployment fields, so consult the documented
    app detail and recent deploys endpoints. The documented app commit_sha is
    the built revision; history and branch metadata supplement that evidence.
    """
    app_id = str(selected_app.get("id"))
    if not re.fullmatch(r"[1-9][0-9]{0,15}", app_id):
        return
    status, payload = fetch(f"/api/v1/apps/{app_id}")
    result["app_details_http"] = status
    app = payload.get("app") if isinstance(payload, dict) else None
    if status != 200 or not isinstance(app, dict) or app.get("name") != APP or str(app.get("id")) != app_id:
        return
    result["app_details_match"] = True
    result["app_commit_sha"] = commit_sha(app.get("commit_sha"))
    app_status = app.get("status")
    result["app_status"] = app_status if isinstance(app_status, str) and app_status in APP_STATUSES else None
    detail_branch_main = branch_is_main(app)
    # Missing detail metadata must not erase a conflicting list response.
    if result["app_branch_main"] is False or detail_branch_main is False:
        result["app_branch_main"] = False
    elif detail_branch_main is not None:
        result["app_branch_main"] = detail_branch_main
    # Do not publish arbitrary repository strings from a provider response.
    result["app_branch_name"] = (
        ("main" if result["app_branch_main"] else "other") if result["app_branch_main"] is not None else None
    )
    status, payload = fetch(f"/api/v1/apps/{app_id}/deploys?limit=5")
    result["deploys_http"] = status
    if status != 200:
        return
    rows = payload.get("deploys") if isinstance(payload, dict) else None
    # This app-scoped endpoint does not need optional collection totals.
    # Always retain an explicit identity conflict even when meta is omitted.
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return
    result["deploy_identity_diagnostics"] = identity_diagnostics(rows, app_id, result["app_commit_sha"])
    identities = [history_app_identity(row.get("app_id"), app_id) for row in rows]
    if any(identity is False for identity in identities):
        result["deploys_app_identity_match"] = False
        return
    result["deploys_app_identity_match"] = (
        True if rows and all(identity is True for identity in identities) else None
    )
    if len(rows) > 5:
        return
    for row, identity in zip(rows, identities):
        # Only attributable history may supply positive deployment evidence.
        if identity is not True:
            continue
        deploy_status = row.get("status")
        result["recent_deploys"].append({
            "commit_sha": commit_sha(row.get("commit_sha")),
            "status": deploy_status if isinstance(deploy_status, str) and deploy_status in DEPLOY_STATUSES else None,
            "started_at": timestamp(row.get("started_at")),
            "ended_at": timestamp(row.get("ended_at")),
        })
    result["matching_successful_deploy"] = any(
        row["commit_sha"] is not None and row["commit_sha"] == result["app_commit_sha"]
        and row["status"] == "success" and row["started_at"] is not None
        and row["ended_at"] is not None and row["ended_at"] >= row["started_at"]
        for row in result["recent_deploys"]
    )


def inventory(fetch, explicit_project=""):
    result = {
        "projects_http": None, "project_selected": False,
        "apps_http": None, "target_app_found": False,
        "app_branch_main": None, "app_auto_deploy": None,
        "app_cpu_cores": None, "app_ram_mb": None,
        "app_details_http": None, "app_details_match": False,
        "app_commit_sha": None, "app_status": None, "app_branch_name": None,
        "deploys_http": None, "deploys_app_identity_match": None,
        "deploy_identity_diagnostics": [],
        "recent_deploys": [], "matching_successful_deploy": False,
        "s3_http": None, "s3_resources_present": None,
        "servers_http": None, "server_resources_present": None,
    }
    status, projects = fetch("/api/v1/projects")
    result["projects_http"] = status
    try:
        rows, total = collection(projects, "projects")
        selected = project_id(rows, total, explicit_project)
    except InventoryError:
        return result
    result["project_selected"] = True
    status, apps = fetch("/api/v1/apps")
    result["apps_http"] = status
    try:
        rows, total = collection(apps, "apps")
        matches = [row for row in rows if row.get("name") == APP]
        if len(matches) == 1 and total == len(rows):
            app = matches[0]
            result["target_app_found"] = True
            result["app_branch_main"] = branch_is_main(app)
            auto = app.get("is_auto_deploy")
            result["app_auto_deploy"] = auto if type(auto) is bool else None
            config = app.get("configuration")
            if isinstance(config, dict):
                for dest, field, maximum in (("app_cpu_cores", "cpu", 256), ("app_ram_mb", "ram", 1048576)):
                    value = config.get(field)
                    if type(value) is int and 1 <= value <= maximum:
                        result[dest] = value
            release_provenance(fetch, app, result)
    except InventoryError:
        pass
    # Project selection has already been validated. App lookup and project
    # resource permissions are independent; retain partial diagnostics.
    for label, suffix, key, presence in (
        ("s3_http", "buckets", "buckets", "s3_resources_present"),
        ("servers_http", "servers", "servers", "server_resources_present"),
    ):
        status, payload = fetch(f"/api/v1/projects/{selected}/resources/{suffix}")
        result[label] = status
        try:
            _, total = collection(payload, key)
            result[presence] = total > 0
        except InventoryError:
            pass
    return result


def complete(report):
    return (
        report["project_selected"] and report["target_app_found"]
        and all(report[key] == 200 for key in ("projects_http", "apps_http", "s3_http", "servers_http"))
        and all(report[key] is not None for key in ("s3_resources_present", "server_resources_present"))
    )


def provenance_complete(report):
    # App.commit_sha is documented as the revision the app was built from.
    # Some provider responses omit branch/history fields. They cannot replace
    # the required active, identity-matched app SHA or the expected-SHA check.
    # An explicitly different branch or application identity remains a blocker.
    return (
        report["target_app_found"] and report["app_details_http"] == 200
        and report["app_details_match"] and report["app_status"] == "active"
        and report["app_branch_main"] is not False and commit_sha(report["app_commit_sha"]) is not None
        and report["deploys_app_identity_match"] is not False
    )


def main():
    token = os.environ.get("TIMEWEB_CLOUD_TOKEN", "").strip()
    if not token or any(ord(ch) < 33 or ord(ch) > 126 for ch in token):
        print('{"error":"missing_or_invalid_environment_secret"}')
        return 1
    expected_value = os.environ.get("EXPECTED_RELEASE_SHA", "").strip()
    expected_sha = commit_sha(expected_value)
    if expected_sha is None:
        print('{"error":"missing_or_invalid_expected_release_sha"}')
        return 1
    try:
        report = inventory(lambda path: get_json(token, path), os.environ.get("PROJECT_ID", "").strip())
        # Release strings are independently validated SHAs, enums and UTC timestamps.
        # Never serialize provider response objects, unknown strings, IDs or errors.
        verified = provenance_complete(report)
        expected_match = report["app_commit_sha"] == expected_sha
        print(json.dumps({"complete": complete(report), "release_provenance_verified": verified,
                          "expected_release_sha": expected_sha, "expected_sha_match": expected_match,
                          **report}, separators=(",", ":")))
        return 0 if complete(report) and verified and expected_match else 1
    except Exception:
        print('{"error":"inventory_failed"}')
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
