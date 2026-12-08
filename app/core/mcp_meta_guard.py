"""Validate Meta MCP data before forwarding existing API calls."""
import re

_FORBIDDEN = {"access_token", "page_access_token", "meta_access_token", "refresh_token", "client_secret", "app_secret", "appsecret_proof", "authorization", "api_key", "password", "method", "batch", "relative_url", "input_token"}
_CREDENTIAL_FIELDS = re.compile(r"(?i)\b(?:access_token|page_access_token|meta_access_token|refresh_token|client_secret|app_secret|appsecret_proof|input_token)\b")

def validate_meta_path(path):
    if not isinstance(path, str) or not re.fullmatch(r"/?[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*", path):
        raise ValueError("Provide a relative Meta Graph object path without query parameters")
    if any(part in {".", "..", "debug_token", "oauth"} for part in path.lower().split("/")):
        raise ValueError("Credential and traversal paths are not allowed")

def validate_meta_inputs(value):
    if isinstance(value, dict):
        for key, item in value.items():
            name = str(key).casefold()
            if name in _FORBIDDEN:
                raise ValueError("Credential or method override parameters are not allowed")
            if name == "fields" and _CREDENTIAL_FIELDS.search(str(item)):
                raise ValueError("Credential fields cannot be requested")
            validate_meta_inputs(item)
    elif isinstance(value, list):
        for item in value:
            validate_meta_inputs(item)
