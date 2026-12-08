import hashlib
import os
import secrets
from datetime import datetime, timedelta, timezone

import requests

from app.core.supabase_rest import DEFAULT_PREFER, SupabaseRestClient

SUPABASE_URL = os.getenv("SUPABASE_URL", "").rstrip("/")
SUPABASE_SERVICE_ROLE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
PASSWORD_ITERATIONS = int(os.getenv("PASSWORD_ITERATIONS", "600000"))


def _dt(dt):
    return dt.astimezone(timezone.utc).isoformat()


def _now_utc():
    return datetime.now(timezone.utc)


def _parse_dt(value):
    text = _clean(value)
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _compute_subscription_dates(subscription_days: int | None):
    if not subscription_days:
        return None, None
    start = _now_utc()
    end = start + timedelta(days=int(subscription_days))
    return _dt(start), _dt(end)


def is_account_expired(account: dict | None) -> bool:
    if not account:
        return False
    expires_at = _parse_dt(account.get("access_expires_at"))
    if not expires_at:
        return False
    return expires_at < _now_utc()


def get_subscription_state(account: dict | None) -> dict:
    if not account:
        return {
            "has_subscription": False,
            "is_expired": False,
            "access_expires_at": None,
            "subscription_started_at": None,
        }
    return {
        "has_subscription": bool(account.get("access_expires_at")),
        "is_expired": is_account_expired(account),
        "access_expires_at": account.get("access_expires_at"),
        "subscription_started_at": account.get("subscription_started_at"),
    }


def _rest_client() -> SupabaseRestClient:
    """Build from current settings so tests and runtime configuration stay isolated."""
    return SupabaseRestClient(SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY, requests)


def _get_many(table: str, params: dict | None = None):
    return _rest_client().get_many(table, params)


def _get_single(table: str, params: dict | None = None):
    rows = _get_many(table, params=params)
    return rows[0] if rows else None


def _post(table: str, payload: dict | list, params: dict | None = None, prefer: str = DEFAULT_PREFER):
    return _rest_client().post(table, payload, params, prefer)


def _patch(table: str, params: dict, payload: dict, prefer: str = "return=representation"):
    return _rest_client().patch(table, params, payload, prefer)


def _delete(table: str, params: dict):
    _rest_client().delete(table, params)
    return True


def _clean(value: str | None) -> str:
    return str(value or "").strip()


def normalize_email(email: str | None) -> str:
    return _clean(email).lower()


def tenant_id_from_email(email: str | None) -> str:
    return normalize_email(email)


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        _clean(password).encode("utf-8"),
        salt.encode("utf-8"),
        PASSWORD_ITERATIONS,
    ).hex()
    return f"pbkdf2_sha256${PASSWORD_ITERATIONS}${salt}${digest}"


def verify_password(password: str, password_hash: str) -> bool:
    try:
        algorithm, iterations, salt, digest = password_hash.split("$", 3)
    except ValueError:
        return False
    if algorithm != "pbkdf2_sha256":
        return False
    candidate = hashlib.pbkdf2_hmac(
        "sha256",
        _clean(password).encode("utf-8"),
        salt.encode("utf-8"),
        int(iterations),
    ).hex()
    return secrets.compare_digest(candidate, digest)


def create_tenant_account(email: str, password: str, display_name: str | None = None):
    clean_email = _clean(email).lower()
    if not clean_email or not _clean(password):
        raise ValueError("Email and password are required.")

    existing = get_tenant_account_by_email(clean_email)
    if existing:
        raise ValueError("A dashboard account with this email already exists.")

    tenant_id = "tenant_" + secrets.token_urlsafe(12)
    now = _dt(datetime.now(timezone.utc))
    payload = {
        "tenant_id": tenant_id,
        "email": clean_email,
        "display_name": _clean(display_name) or clean_email,
        "password_hash": hash_password(password),
        "created_at": now,
        "updated_at": now,
    }
    rows = _post("tenant_accounts", payload, prefer="return=representation") or []
    return rows[0] if rows else payload


def ensure_invited_tenant(tenant_id: str, display_name: str | None = None, email: str | None = None):
    clean_tenant_id = _clean(tenant_id)
    if not clean_tenant_id:
        raise ValueError("tenant_id is required.")

    existing = get_tenant_account_by_id(clean_tenant_id)
    if existing:
        updates = {}
        clean_name = _clean(display_name)
        clean_email = _clean(email).lower()
        if clean_name and clean_name != _clean(existing.get("display_name")):
            updates["display_name"] = clean_name
        if clean_email and clean_email != _clean(existing.get("email")).lower():
            updates["email"] = clean_email
        if updates:
            updates["updated_at"] = _dt(datetime.now(timezone.utc))
            rows = _patch("tenant_accounts", params={"tenant_id": f"eq.{clean_tenant_id}"}, payload=updates) or []
            return rows[0] if rows else existing
        return existing

    now = _dt(datetime.now(timezone.utc))
    clean_email = _clean(email).lower() or f"{clean_tenant_id}@invited.local"
    payload = {
        "tenant_id": clean_tenant_id,
        "email": clean_email,
        "display_name": _clean(display_name) or clean_tenant_id,
        "password_hash": "invite_only",
        "created_at": now,
        "updated_at": now,
    }
    rows = _post("tenant_accounts", payload, prefer="return=representation") or []
    return rows[0] if rows else payload


def get_tenant_account_by_email(email: str):
    return _get_single(
        "tenant_accounts",
        params={"email": f"eq.{normalize_email(email)}", "select": "*", "limit": "1"},
    )


def get_tenant_account_by_id(tenant_id: str):
    return _get_single(
        "tenant_accounts",
        params={"tenant_id": f"eq.{_clean(tenant_id)}", "select": "*", "limit": "1"},
    )


def list_tenant_accounts(include_deleted: bool = False):
    params = {
        "select": "tenant_id,email,display_name,status,added_at,disabled_at,deleted_at,updated_at,subscription_started_at,access_expires_at",
        "order": "added_at.desc",
    }
    if not include_deleted:
        params["deleted_at"] = "is.null"
    items = _get_many("tenant_accounts", params=params)
    for item in items:
        item["subscription"] = get_subscription_state(item)
    return items


def upsert_access_email(email: str, display_name: str | None = None, status: str = "active", subscription_days: int | None = None):
    clean_email = normalize_email(email)
    if not clean_email:
        raise ValueError("Email is required.")
    if status not in {"active", "disabled"}:
        raise ValueError("Status must be active or disabled.")

    existing = get_tenant_account_by_email(clean_email)
    now = _dt(datetime.now(timezone.utc))
    tenant_id = tenant_id_from_email(clean_email)
    subscription_started_at, access_expires_at = _compute_subscription_dates(subscription_days)
    if existing:
        payload = {
            "display_name": _clean(display_name) or existing.get("display_name") or clean_email,
            "status": status,
            "disabled_at": now if status == "disabled" else None,
            "deleted_at": None,
            "updated_at": now,
        }
        if subscription_days:
            payload["subscription_started_at"] = subscription_started_at
            payload["access_expires_at"] = access_expires_at
        rows = _patch("tenant_accounts", params={"email": f"eq.{clean_email}"}, payload=payload) or []
        result = rows[0] if rows else existing
        result["subscription"] = get_subscription_state(result)
        return result

    payload = {
        "tenant_id": tenant_id,
        "email": clean_email,
        "display_name": _clean(display_name) or clean_email,
        "password_hash": "access_managed",
        "status": status,
        "added_at": now,
        "disabled_at": now if status == "disabled" else None,
        "deleted_at": None,
        "subscription_started_at": subscription_started_at,
        "access_expires_at": access_expires_at,
        "created_at": now,
        "updated_at": now,
    }
    rows = _post("tenant_accounts", payload, prefer="return=representation") or []
    result = rows[0] if rows else payload
    result["subscription"] = get_subscription_state(result)
    return result


def set_access_email_status(email: str, status: str, subscription_days: int | None = None):
    clean_email = normalize_email(email)
    if status not in {"active", "disabled"}:
        raise ValueError("Status must be active or disabled.")
    existing = get_tenant_account_by_email(clean_email)
    if not existing or existing.get("deleted_at"):
        raise ValueError("Email not found.")
    now = _dt(datetime.now(timezone.utc))
    payload = {
        "status": status,
        "disabled_at": now if status == "disabled" else None,
        "updated_at": now,
    }
    if subscription_days:
        subscription_started_at, access_expires_at = _compute_subscription_dates(subscription_days)
        payload["subscription_started_at"] = subscription_started_at
        payload["access_expires_at"] = access_expires_at
    rows = _patch(
        "tenant_accounts",
        params={"email": f"eq.{clean_email}"},
        payload=payload,
    ) or []
    result = rows[0] if rows else existing
    result["subscription"] = get_subscription_state(result)
    return result


def delete_access_email(email: str):
    clean_email = normalize_email(email)
    existing = get_tenant_account_by_email(clean_email)
    if not existing:
        raise ValueError("Email not found.")
    purge_tenant_integrations(existing["tenant_id"])
    now = _dt(datetime.now(timezone.utc))
    rows = _patch(
        "tenant_accounts",
        params={"email": f"eq.{clean_email}"},
        payload={
            "status": "deleted",
            "deleted_at": now,
            "updated_at": now,
        },
    ) or []
    result = rows[0] if rows else existing
    result["subscription"] = get_subscription_state(result)
    return result


def ensure_allowed_tenant_by_email(email: str, display_name: str | None = None):
    clean_email = normalize_email(email)
    record = get_tenant_account_by_email(clean_email)
    if not record:
        raise ValueError("This email does not have access.")
    if record.get("deleted_at") or str(record.get("status") or "").lower() == "deleted":
        raise ValueError("This email was deleted from access.")
    if str(record.get("status") or "").lower() != "active":
        raise ValueError("This email is currently disabled.")
    if is_account_expired(record):
        raise ValueError("This subscription has expired.")

    if display_name and _clean(display_name) != _clean(record.get("display_name")):
        rows = _patch(
            "tenant_accounts",
            params={"email": f"eq.{clean_email}"},
            payload={"display_name": _clean(display_name), "updated_at": _dt(datetime.now(timezone.utc))},
        ) or []
        record = rows[0] if rows else record
    return record


def authenticate_tenant_account(email: str, password: str):
    account = get_tenant_account_by_email(email)
    if not account:
        return None
    if not verify_password(password, str(account.get("password_hash") or "")):
        return None
    return account


def update_tenant_meta_app(
    tenant_id: str,
    meta_app_id: str,
    meta_app_secret: str,
    meta_oauth_scopes: str | None = None,
    webhook_verify_token: str | None = None,
    webhook_callback_url: str | None = None,
):
    payload = {
        "tenant_id": _clean(tenant_id),
        "meta_app_id": _clean(meta_app_id),
        "meta_app_secret": _clean(meta_app_secret),
        "meta_oauth_scopes": _clean(meta_oauth_scopes),
        "webhook_verify_token": _clean(webhook_verify_token),
        "webhook_callback_url": _clean(webhook_callback_url),
        "updated_at": _dt(datetime.now(timezone.utc)),
    }
    params = {"on_conflict": "tenant_id"}
    rows = _post("tenant_meta_apps", payload, params=params, prefer="resolution=merge-duplicates,return=representation") or []
    return rows[0] if rows else payload


def get_tenant_meta_app(tenant_id: str):
    return _get_single(
        "tenant_meta_apps",
        params={"tenant_id": f"eq.{_clean(tenant_id)}", "select": "*", "limit": "1"},
    )


def get_tenant_meta_app_required(tenant_id: str):
    app = get_tenant_meta_app(tenant_id)
    if not app:
        raise ValueError("Meta app settings were not found for this tenant.")
    if not _clean(app.get("meta_app_id")) or not _clean(app.get("meta_app_secret")):
        raise ValueError("Meta app settings are incomplete for this tenant.")
    return app


def save_meta_connection(
    tenant_id: str,
    meta_user_id: str,
    meta_access_token: str,
    meta_user_name: str | None = None,
    granted_scopes: str | None = None,
    connection_mode: str = "oauth",
):
    params = {"on_conflict": "tenant_id,meta_user_id"}
    payload = {
        "tenant_id": _clean(tenant_id),
        "meta_user_id": _clean(meta_user_id),
        "meta_user_name": _clean(meta_user_name),
        "meta_access_token": _clean(meta_access_token),
        "connection_mode": _clean(connection_mode) or "oauth",
        "granted_scopes": _clean(granted_scopes),
        "updated_at": _dt(datetime.now(timezone.utc)),
    }
    rows = _post("meta_connections", payload, params=params, prefer="resolution=merge-duplicates,return=representation") or []
    return rows[0] if rows else payload


def get_meta_connection(meta_user_id: str, tenant_id: str | None = None):
    params = {
        "meta_user_id": f"eq.{_clean(meta_user_id)}",
        "select": "*",
        "limit": "1",
        "order": "updated_at.desc",
    }
    if tenant_id:
        params["tenant_id"] = f"eq.{_clean(tenant_id)}"
    return _get_single("meta_connections", params=params)


def get_latest_meta_connection():
    """Return newest saved Meta connection directly from meta_connections.

    Used as GPT fallback when no OAuth bearer/session is supplied.
    This avoids relying on tenant_accounts shape/status columns.
    """
    return _get_single(
        "meta_connections",
        params={
            "select": "*",
            "limit": "1",
            "order": "updated_at.desc",
        },
    )


def get_active_meta_connection_for_tenant(tenant_id: str):
    return _get_single(
        "meta_connections",
        params={
            "tenant_id": f"eq.{_clean(tenant_id)}",
            "select": "*",
            "limit": "1",
            "order": "updated_at.desc",
        },
    )


def find_meta_connection_by_access_token(access_token: str):
    return _get_single(
        "meta_connections",
        params={
            "meta_access_token": f"eq.{_clean(access_token)}",
            "select": "*",
            "limit": "1",
        },
    )


def set_selected_page(
    tenant_id: str,
    meta_user_id: str,
    page_id: str,
    page_name: str | None = None,
    page_access_token: str | None = None,
):
    rows = _patch(
        "meta_connections",
        params={
            "tenant_id": f"eq.{_clean(tenant_id)}",
            "meta_user_id": f"eq.{_clean(meta_user_id)}",
        },
        payload={
            "selected_page_id": _clean(page_id),
            "selected_page_name": _clean(page_name),
            "selected_page_access_token": _clean(page_access_token),
            "updated_at": _dt(datetime.now(timezone.utc)),
        },
    ) or []
    return rows[0] if rows else None


def get_meta_connection_for_selected_page(tenant_id: str, page_id: str):
    return _get_single(
        "meta_connections",
        params={
            "tenant_id": f"eq.{_clean(tenant_id)}",
            "selected_page_id": f"eq.{_clean(page_id)}",
            "select": "*",
            "limit": "1",
            "order": "updated_at.desc",
        },
    )


ALL_POSTS_COMMENT_RULE_POST_ID = "__all_posts__"


def create_comment_automation_rule(
    tenant_id: str,
    page_id: str,
    page_access_token: str,
    post_id: str,
    keyword: str | None = None,
    match_mode: str = "all_comments",
    public_reply_message: str | None = None,
    private_reply_message: str | None = None,
    hide_comment: bool = False,
    ad_scope: dict | None = None,
):
    ad_scope = ad_scope or {}
    payload = {
        "rule_id": "rule_" + secrets.token_urlsafe(12),
        "tenant_id": _clean(tenant_id),
        "page_id": _clean(page_id),
        "page_access_token": _clean(page_access_token),
        "post_id": _clean(post_id) or ALL_POSTS_COMMENT_RULE_POST_ID,
        "keyword": _clean(keyword),
        "match_mode": _clean(match_mode) or "all_comments",
        "public_reply_message": _clean(public_reply_message),
        "private_reply_message": _clean(private_reply_message),
        "hide_comment": bool(hide_comment),
        "ad_id": _clean(ad_scope.get("ad_id")),
        "ad_name": _clean(ad_scope.get("ad_name")),
        "creative_id": _clean(ad_scope.get("creative_id")),
        "creative_name": _clean(ad_scope.get("creative_name")),
        "effective_object_story_id": _clean(ad_scope.get("effective_object_story_id")),
        "trusted_post_ids": ad_scope.get("trusted_post_ids") or [],
        "auto_link_ad_variants": bool(ad_scope.get("ad_id")),
        "enabled": True,
        "updated_at": _dt(datetime.now(timezone.utc)),
    }
    rows = _post("comment_automation_rules", payload, prefer="return=representation") or []
    return rows[0] if rows else payload


def list_comment_automation_rules(tenant_id: str, page_id: str | None = None, post_id: str | None = None, enabled: bool | None = None):
    params = {
        "tenant_id": f"eq.{_clean(tenant_id)}",
        "select": "rule_id,tenant_id,page_id,post_id,keyword,match_mode,public_reply_message,private_reply_message,hide_comment,ad_id,ad_name,creative_id,creative_name,effective_object_story_id,trusted_post_ids,auto_link_ad_variants,enabled,created_at,updated_at",
        "order": "updated_at.desc",
    }
    if page_id:
        params["page_id"] = f"eq.{_clean(page_id)}"
    if post_id:
        params["post_id"] = f"eq.{_clean(post_id)}"
    if enabled is not None:
        params["enabled"] = f"eq.{str(bool(enabled)).lower()}"
    return _get_many("comment_automation_rules", params=params)


def list_enabled_comment_automation_rules_for_post(page_id: str, post_id: str):
    return _get_many(
        "comment_automation_rules",
        params={
            "page_id": f"eq.{_clean(page_id)}",
            "post_id": f"eq.{_clean(post_id)}",
            "enabled": "eq.true",
            "select": "*",
            "order": "updated_at.desc",
        },
    )


def list_enabled_comment_automation_rules_for_all_posts(page_id: str):
    return _get_many(
        "comment_automation_rules",
        params={
            "page_id": f"eq.{_clean(page_id)}",
            "post_id": f"eq.{ALL_POSTS_COMMENT_RULE_POST_ID}",
            "enabled": "eq.true",
            "select": "*",
            "order": "updated_at.desc",
        },
    )


def list_enabled_comment_automation_rules_for_page(page_id: str):
    return _get_many(
        "comment_automation_rules",
        params={
            "page_id": f"eq.{_clean(page_id)}",
            "enabled": "eq.true",
            "select": "*",
            "order": "updated_at.desc",
        },
    )


def list_enabled_comment_automation_rules_for_alias(page_id: str, canonical_post_id: str):
    aliases = _get_many(
        "comment_post_aliases",
        params={
            "page_id": f"eq.{_clean(page_id)}",
            "canonical_post_id": f"eq.{_clean(canonical_post_id)}",
            "select": "rule_id",
        },
    )
    rule_ids = [_clean(alias.get("rule_id")) for alias in aliases if _clean(alias.get("rule_id"))]
    if not rule_ids:
        return []
    return _get_many(
        "comment_automation_rules",
        params={
            "rule_id": f"in.({','.join(rule_ids)})",
            "enabled": "eq.true",
            "select": "*",
            "order": "updated_at.desc",
        },
    )


def create_comment_post_alias(tenant_id: str, rule_id: str, page_id: str, canonical_post_id: str, source_post_id: str | None = None):
    payload = {
        "alias_id": "alias_" + secrets.token_urlsafe(12),
        "tenant_id": _clean(tenant_id),
        "rule_id": _clean(rule_id),
        "page_id": _clean(page_id),
        "canonical_post_id": _clean(canonical_post_id),
        "source_post_id": _clean(source_post_id),
        "source_type": "webhook_canonical_post",
    }
    rows = _post(
        "comment_post_aliases",
        payload,
        params={"on_conflict": "tenant_id,page_id,canonical_post_id"},
        prefer="resolution=merge-duplicates,return=representation",
    ) or []
    return rows[0] if rows else payload


def create_verified_comment_post_alias(
    tenant_id: str,
    rule_id: str,
    page_id: str,
    canonical_post_id: str,
    source_post_id: str | None = None,
):
    payload = {
        "alias_id": "alias_" + secrets.token_urlsafe(12),
        "tenant_id": _clean(tenant_id),
        "rule_id": _clean(rule_id),
        "page_id": _clean(page_id),
        "canonical_post_id": _clean(canonical_post_id),
        "source_post_id": _clean(source_post_id),
        "source_type": "verified_ad_story_match",
    }
    rows = _post(
        "comment_post_aliases",
        payload,
        params={"on_conflict": "tenant_id,page_id,canonical_post_id"},
        prefer="resolution=merge-duplicates,return=representation",
    ) or []
    return rows[0] if rows else payload


def list_comment_post_aliases(tenant_id: str, page_id: str | None = None):
    params = {
        "tenant_id": f"eq.{_clean(tenant_id)}",
        "select": "*",
        "order": "created_at.desc",
    }
    if page_id:
        params["page_id"] = f"eq.{_clean(page_id)}"
    return _get_many("comment_post_aliases", params=params)


def list_unmapped_comment_posts(tenant_id: str, page_id: str | None = None, limit: int = 30):
    event_params = {
        "select": "*",
        "delivery_status": "in.(unmapped_ad_post,no_rule_for_post)",
        "order": "created_at.desc",
        "limit": str(max(1, min(int(limit), 100))),
    }
    if page_id:
        event_params["page_id"] = f"eq.{_clean(page_id)}"
    events = _get_many("comment_webhook_events", params=event_params)
    aliases = list_comment_post_aliases(tenant_id, page_id=page_id)
    mapped = {(_clean(item.get("page_id")), _clean(item.get("canonical_post_id"))) for item in aliases}
    return [
        event for event in events
        if (_clean(event.get("page_id")), _clean(event.get("post_id"))) not in mapped
    ]


def get_comment_automation_rule(tenant_id: str, rule_id: str):
    return _get_single(
        "comment_automation_rules",
        params={
            "tenant_id": f"eq.{_clean(tenant_id)}",
            "rule_id": f"eq.{_clean(rule_id)}",
            "select": "*",
            "limit": "1",
        },
    )


def find_tenant_meta_app_by_webhook_verify_token(verify_token: str):
    return _get_single(
        "tenant_meta_apps",
        params={
            "webhook_verify_token": f"eq.{_clean(verify_token)}",
            "select": "tenant_id,webhook_verify_token",
            "limit": "1",
        },
    )


def set_comment_automation_rule_enabled(tenant_id: str, rule_id: str, enabled: bool):
    rows = _patch(
        "comment_automation_rules",
        params={"tenant_id": f"eq.{_clean(tenant_id)}", "rule_id": f"eq.{_clean(rule_id)}"},
        payload={"enabled": bool(enabled), "updated_at": _dt(datetime.now(timezone.utc))},
    ) or []
    return rows[0] if rows else None


def set_comment_automation_rule_ad_scope(tenant_id: str, rule_id: str, ad_scope: dict):
    payload = {
        "ad_id": _clean(ad_scope.get("ad_id")),
        "ad_name": _clean(ad_scope.get("ad_name")),
        "creative_id": _clean(ad_scope.get("creative_id")),
        "creative_name": _clean(ad_scope.get("creative_name")),
        "effective_object_story_id": _clean(ad_scope.get("effective_object_story_id")),
        "trusted_post_ids": ad_scope.get("trusted_post_ids") or [],
        "auto_link_ad_variants": bool(ad_scope.get("ad_id")),
        "updated_at": _dt(datetime.now(timezone.utc)),
    }
    rows = _patch(
        "comment_automation_rules",
        params={"tenant_id": f"eq.{_clean(tenant_id)}", "rule_id": f"eq.{_clean(rule_id)}"},
        payload=payload,
    ) or []
    return rows[0] if rows else None


def delete_comment_automation_rule(tenant_id: str, rule_id: str):
    return _delete(
        "comment_automation_rules",
        {"tenant_id": f"eq.{_clean(tenant_id)}", "rule_id": f"eq.{_clean(rule_id)}"},
    )


def begin_comment_automation_log(rule: dict, event: dict):
    payload = {
        "log_id": "log_" + secrets.token_urlsafe(12),
        "rule_id": _clean(rule.get("rule_id")),
        "tenant_id": _clean(rule.get("tenant_id")),
        "page_id": _clean(event.get("page_id")),
        "post_id": _clean(event.get("post_id")),
        "comment_id": _clean(event.get("comment_id")),
        "commenter_id": _clean(event.get("commenter_id")),
        "public_reply_status": "pending",
        "private_reply_status": "pending",
        "hide_status": "pending",
    }
    rows = _post(
        "comment_automation_logs",
        payload,
        params={"on_conflict": "rule_id,comment_id"},
        prefer="resolution=ignore-duplicates,return=representation",
    ) or []
    return rows[0] if rows else None


def finish_comment_automation_log(log_id: str, payload: dict):
    rows = _patch(
        "comment_automation_logs",
        params={"log_id": f"eq.{_clean(log_id)}"},
        payload=payload,
    ) or []
    return rows[0] if rows else None


def list_comment_automation_logs(tenant_id: str, limit: int = 30):
    return _get_many(
        "comment_automation_logs",
        params={
            "tenant_id": f"eq.{_clean(tenant_id)}",
            "select": "*",
            "order": "created_at.desc",
            "limit": str(max(1, min(int(limit), 100))),
        },
    )


def save_comment_webhook_event(event: dict, delivery_status: str, matched_rule_count: int = 0, diagnostic_message: str | None = None, tenant_id: str | None = None):
    payload = {
        "event_id": "event_" + secrets.token_urlsafe(12),
        "tenant_id": _clean(tenant_id) or None,
        "page_id": _clean(event.get("page_id")),
        "post_id": _clean(event.get("post_id")),
        "comment_id": _clean(event.get("comment_id")),
        "delivery_status": _clean(delivery_status),
        "matched_rule_count": max(0, int(matched_rule_count or 0)),
        "diagnostic_message": _clean(diagnostic_message)[:2000],
    }
    rows = _post("comment_webhook_events", payload, prefer="return=representation") or []
    return rows[0] if rows else payload


def list_comment_webhook_events(tenant_id: str | None = None, page_id: str | None = None, limit: int = 30):
    params = {
        "select": "*",
        "order": "created_at.desc",
        "limit": str(max(1, min(int(limit), 100))),
    }
    if tenant_id:
        params["tenant_id"] = f"eq.{_clean(tenant_id)}"
    if page_id:
        params["page_id"] = f"eq.{_clean(page_id)}"
    return _get_many("comment_webhook_events", params=params)


def save_google_connection(tenant_id: str, payload: dict):
    clean_tenant_id = _clean(tenant_id)
    existing = get_active_google_connection_for_tenant(clean_tenant_id)
    refresh_token = _clean(payload.get("refresh_token")) or _clean((existing or {}).get("refresh_token"))
    body = {
        "tenant_id": clean_tenant_id,
        "google_user_email": _clean(payload.get("google_user_email")),
        "access_token": _clean(payload.get("access_token")),
        "connection_mode": _clean(payload.get("connection_mode")) or "oauth",
        "refresh_token": refresh_token,
        "expires_at": payload.get("expires_at"),
        "scopes": _clean(payload.get("scopes")),
        "selected_ga4_property_id": _clean(payload.get("selected_ga4_property_id")) or _clean((existing or {}).get("selected_ga4_property_id")),
        "selected_ga4_property_name": _clean(payload.get("selected_ga4_property_name")) or _clean((existing or {}).get("selected_ga4_property_name")),
        "updated_at": _dt(datetime.now(timezone.utc)),
    }
    params = {"on_conflict": "tenant_id"}
    rows = _post("google_connections", body, params=params, prefer="resolution=merge-duplicates,return=representation") or []
    return rows[0] if rows else body


def get_active_google_connection_for_tenant(tenant_id: str):
    return _get_single(
        "google_connections",
        params={
            "tenant_id": f"eq.{_clean(tenant_id)}",
            "select": "*",
            "limit": "1",
        },
    )


def get_latest_google_connection():
    return _get_single(
        "google_connections",
        params={
            "select": "*",
            "limit": "1",
            "order": "updated_at.desc",
        },
    )


def update_google_tokens(tenant_id: str, payload: dict):
    body = {
        "access_token": _clean(payload.get("access_token")),
        "expires_at": payload.get("expires_at"),
        "updated_at": _dt(datetime.now(timezone.utc)),
    }
    refresh_token = _clean(payload.get("refresh_token"))
    if refresh_token:
        body["refresh_token"] = refresh_token
    rows = _patch(
        "google_connections",
        params={"tenant_id": f"eq.{_clean(tenant_id)}"},
        payload=body,
    ) or []
    return rows[0] if rows else None


def update_selected_ga4_property(tenant_id: str, property_id: str, property_name: str | None = None):
    rows = _patch(
        "google_connections",
        params={"tenant_id": f"eq.{_clean(tenant_id)}"},
        payload={
            "selected_ga4_property_id": _clean(property_id),
            "selected_ga4_property_name": _clean(property_name),
            "updated_at": _dt(datetime.now(timezone.utc)),
        },
    ) or []
    return rows[0] if rows else None


def purge_google_connection(tenant_id: str):
    return _delete("google_connections", {"tenant_id": f"eq.{_clean(tenant_id)}"})


def save_clarity_connection(tenant_id: str, api_token: str, project_name: str | None = None):
    body = {
        "tenant_id": _clean(tenant_id),
        "api_token": _clean(api_token),
        "project_name": _clean(project_name),
        "updated_at": _dt(datetime.now(timezone.utc)),
    }
    rows = _post(
        "clarity_connections",
        body,
        params={"on_conflict": "tenant_id"},
        prefer="resolution=merge-duplicates,return=representation",
    ) or []
    return rows[0] if rows else body


def get_active_clarity_connection_for_tenant(tenant_id: str):
    return _get_single(
        "clarity_connections",
        params={"tenant_id": f"eq.{_clean(tenant_id)}", "select": "*", "limit": "1"},
    )


def get_latest_clarity_connection():
    return _get_single(
        "clarity_connections",
        params={"select": "*", "limit": "1", "order": "updated_at.desc"},
    )


def purge_clarity_connection(tenant_id: str):
    return _delete("clarity_connections", {"tenant_id": f"eq.{_clean(tenant_id)}"})


def delete_meta_connection(meta_user_id: str, tenant_id: str | None = None):
    params = {"meta_user_id": f"eq.{_clean(meta_user_id)}"}
    if tenant_id:
        params["tenant_id"] = f"eq.{_clean(tenant_id)}"
    return _delete("meta_connections", params)


def create_auth_code(tenant_id: str, meta_user_id: str, expires_in: int = 600, mcp_context: dict | None = None):
    prefix = "code_mcp_write_" if mcp_context and "ads.write" in str(mcp_context.get("scope", "")).split() else "code_"
    code = prefix + secrets.token_urlsafe(24)
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)
    payload = {
        "code": code,
        "tenant_id": _clean(tenant_id),
        "meta_user_id": _clean(meta_user_id),
        "expires_at": _dt(expires_at),
        "used": False,
    }
    if mcp_context:
        payload.update({
            "mcp_client_id": mcp_context["client_id"],
            "mcp_redirect_uri": mcp_context["redirect_uri"],
            "mcp_resource": mcp_context["resource"],
            "mcp_code_challenge": mcp_context["code_challenge"],
        })
    _post("oauth_codes", payload, prefer="return=representation")
    return code


def consume_auth_code(code: str):
    """Atomically claim one unexpired code, including Ads mutation approvals.

    The used/expiry predicates and update must run in the same database
    statement. A separate SELECT followed by unconditional UPDATE lets two
    concurrent callers both redeem the same code.
    """
    clean_code = _clean(code)
    if not clean_code:
        return None
    rows = _patch(
        "oauth_codes",
        params={
            "code": f"eq.{clean_code}",
            "used": "eq.false",
            "mcp_resource": "is.null",
            "expires_at": f"gt.{_dt(_now_utc())}",
        },
        payload={"used": True},
        prefer="return=representation",
    )
    if not isinstance(rows, list) or len(rows) != 1:
        return None
    row = rows[0]
    if not isinstance(row, dict) or row.get("used") is not True or row.get("code") != clean_code:
        return None
    return row


def create_app_token(tenant_id: str, meta_user_id: str, expires_in: int = 86400, mcp_resource: str | None = None, mcp_write: bool = False):
    prefix = ("app_mcp_write_" if mcp_write else "app_mcp_read_") if mcp_resource else "app_"
    token = prefix + secrets.token_urlsafe(32)
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)
    payload = {
        "app_token": token,
        "tenant_id": _clean(tenant_id),
        "meta_user_id": _clean(meta_user_id),
        "expires_at": _dt(expires_at),
    }
    if mcp_resource:
        payload["mcp_resource"] = mcp_resource
    _post("app_tokens", payload, prefer="return=representation")
    return token


def get_mcp_auth_code(code: str):
    return _get_single("oauth_codes", {"code": f"eq.{_clean(code)}", "select": "*", "limit": "1"})


def consume_mcp_auth_code(code: str):
    # The conditional update makes a code single-use even when two requests race.
    rows = _patch("oauth_codes", {
        "code": f"eq.{_clean(code)}", "used": "eq.false",
        "expires_at": f"gt.{_dt(datetime.now(timezone.utc))}",
    }, {"used": True}, prefer="return=representation")
    return rows[0] if rows else None


def delete_app_tokens(meta_user_id: str | None = None, tenant_id: str | None = None):
    params = {}
    if meta_user_id:
        params["meta_user_id"] = f"eq.{_clean(meta_user_id)}"
    if tenant_id:
        params["tenant_id"] = f"eq.{_clean(tenant_id)}"
    if not params:
        return False
    _delete("app_tokens", params)
    return True


def purge_meta_connection(meta_user_id: str, tenant_id: str | None = None):
    delete_app_tokens(meta_user_id=meta_user_id, tenant_id=tenant_id)
    delete_meta_connection(meta_user_id=meta_user_id, tenant_id=tenant_id)
    return True


def purge_meta_connections_for_tenant(tenant_id: str):
    clean_tenant_id = _clean(tenant_id)
    if not clean_tenant_id:
        return False
    delete_app_tokens(tenant_id=clean_tenant_id)
    _delete("meta_connections", {"tenant_id": f"eq.{clean_tenant_id}"})
    return True


def purge_tenant_integrations(tenant_id: str):
    clean_tenant_id = _clean(tenant_id)
    if not clean_tenant_id:
        return False
    delete_app_tokens(tenant_id=clean_tenant_id)
    _delete("oauth_codes", {"tenant_id": f"eq.{clean_tenant_id}"})
    _delete("meta_connections", {"tenant_id": f"eq.{clean_tenant_id}"})
    _delete("tenant_meta_apps", {"tenant_id": f"eq.{clean_tenant_id}"})
    _delete("google_connections", {"tenant_id": f"eq.{clean_tenant_id}"})
    _delete("clarity_connections", {"tenant_id": f"eq.{clean_tenant_id}"})
    _delete("comment_automation_logs", {"tenant_id": f"eq.{clean_tenant_id}"})
    _delete("comment_webhook_events", {"tenant_id": f"eq.{clean_tenant_id}"})
    _delete("comment_post_aliases", {"tenant_id": f"eq.{clean_tenant_id}"})
    _delete("comment_automation_rules", {"tenant_id": f"eq.{clean_tenant_id}"})
    _delete("dashboard_dataset_records", {"tenant_id": f"eq.{clean_tenant_id}"})
    _delete("dashboard_datasets", {"tenant_id": f"eq.{clean_tenant_id}"})
    _delete("dynamic_dashboards", {"tenant_id": f"eq.{clean_tenant_id}"})
    return True


def create_dynamic_dashboard(
    tenant_id: str,
    title: str,
    description: str | None = None,
    config: dict | None = None,
    snapshot: dict | None = None,
    refresh_policy: dict | None = None,
    dashboard_id: str | None = None,
):
    now = _dt(datetime.now(timezone.utc))
    payload = {
        "dashboard_id": _clean(dashboard_id) or "dash_" + secrets.token_urlsafe(12),
        "tenant_id": _clean(tenant_id),
        "title": _clean(title) or "Untitled dashboard",
        "description": _clean(description),
        "status": "active",
        "config": config or {},
        "snapshot": snapshot or {},
        "refresh_policy": refresh_policy or {"mode": "on_open"},
        "last_refreshed_at": now if snapshot else None,
        "updated_at": now,
    }
    rows = _post("dynamic_dashboards", payload, prefer="return=representation") or []
    return rows[0] if rows else payload


def list_dynamic_dashboards(tenant_id: str, include_deleted: bool = False, limit: int = 100):
    params = {
        "tenant_id": f"eq.{_clean(tenant_id)}",
        "select": "dashboard_id,tenant_id,title,description,status,config,refresh_policy,last_refreshed_at,created_at,updated_at",
        "order": "updated_at.desc",
        "limit": str(max(1, min(int(limit or 100), 200))),
    }
    if not include_deleted:
        params["status"] = "neq.deleted"
    return _get_many("dynamic_dashboards", params=params)


def get_dynamic_dashboard(dashboard_id: str):
    return _get_single(
        "dynamic_dashboards",
        params={"dashboard_id": f"eq.{_clean(dashboard_id)}", "select": "*", "limit": "1"},
    )


def update_dynamic_dashboard_snapshot(tenant_id: str, dashboard_id: str, snapshot: dict):
    rows = _patch(
        "dynamic_dashboards",
        params={"tenant_id": f"eq.{_clean(tenant_id)}", "dashboard_id": f"eq.{_clean(dashboard_id)}"},
        payload={"snapshot": snapshot or {}, "last_refreshed_at": _dt(datetime.now(timezone.utc))},
    )
    return rows[0] if rows else None


def update_dynamic_dashboard_config(tenant_id: str, dashboard_id: str, payload: dict):
    allowed = {
        key: value
        for key, value in payload.items()
        if key in {"title", "description", "config", "refresh_policy", "status", "last_refreshed_at"}
    }
    if not allowed:
        return get_dynamic_dashboard(dashboard_id)
    rows = _patch(
        "dynamic_dashboards",
        params={"tenant_id": f"eq.{_clean(tenant_id)}", "dashboard_id": f"eq.{_clean(dashboard_id)}"},
        payload=allowed,
    )
    return rows[0] if rows else None


def delete_dynamic_dashboard(tenant_id: str, dashboard_id: str):
    rows = _patch(
        "dynamic_dashboards",
        params={"tenant_id": f"eq.{_clean(tenant_id)}", "dashboard_id": f"eq.{_clean(dashboard_id)}"},
        payload={"status": "deleted"},
    )
    return rows[0] if rows else None


def create_dashboard_dataset(
    tenant_id: str,
    name: str,
    description: str | None = None,
    dashboard_id: str | None = None,
    schema: dict | None = None,
    metadata: dict | None = None,
):
    payload = {
        "dataset_id": "data_" + secrets.token_urlsafe(12),
        "tenant_id": _clean(tenant_id),
        "dashboard_id": _clean(dashboard_id) or None,
        "name": _clean(name) or "Untitled dataset",
        "description": _clean(description),
        "schema": schema or {},
        "metadata": metadata or {},
        "status": "active",
    }
    rows = _post("dashboard_datasets", payload, prefer="return=representation") or []
    return rows[0] if rows else payload


def list_dashboard_datasets(
    tenant_id: str,
    dashboard_id: str | None = None,
    include_deleted: bool = False,
    limit: int = 100,
):
    params = {
        "tenant_id": f"eq.{_clean(tenant_id)}",
        "select": "*",
        "order": "updated_at.desc",
        "limit": str(max(1, min(int(limit or 100), 200))),
    }
    if dashboard_id:
        params["dashboard_id"] = f"eq.{_clean(dashboard_id)}"
    if not include_deleted:
        params["status"] = "neq.deleted"
    return _get_many("dashboard_datasets", params=params)


def get_dashboard_dataset(tenant_id: str, dataset_id: str):
    return _get_single(
        "dashboard_datasets",
        params={
            "tenant_id": f"eq.{_clean(tenant_id)}",
            "dataset_id": f"eq.{_clean(dataset_id)}",
            "select": "*",
            "limit": "1",
        },
    )


def upsert_dashboard_dataset_records(
    tenant_id: str,
    dataset_id: str,
    records: list[dict],
    external_key_field: str | None = None,
):
    payload = []
    key_field = _clean(external_key_field)
    for record in records or []:
        clean_record = dict(record or {})
        external_key = _clean(clean_record.get(key_field)) if key_field else ""
        external_key = external_key or _clean(clean_record.get("external_key")) or "row_" + secrets.token_urlsafe(12)
        payload.append(
            {
                "record_id": "rec_" + secrets.token_urlsafe(12),
                "dataset_id": _clean(dataset_id),
                "tenant_id": _clean(tenant_id),
                "external_key": external_key,
                "data": clean_record,
            }
        )
    if not payload:
        return []
    return _post(
        "dashboard_dataset_records",
        payload,
        params={"on_conflict": "dataset_id,external_key"},
        prefer="resolution=merge-duplicates,return=representation",
    ) or payload


def list_dashboard_dataset_records(
    tenant_id: str,
    dataset_id: str,
    limit: int = 200,
    offset: int = 0,
):
    return _get_many(
        "dashboard_dataset_records",
        params={
            "tenant_id": f"eq.{_clean(tenant_id)}",
            "dataset_id": f"eq.{_clean(dataset_id)}",
            "select": "record_id,dataset_id,external_key,data,created_at,updated_at",
            "order": "updated_at.desc",
            "limit": str(max(1, min(int(limit or 200), 1000))),
            "offset": str(max(0, int(offset or 0))),
        },
    )


def delete_dashboard_dataset_records(
    tenant_id: str,
    dataset_id: str,
    record_ids: list[str] | None = None,
    external_keys: list[str] | None = None,
):
    params = {
        "tenant_id": f"eq.{_clean(tenant_id)}",
        "dataset_id": f"eq.{_clean(dataset_id)}",
    }
    clean_record_ids = [_clean(item) for item in (record_ids or []) if _clean(item)]
    clean_external_keys = [_clean(item) for item in (external_keys or []) if _clean(item)]
    if clean_record_ids:
        params["record_id"] = f"in.({','.join(clean_record_ids)})"
    elif clean_external_keys:
        params["external_key"] = f"in.({','.join(clean_external_keys)})"
    else:
        raise ValueError("record_ids or external_keys are required.")
    return _delete("dashboard_dataset_records", params)


def delete_dashboard_dataset(tenant_id: str, dataset_id: str):
    rows = _patch(
        "dashboard_datasets",
        params={"tenant_id": f"eq.{_clean(tenant_id)}", "dataset_id": f"eq.{_clean(dataset_id)}"},
        payload={"status": "deleted"},
    )
    return rows[0] if rows else None


def get_app_token_data(token: str):
    row = _get_single(
        "app_tokens",
        params={"app_token": f"eq.{_clean(token)}", "select": "*", "limit": "1"},
    )
    if not row:
        return None

    exp = _parse_dt(row.get("expires_at"))
    if exp is None or exp.tzinfo is None or exp <= _now_utc():
        return None

    account = get_tenant_account_by_id(row["tenant_id"])
    account_status = str((account or {}).get("status") or "").lower()
    if not account or account.get("deleted_at") or account.get("disabled_at") or account_status != "active" or is_account_expired(account):
        return None

    # Google-verified GPT identity is tenant-scoped, not a Meta access token.
    # Meta endpoints must still require their own valid provider token.
    identity = {"tenant_id": row["tenant_id"], "meta_user_id": row["meta_user_id"], "mcp_resource": row.get("mcp_resource"), "mcp_write": bool(row.get("mcp_resource") and token.startswith("app_mcp_write_"))}
    connection = (get_active_meta_connection_for_tenant(row["tenant_id"]) if row["meta_user_id"] == "__gpt_google_identity__" else get_meta_connection(row["meta_user_id"], tenant_id=row["tenant_id"]))
    if not connection:
        # The application bearer still identifies an active tenant. Losing a
        # provider connection must not revoke Google access or start another
        # ChatGPT sign-in loop. Meta tools independently require a Meta token.
        return {**identity, "meta_access_token": None}

    meta_app = get_tenant_meta_app(row["tenant_id"])
    return {
        **identity,
        "tenant_id": row["tenant_id"],
        "meta_access_token": connection["meta_access_token"],
        "meta_user_id": connection["meta_user_id"],
        "meta_user_name": connection.get("meta_user_name"),
        "meta_app_id": meta_app.get("meta_app_id") if meta_app else None,
        "meta_app_secret": meta_app.get("meta_app_secret") if meta_app and connection.get("connection_mode") != "manual_token" else None,
    }


def get_tenant_status(tenant_id: str):
    account = get_tenant_account_by_id(tenant_id)
    meta_app = get_tenant_meta_app(tenant_id)
    connection = get_active_meta_connection_for_tenant(tenant_id)
    return {
        "tenant_id": tenant_id,
        "account": {
            "email": account.get("email") if account else None,
            "display_name": account.get("display_name") if account else None,
            "status": account.get("status") if account else None,
            "subscription_started_at": account.get("subscription_started_at") if account else None,
            "access_expires_at": account.get("access_expires_at") if account else None,
            "subscription_expired": is_account_expired(account),
        },
        "meta_app": {
            "configured": bool(meta_app and _clean(meta_app.get("meta_app_id")) and _clean(meta_app.get("meta_app_secret"))),
            "meta_app_id": meta_app.get("meta_app_id") if meta_app else None,
            "meta_oauth_scopes": meta_app.get("meta_oauth_scopes") if meta_app else None,
            "webhook_callback_url": meta_app.get("webhook_callback_url") if meta_app else None,
            "webhook_verify_token_set": bool(_clean(meta_app.get("webhook_verify_token"))) if meta_app else False,
        },
        "meta_connection": {
            "connected": bool(connection),
            "connection_mode": connection.get("connection_mode") if connection else None,
            "meta_user_id": connection.get("meta_user_id") if connection else None,
            "meta_user_name": connection.get("meta_user_name") if connection else None,
            "selected_page_id": connection.get("selected_page_id") if connection else None,
            "selected_page_name": connection.get("selected_page_name") if connection else None,
        },
    }
