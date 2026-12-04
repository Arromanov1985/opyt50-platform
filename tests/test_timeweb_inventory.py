import pytest
import json

from scripts.timeweb_inventory import inventory, complete, provenance_complete, get_json, InventoryError
from scripts import timeweb_inventory


PROJECTS = {"projects": [{"name": "Общий проект", "id": 17, "description": "private"}],
            "meta": {"total": 1}}
APPS = {"apps": [{"name": "opytno-production", "branch_name": "main",
                  "is_auto_deploy": True, "configuration": {"cpu": 2, "ram": 2048},
                  "id": 84, "envs": {"DATABASE_URL": "sensitive-fixture"}, "ip": "private"}],
        "meta": {"total": 1}}
SHA = "a" * 40
UUID_APP_ID = "123e4567-e89b-12d3-a456-426614174000"
APP_DETAIL = {"app": {**APPS["apps"][0], "commit_sha": SHA, "status": "active"}}
DEPLOYS = {"deploys": [{"app_id": "84", "id": "private", "commit_sha": SHA,
                        "status": "success", "started_at": "2026-12-04T06:01:00Z",
                        "ended_at": "2026-12-04T06:02:00Z", "commit_msg": "sensitive-fixture"}],
           "meta": {"total": 1}}


def run(overrides=None, explicit=""):
    responses = {
        "/api/v1/projects": (200, PROJECTS),
        "/api/v1/apps": (200, APPS),
        "/api/v1/apps/84": (200, APP_DETAIL),
        "/api/v1/apps/84/deploys?limit=5": (200, DEPLOYS),
        "/api/v1/projects/17/resources/buckets": (200, {"buckets": [], "meta": {"total": 0}}),
        "/api/v1/projects/17/resources/servers": (200, {"servers": [{"name": "private", "ip": "private"}],
                                                          "meta": {"total": 1}}),
    }
    responses.update(overrides or {})
    calls = []

    def fetch(path):
        calls.append(path)
        return responses[path]

    return inventory(fetch, explicit), calls


def test_scoped_inventory_does_not_emit_sensitive_fields():
    report, calls = run()
    assert complete(report)
    assert report["app_cpu_cores"] == 2 and report["app_ram_mb"] == 2048
    assert report["app_branch_main"] and report["app_auto_deploy"]
    assert report["s3_resources_present"] is False
    assert report["server_resources_present"] is True
    assert calls == ["/api/v1/projects", "/api/v1/apps",
                     "/api/v1/apps/84", "/api/v1/apps/84/deploys?limit=5",
                     "/api/v1/projects/17/resources/buckets",
                     "/api/v1/projects/17/resources/servers"]
    assert "private" not in str(report) and "sensitive-fixture" not in str(report)
    assert provenance_complete(report)
    assert report["app_commit_sha"] == SHA
    assert report["app_status"] == "active"
    assert report["app_branch_name"] == "main"
    assert report["recent_deploys"][0]["ended_at"] == "2026-12-04T06:02:00+00:00"


def test_permission_denial_is_unknown_not_absence():
    report, _ = run({"/api/v1/projects/17/resources/buckets": (403, None)})
    assert not complete(report)
    assert report["s3_http"] == 403 and report["s3_resources_present"] is None
    assert report["server_resources_present"] is True


def test_unknown_project_does_not_probe_other_projects():
    report, calls = run(explicit="99")
    assert not complete(report)
    assert calls == ["/api/v1/projects"]


def test_incomplete_projects_or_duplicate_app_do_not_select_implicitly():
    report, calls = run({"/api/v1/projects": (200, {**PROJECTS, "meta": {"total": 2}})})
    assert not complete(report) and len(calls) == 1
    report, calls = run({"/api/v1/apps": (200, {"apps": APPS["apps"] * 2, "meta": {"total": 2}})})
    assert not complete(report) and len(calls) == 4
    assert report["s3_resources_present"] is False
    assert report["server_resources_present"] is True


def test_invalid_resource_schema_is_unknown():
    report, _ = run({"/api/v1/projects/17/resources/servers": (200, {"servers": []})})
    assert not complete(report)
    assert report["server_resources_present"] is None


def test_unsupported_app_fields_are_not_printed():
    app = {**APPS["apps"][0], "configuration": {"cpu": "private", "ram": True},
           "is_auto_deploy": "private", "branch_name": 42}
    report, _ = run({"/api/v1/apps": (200, {"apps": [app], "meta": {"total": 1}}),
                     "/api/v1/apps/84": (200, {"app": app})})
    assert complete(report)
    assert all(report[key] is None for key in
               ("app_cpu_cores", "app_ram_mb", "app_auto_deploy", "app_branch_main"))


def test_app_access_denial_does_not_hide_project_inventory():
    report, calls = run({"/api/v1/apps": (403, None)})
    assert not complete(report)
    assert report["apps_http"] == 403
    assert report["target_app_found"] is False
    assert report["s3_http"] == report["servers_http"] == 200
    assert report["s3_resources_present"] is False
    assert report["server_resources_present"] is True
    assert len(calls) == 4


@pytest.mark.parametrize("override", [
    {"/api/v1/apps/84": (403, None)},
    {"/api/v1/apps/84": (200, {"app": {**APP_DETAIL["app"], "status": "deploy"}})},
    {"/api/v1/apps/84": (200, {"app": {**APP_DETAIL["app"], "status": "failure"}})},
    {"/api/v1/apps/84": (200, {"app": {**APP_DETAIL["app"], "commit_sha": "b" * 40}})},
    {"/api/v1/apps/84": (200, {"app": {**APP_DETAIL["app"], "commit_sha": None}})},
    {"/api/v1/apps/84": (200, {"app": {**APP_DETAIL["app"], "branch_name": "other"}})},
    {"/api/v1/apps/84": (200, {"app": {**APP_DETAIL["app"], "id": 99}})},
    {"/api/v1/apps/84/deploys?limit=5": (200, {"deploys": [
        {**DEPLOYS["deploys"][0], "app_id": "99"}], "meta": {"total": 1}})},
])
def test_missing_or_conflicting_primary_evidence_never_confirms_expected_release(monkeypatch, capsys, override):
    report, _ = run(override)
    assert complete(report)  # Infrastructure access does not prove deployment provenance.
    monkeypatch.setenv("TIMEWEB_CLOUD_TOKEN", "synthetic-token")
    monkeypatch.setenv("EXPECTED_RELEASE_SHA", SHA)
    monkeypatch.setattr(timeweb_inventory, "inventory", lambda *args: report)
    assert timeweb_inventory.main() == 1
    payload = json.loads(capsys.readouterr().out)
    assert not (payload["release_provenance_verified"] and payload["expected_sha_match"])


@pytest.mark.parametrize("override", [
    {"/api/v1/apps/84": (200, {"app": {**APP_DETAIL["app"], "branch_name": None}}),
     "/api/v1/apps/84/deploys?limit=5": (200, {"deploys": []})},
    {"/api/v1/apps/84/deploys?limit=5": (403, None)},
    {"/api/v1/apps/84/deploys?limit=5": (200, {"deploys": [
        {**DEPLOYS["deploys"][0], "ended_at": None}], "meta": {"total": 1}})},
])
def test_absent_optional_metadata_requires_active_app_identity_and_exact_expected_sha(monkeypatch, capsys, override):
    report, _ = run(override)
    assert provenance_complete(report)
    assert not report["matching_successful_deploy"]
    monkeypatch.setenv("TIMEWEB_CLOUD_TOKEN", "synthetic-token")
    monkeypatch.setenv("EXPECTED_RELEASE_SHA", SHA)
    monkeypatch.setattr(timeweb_inventory, "inventory", lambda *args: report)
    assert timeweb_inventory.main() == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["expected_sha_match"] is True
    monkeypatch.setenv("EXPECTED_RELEASE_SHA", "b" * 40)
    assert timeweb_inventory.main() == 1
    assert json.loads(capsys.readouterr().out)["expected_sha_match"] is False


def test_provenance_fields_cannot_echo_unvalidated_provider_values():
    app = {**APP_DETAIL["app"], "commit_sha": "sensitive-fixture",
           "status": "private", "branch_name": "sensitive-fixture"}
    deploy = {**DEPLOYS["deploys"][0], "commit_sha": "sensitive-fixture",
              "status": "private", "started_at": "sensitive-fixture",
              "ended_at": "2026-99-99T06:02:00Z"}
    report, _ = run({"/api/v1/apps/84": (200, {"app": app}),
                     "/api/v1/apps/84/deploys?limit=5": (200, {"deploys": [deploy], "meta": {"total": 1}})})
    assert not provenance_complete(report)
    assert report["app_branch_name"] == "other"
    assert all(value is None for value in report["recent_deploys"][0].values())
    assert "private" not in str(report) and "sensitive-fixture" not in str(report)


def test_mismatched_application_detail_stops_further_application_reads():
    report, calls = run({"/api/v1/apps/84": (200, {"app": {**APP_DETAIL["app"], "name": "other"}})})
    assert not provenance_complete(report)
    assert "/api/v1/apps/84/deploys?limit=5" not in calls
    assert report["app_commit_sha"] is None


def test_missing_detail_branch_does_not_erase_conflicting_app_list_branch():
    app = {**APPS["apps"][0], "branch_name": "other"}
    detail = {key: value for key, value in APP_DETAIL["app"].items() if key != "branch_name"}
    report, _ = run({"/api/v1/apps": (200, {"apps": [app], "meta": {"total": 1}}),
                     "/api/v1/apps/84": (200, {"app": detail})})
    assert report["app_branch_main"] is False
    assert report["app_branch_name"] == "other"
    assert not provenance_complete(report)


def test_missing_history_meta_does_not_hide_explicit_wrong_application():
    report, _ = run({"/api/v1/apps/84/deploys?limit=5": (200, {"deploys": [
        {**DEPLOYS["deploys"][0], "app_id": "99"}]})})
    assert report["deploys_app_identity_match"] is False
    assert not provenance_complete(report)


@pytest.mark.parametrize("value,form,literal,numeric,accepted", [
    ("84", "decimal-string", True, True, True),
    (84, "integer", True, True, True),
    (84.0, "integral-float", False, True, False),
    ("84.0", "zero-fraction-decimal-string", False, True, False),
    (84.5, "other", False, False, False),
    ("84.5", "other-string", False, False, False),
    (True, "other", False, False, False),
    (float("inf"), "other", False, False, False),
    (float("-inf"), "other", False, False, False),
    (float("nan"), "other", False, False, False),
    (float(2**53), "other", False, False, False),
    ("８４", "other-string", False, False, False),
    ("0" * 33 + "84.0", "other-string", False, False, False),
    ("84." + "0" * 33, "other-string", False, False, False),
    ("084", "decimal-string", False, True, False),
    ("99", "decimal-string", False, False, False),
    (UUID_APP_ID, "uuid-string", False, False, True),
    ("123e4567-e89b-12d3-a456-42661417400z", "other-string", False, False, False),
    ("sensitive-fixture", "other-string", False, False, False),
    (None, "missing", False, False, True),
    ({"private": "sensitive-fixture"}, "other", False, False, False),
])
def test_identity_diagnostics_do_not_change_acceptance_or_reveal_values(value, form, literal, numeric, accepted):
    report, _ = run({"/api/v1/apps/84/deploys?limit=5": (200, {"deploys": [
        {**DEPLOYS["deploys"][0], "app_id": value}]})})
    diagnostics = report["deploy_identity_diagnostics"]
    assert diagnostics == [{"id_form": form, "literal_match": literal, "decimal_equivalent": numeric,
                            "same_id_as_first": True, "same_app_commit": True}]
    assert provenance_complete(report) is accepted
    if form in {"uuid-string", "missing"}:
        assert report["deploys_app_identity_match"] is None
        assert report["recent_deploys"] == []
        assert report["matching_successful_deploy"] is False
    output = json.dumps(diagnostics)
    assert "sensitive-fixture" not in output and "123e4567" not in output
    assert all(type(v) is bool for k, v in diagnostics[0].items() if k != "id_form")


@pytest.mark.parametrize("prefix_id", ["84", UUID_APP_ID])
def test_diagnostics_bound_output_but_keep_conflicts_beyond_five_records(prefix_id):
    rows = [{**DEPLOYS["deploys"][0], "app_id": prefix_id}] * 5 + [{**DEPLOYS["deploys"][0], "app_id": "99"}]
    report, _ = run({"/api/v1/apps/84/deploys?limit=5": (200, {"deploys": rows})})
    assert len(report["deploy_identity_diagnostics"]) == 5
    assert report["deploys_app_identity_match"] is False
    assert not provenance_complete(report)


def test_diagnostics_distinguish_mixed_ids_and_current_commit_without_printing_them():
    rows = [DEPLOYS["deploys"][0], {**DEPLOYS["deploys"][0], "app_id": "99", "commit_sha": "b" * 40}]
    report, _ = run({"/api/v1/apps/84/deploys?limit=5": (200, {"deploys": rows})})
    first, second = report["deploy_identity_diagnostics"]
    assert first["same_id_as_first"] and first["same_app_commit"]
    assert not second["same_id_as_first"] and not second["same_app_commit"]
    assert not provenance_complete(report)
    assert "b" * 40 not in json.dumps(report["deploy_identity_diagnostics"])


@pytest.mark.parametrize("path", [
    "/api/v1/apps/84/deploy", "/api/v1/apps/84/logs", "/api/v1/apps/84/envs",
    "/api/v1/apps/84/deploys?limit=5&other=1", "/api/v1/apps/../projects",
    "https://example.invalid/api/v1/apps", "/api/v1/projects/99",
])
def test_request_allowlist_rejects_unneeded_endpoints_before_using_token(path):
    with pytest.raises(InventoryError):
        get_json("synthetic-token", path)


@pytest.mark.parametrize("expected,exit_code", [(SHA, 0), ("b" * 40, 1)])
@pytest.mark.parametrize("history_id", ["84", UUID_APP_ID])
def test_main_checks_expected_commit_not_just_any_successful_release(monkeypatch, capsys, expected, exit_code, history_id):
    report, _ = run({"/api/v1/apps/84/deploys?limit=5": (200, {"deploys": [
        {**DEPLOYS["deploys"][0], "app_id": history_id}]})})
    monkeypatch.setenv("TIMEWEB_CLOUD_TOKEN", "synthetic-token")
    monkeypatch.setenv("EXPECTED_RELEASE_SHA", expected)
    monkeypatch.setattr(timeweb_inventory, "inventory", lambda *args: report)
    assert timeweb_inventory.main() == exit_code
    output = capsys.readouterr().out
    assert "synthetic-token" not in output
    payload = json.loads(output)
    assert payload["release_provenance_verified"] is True
    assert payload["expected_release_sha"] == expected
    assert payload["expected_sha_match"] is (exit_code == 0)


@pytest.mark.parametrize("expected", ["", "not-a-commit"])
def test_main_requires_valid_expected_sha_before_any_api_read(monkeypatch, capsys, expected):
    monkeypatch.setenv("TIMEWEB_CLOUD_TOKEN", "synthetic-token")
    monkeypatch.setenv("EXPECTED_RELEASE_SHA", expected)
    monkeypatch.setattr(timeweb_inventory, "inventory", lambda *args: pytest.fail("must not call provider"))
    assert timeweb_inventory.main() == 1
    assert json.loads(capsys.readouterr().out) == {"error": "missing_or_invalid_expected_release_sha"}


@pytest.mark.parametrize("override", [
    {"/api/v1/apps": (403, None)},
    {"/api/v1/apps": (200, {"apps": APPS["apps"] * 2, "meta": {"total": 2}})},
    {"/api/v1/apps/84": (403, None)},
    {"/api/v1/apps/84": (200, {"app": {**APP_DETAIL["app"], "id": 99}})},
    {"/api/v1/apps/84": (200, {"app": {**APP_DETAIL["app"], "name": "other"}})},
    {"/api/v1/apps/84": (200, {"app": {**APP_DETAIL["app"], "status": "deploy"}})},
    {"/api/v1/apps/84": (200, {"app": {**APP_DETAIL["app"], "commit_sha": None}})},
    {"/api/v1/apps/84": (200, {"app": {**APP_DETAIL["app"], "commit_sha": "b" * 40}})},
    {"/api/v1/apps/84": (200, {"app": {**APP_DETAIL["app"], "branch": "other"}})},
])
def test_unknown_uuid_history_cannot_compensate_for_failed_primary_evidence(monkeypatch, capsys, override):
    report, _ = run({"/api/v1/apps/84/deploys?limit=5": (200, {"deploys": [
        {**DEPLOYS["deploys"][0], "app_id": UUID_APP_ID}]}), **override})
    assert report["matching_successful_deploy"] is False
    monkeypatch.setenv("TIMEWEB_CLOUD_TOKEN", "synthetic-token")
    monkeypatch.setenv("EXPECTED_RELEASE_SHA", SHA)
    monkeypatch.setattr(timeweb_inventory, "inventory", lambda *args: report)
    assert timeweb_inventory.main() == 1
    payload = json.loads(capsys.readouterr().out)
    assert not (payload["complete"] and payload["release_provenance_verified"] and payload["expected_sha_match"])


def test_only_attributed_numeric_history_can_confirm_a_successful_deployment():
    uuid_row = {**DEPLOYS["deploys"][0], "app_id": UUID_APP_ID}
    old_numeric = {**DEPLOYS["deploys"][0], "commit_sha": "b" * 40}
    report, _ = run({"/api/v1/apps/84/deploys?limit=5": (200, {"deploys": [uuid_row, old_numeric]})})
    assert report["deploys_app_identity_match"] is None
    assert report["matching_successful_deploy"] is False
    assert len(report["recent_deploys"]) == 1
    assert report["recent_deploys"][0]["commit_sha"] == "b" * 40
    report, _ = run({"/api/v1/apps/84/deploys?limit=5": (200, {"deploys": [uuid_row, DEPLOYS["deploys"][0]]})})
    assert report["deploys_app_identity_match"] is None
    assert report["matching_successful_deploy"] is True


@pytest.mark.parametrize("list_aliases,detail_aliases,main", [
    ({"branch": "main"}, {"branch": "main"}, True),
    ({"branch": "main"}, {}, True),
    ({}, {"branch": "main"}, True),
    ({"branch_name": "main", "branch": "other"}, {"branch": "main"}, False),
    ({"branch": "other"}, {"branch_name": "main"}, False),
    ({"branch_name": "main"}, {"branch_name": "main", "branch": "other"}, False),
    ({"branch": "main"}, {"branch_name": "other", "branch": "main"}, False),
    ({"branch": "other"}, {}, False),
])
def test_documented_branch_aliases_preserve_any_explicit_conflict(list_aliases, detail_aliases, main):
    app = {k: v for k, v in APPS["apps"][0].items() if k != "branch_name"}
    detail = {k: v for k, v in APP_DETAIL["app"].items() if k != "branch_name"}
    report, _ = run({"/api/v1/apps": (200, {"apps": [{**app, **list_aliases}], "meta": {"total": 1}}),
                     "/api/v1/apps/84": (200, {"app": {**detail, **detail_aliases}})})
    assert report["app_branch_main"] is main
    assert provenance_complete(report) is main
