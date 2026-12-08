"""Strictly allowlisted personal account snapshot for authenticated users.

Deliberately not a complete statutory Art.14 disclosure: other processors,
backups, recipients, retention and manual identification remain in the legal
rights-request workflow. Never dump whole tables or password/session secrets.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json

MAX_SECTION_ROWS = 2000


def _list_owned(db, sql: str, owner_id: int) -> tuple[list[dict], bool]:
    """One caller-supplied owner filter, fixed SQL, bounded response."""
    rows = db.execute(sql + " LIMIT ?", (owner_id, MAX_SECTION_ROWS + 1)).fetchall()
    truncated = len(rows) > MAX_SECTION_ROWS
    return [dict(row) for row in rows[:MAX_SECTION_ROWS]], truncated


def _single(db, sql: str, owner_id: int) -> dict | None:
    row = db.execute(sql, (owner_id,)).fetchone()
    return dict(row) if row is not None else None


def _safe_json_list(raw: str | None) -> list:
    try:
        parsed = json.loads(raw or "[]")
    except (ValueError, TypeError):
        parsed = []
    return parsed if isinstance(parsed, list) else []


def build_personal_data_snapshot(db, user_id: int) -> dict:
    """User-owned fields only; no unbounded or cross-account private joins."""
    account = _single(
        db,
        "SELECT id,name,email,phone,role,created_at FROM users WHERE id=?",
        user_id,
    )
    if account is None:
        raise ValueError("Account not found")
    role = account["role"]
    data = {
        "export_format": "stazhno-self-service-v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "scope": "account-owned data; not a full response under personal-data law",
        "account": account,
        "account_status": _single(
            db,
            "SELECT status,email_verified FROM account_controls WHERE user_id=?",
            user_id,
        ),
        "sections": {},
        "truncated_sections": [],
        "excluded": [
            "password hashes, login sessions, access and recovery tokens",
            "other participants' personal details and contacts",
            "internal security and administration records",
            "provider-held logs and backups; address these through the operator",
        ],
    }

    def section(name: str, sql: str) -> None:
        rows, incomplete = _list_owned(db, sql, user_id)
        data["sections"][name] = rows
        if incomplete:
            data["truncated_sections"].append(name)

    section(
        "contract_acceptances",
        """SELECT terms_version,privacy_version,accepted_at,evidence_method
           FROM legal_acceptance_records WHERE user_id=?
           ORDER BY accepted_at DESC""",
    )
    section(
        "privacy_requests",
        """SELECT kind,status,submitted_at,updated_at,closed_at,closure_reason
           FROM privacy_rights_requests WHERE user_id=?
           ORDER BY submitted_at DESC""",
    )
    if role in {"candidate", "employer"}:
        section(
            "my_community_read_state",
            """SELECT connection_id,through_message_id,through_created_at
               FROM community_read_state WHERE user_id=? ORDER BY through_created_at DESC,connection_id""",
        )
    if role in {"candidate", "employer"}:
        section(
            "my_community_saved_entries",
            """SELECT entry_id,created_at FROM community_saved_entries WHERE user_id=?
               ORDER BY created_at DESC,entry_id""",
        )
        section(
            "my_community_discovery_preferences",
            """SELECT keyword,city,focus,updated_at FROM community_discovery_preferences
               WHERE user_id=?""",
        )
        section(
            "my_community_follows",
            """SELECT p.public_id,f.created_at FROM community_feed_follows f
               JOIN community_profiles p ON p.user_id=f.target_id
               WHERE f.follower_id=? ORDER BY f.created_at DESC,p.public_id""",
        )
        section(
            "my_community_feed_alert_reads",
            """SELECT entry_id,read_at FROM community_feed_alert_reads
               WHERE user_id=? ORDER BY read_at DESC,entry_id""",
        )
        section(
            "my_community_feed_reports",
            """SELECT id,entry_id,reason,details,status,created_at,reviewed_at
               FROM community_feed_reports WHERE reporter_id=?
               ORDER BY created_at DESC,id DESC""",
        )
    if role == "candidate":
        section(
            "my_question_thanks_sent",
            """SELECT t.answer_id,answer.parent_id AS question_id,t.created_at
               FROM community_question_thanks t JOIN community_feed_entries answer ON answer.id=t.answer_id
               JOIN community_feed_entries question ON question.id=answer.parent_id
               WHERE question.author_id=? ORDER BY t.created_at DESC,t.answer_id""",
        )
        section(
            "my_question_thanks_received",
            """SELECT t.answer_id,answer.parent_id AS question_id,t.created_at
               FROM community_question_thanks t JOIN community_feed_entries answer ON answer.id=t.answer_id
               WHERE answer.author_id=? ORDER BY t.created_at DESC,t.answer_id""",
        )
        section(
            "my_today_preferences",
            "SELECT goals_json,updated_at FROM community_today_preferences WHERE user_id=?",
        )
        for item in data["sections"]["my_today_preferences"]:
            item["goals"] = _safe_json_list(item.pop("goals_json"))
        section(
            "my_written_recommendations",
            """SELECT id,connection_id,skill,context,body,status,version,author_consent_at,
                      recipient_consent_at,consent_version,moderation_reason,created_at,updated_at,published_at
               FROM community_recommendations WHERE author_id=? ORDER BY created_at DESC,id DESC""",
        )
        section(
            "my_received_recommendations",
            """SELECT id,connection_id,skill,context,body,status,version,author_consent_at,
                      recipient_consent_at,consent_version,moderation_reason,created_at,updated_at,published_at
               FROM community_recommendations WHERE recipient_id=? ORDER BY created_at DESC,id DESC""",
        )
        section(
            "my_community_portfolio",
            """SELECT id,kind,title,period,contribution,result,status,version,consent_at,consent_version,
                      moderation_reason,created_at,updated_at,published_at
               FROM community_portfolio_entries WHERE user_id=? ORDER BY created_at DESC,id DESC""",
        )
        section(
            "my_community_opportunities",
            """SELECT o.entry_id,o.intent,o.meeting_format,o.commitment
               FROM community_opportunities o JOIN community_feed_entries f ON f.id=o.entry_id
               WHERE f.author_id=? ORDER BY f.created_at DESC,f.id DESC""",
        )
        section(
            "my_academy_media",
            """SELECT m.id,m.course_slug,m.course_version,m.kind,m.content_type,m.byte_count,
                      m.sha256,m.state,m.created_at,m.updated_at
               FROM academy_media m JOIN academy_courses a ON a.slug=m.course_slug
               WHERE a.owner_id=? ORDER BY m.created_at DESC,m.id""",
        )
        section(
            "my_academy_media_renditions",
            """SELECT r.id,r.media_id,r.position,r.content_type,r.byte_count,r.duration_ms,
                      r.state,r.created_at,r.updated_at
               FROM academy_media_renditions r JOIN academy_media m ON m.id=r.media_id
               JOIN academy_courses a ON a.slug=m.course_slug
               WHERE a.owner_id=? ORDER BY r.media_id,r.position""",
        )
        section(
            "my_academy_courses",
            """SELECT slug,draft_json,published_json,state,version,consent_at,pending_profile_version,
                      published_profile_version,published_consent_at,moderation_reason,created_at,updated_at,published_at
               FROM academy_courses WHERE owner_id=? ORDER BY updated_at DESC,slug""",
        )
        section(
            "my_author_articles",
            """SELECT id,kind,title,description,body_text,topics_json,status,version,
                      consent_at,consent_version,profile_content_version,moderation_reason,
                      created_at,updated_at,published_at
               FROM community_author_articles WHERE user_id=? ORDER BY updated_at DESC,id DESC""",
        )
        section(
            "my_community_meetings",
            """SELECT id,title,description,category,format,city,venue,starts_at,capacity,status,
                      version,consent_at,moderation_reason,created_at,updated_at
               FROM community_meetings WHERE organizer_id=? ORDER BY created_at DESC,id""",
        )
        section(
            "my_community_meeting_rsvps",
            """SELECT meeting_id,created_at FROM community_meeting_rsvps
               WHERE user_id=? ORDER BY created_at DESC,meeting_id""",
        )
        section(
            "my_community_groups",
            """SELECT group_slug,created_at FROM community_group_memberships
               WHERE user_id=? ORDER BY created_at DESC,group_slug""",
        )
        section(
            "my_community_feed",
            """SELECT f.id,f.parent_id,f.kind,f.title,f.body,f.status,f.consent_at,f.consent_version,
                      f.moderation_reason,f.created_at,f.updated_at,f.published_at,g.group_slug
               FROM community_feed_entries f LEFT JOIN community_group_posts g ON g.entry_id=COALESCE(f.parent_id,f.id)
               WHERE f.author_id=? ORDER BY f.created_at DESC,f.id DESC""",
        )
        data["candidate_profile"] = _single(
            db,
            """SELECT profession,city,skills,salary_min,schedule,employment,
                      about,is_active,updated_at
               FROM candidate_profiles WHERE user_id=?""",
            user_id,
        )
        resume = _single(
            db,
            """SELECT experience_years,education,achievements,work_history_json,updated_at
               FROM candidate_resume_details WHERE user_id=?""",
            user_id,
        )
        if resume:
            resume["work_history"] = _safe_json_list(resume.pop("work_history_json"))
        data["resume"] = resume
        qualifications = _single(
            db,
            """SELECT specializations,courses_json,updated_at
               FROM candidate_resume_qualifications WHERE user_id=?""",
            user_id,
        )
        if qualifications:
            qualifications["courses"] = _safe_json_list(qualifications.pop("courses_json"))
        data["additional_qualifications"] = qualifications
        section(
            "my_applications",
            """SELECT id,vacancy_id,status,created_at,updated_at
               FROM job_applications WHERE candidate_id=?
               ORDER BY created_at DESC,id DESC""",
        )
        section(
            "application_status_history",
            """SELECT ev.application_id,ev.event,ev.created_at
               FROM application_events ev
               JOIN job_applications a ON a.id=ev.application_id
               WHERE a.candidate_id=?
               ORDER BY ev.id DESC""",
        )
        section(
            "my_favorites",
            """SELECT vacancy_id,created_at
               FROM candidate_favorites WHERE candidate_id=?
               ORDER BY created_at DESC""",
        )
        section(
            "my_saved_searches",
            """SELECT search_key,q,city,salary_min,schedule,employment,
                      alerts_enabled,reviewed_ids_json,created_at,updated_at
               FROM candidate_saved_searches WHERE candidate_id=?
               ORDER BY created_at DESC,search_key""",
        )
        for item in data["sections"]["my_saved_searches"]:
            item["alerts_enabled"] = bool(item["alerts_enabled"])
            item["reviewed_vacancy_ids"] = _safe_json_list(item.pop("reviewed_ids_json"))
        section(
            "my_invitations",
            """SELECT id,vacancy_id,status,share_consent,contact_shared,
                      created_at,responded_at
               FROM invitations WHERE candidate_id=?
               ORDER BY created_at DESC,id DESC""",
        )
        section(
            "my_task_interests",
            """SELECT id,task_id,task_version,review_version,note,status,version,
                      discussion_consent_at,employer_consent_at,connection_id,created_at,updated_at
               FROM community_employer_task_interests WHERE candidate_id=? ORDER BY updated_at DESC,id DESC""",
        )
    elif role == "employer":
        data["company_profile"] = _single(
            db,
            "SELECT company_name,inn,verified FROM employer_profiles WHERE user_id=?",
            user_id,
        )
        data["public_company_description"] = _single(
            db,
            "SELECT about,updated_at FROM employer_public_profiles WHERE employer_id=?",
            user_id,
        )
        section(
            "my_vacancies",
            """SELECT id,title,city,salary_min,salary_max,schedule,employment,
                      skills,description,status,created_at
               FROM vacancies WHERE employer_id=?
               ORDER BY created_at DESC,id DESC""",
        )
        section(
            "my_vacancy_drafts",
            """SELECT id,fields_json,version,published_vacancy_id,updated_at
               FROM vacancy_drafts WHERE employer_id=?
               ORDER BY updated_at DESC,id DESC""",
        )
        section(
            "my_employer_tasks",
            """SELECT id,title,skills,problem,expected_result,meeting_format,commitment,city,terms,
                      state,version,created_at,updated_at
               FROM community_employer_tasks WHERE employer_id=? ORDER BY updated_at DESC,id DESC""",
        )
        section(
            "my_employer_task_reviews",
            """SELECT r.task_id,r.task_version,r.version,r.company_name,r.status,r.consent_at,
                      r.updated_at,r.reviewed_at,r.reason
               FROM community_employer_task_reviews r JOIN community_employer_tasks t ON t.id=r.task_id
               WHERE t.employer_id=? ORDER BY r.updated_at DESC,r.task_id DESC""",
        )
        section(
            "my_task_interest_decisions",
            """SELECT i.id,i.task_id,i.task_version,i.review_version,i.status,i.version,
                      i.employer_consent_at,i.connection_id,i.created_at,i.updated_at
               FROM community_employer_task_interests i JOIN community_employer_tasks t ON t.id=i.task_id
               WHERE t.employer_id=? ORDER BY i.updated_at DESC,i.id DESC""",
        )
        # Do not export candidate IDs, notes, contact details or applicant profiles.
        section(
            "my_invitation_actions",
            """SELECT id,vacancy_id,status,share_consent,contact_shared,
                      created_at,responded_at
               FROM invitations WHERE employer_id=?
               ORDER BY created_at DESC,id DESC""",
        )

    data["has_incomplete_sections"] = bool(data["truncated_sections"])
    return data
