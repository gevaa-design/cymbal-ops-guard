"""Runtime secret injection via Google Cloud Secret Manager.

Enforces zero hardcoded credentials across the repository:
- In Standard Mode (``GOOGLE_GENAI_USE_VERTEXAI=True``), secrets are fetched
  dynamically from GCP Secret Manager via Application Default Credentials.
- In local Express Mode, environment variables are read only after validating
  that placeholder template strings are not used in production.
"""

from __future__ import annotations

import os
from functools import lru_cache


class SecretAccessError(RuntimeError):
    """Raised when a required runtime secret cannot be retrieved safely."""


def is_standard_mode() -> bool:
    """Returns True when running in Vertex AI / GCP Standard Mode."""
    return os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "False").strip().lower() == "true"


@lru_cache(maxsize=32)
def get_secret(
    secret_id: str,
    *,
    env_fallback: str | None = None,
    project_id: str | None = None,
    version: str = "latest",
    required: bool = True,
) -> str | None:
    """Retrieves a secret from GCP Secret Manager (or local env in Express Mode).

    Args:
        secret_id: Secret Manager secret name (e.g., ``cymbal-ops-guard-api-key``).
        env_fallback: Environment variable name allowed only outside Standard Mode.
        project_id: Optional GCP project ID (defaults to ``GOOGLE_CLOUD_PROJECT``).
        version: Secret version selector (defaults to ``latest``).
        required: If True, raises ``SecretAccessError`` when missing.

    Returns:
        The secret string value, or ``None`` if optional and unset.
    """
    resolved_project = project_id or os.getenv("GOOGLE_CLOUD_PROJECT", "").strip()

    if is_standard_mode():
        if not resolved_project:
            if required:
                raise SecretAccessError(
                    "GOOGLE_CLOUD_PROJECT must be set in Standard Mode to read "
                    f"Secret Manager secret '{secret_id}'."
                )
            return None
        return _fetch_from_gcp_secret_manager(
            project_id=resolved_project,
            secret_id=secret_id,
            version=version,
            required=required,
        )

    # Local Express Mode fallback via environment variable (never hardcoded).
    if env_fallback:
        value = os.getenv(env_fallback, "").strip()
        if value and not value.startswith("REPLACE_WITH_"):
            return value

    if required:
        raise SecretAccessError(
            f"Secret '{secret_id}' unavailable. In Standard Mode store it in GCP "
            f"Secret Manager; in local Express Mode export {env_fallback or secret_id}."
        )
    return None


def _fetch_from_gcp_secret_manager(
    *,
    project_id: str,
    secret_id: str,
    version: str,
    required: bool,
) -> str | None:
    try:
        from google.cloud import secretmanager
    except ImportError as exc:
        if required:
            raise SecretAccessError(
                "google-cloud-secret-manager package is required in Standard Mode."
            ) from exc
        return None

    client = secretmanager.SecretManagerServiceClient()
    name = f"projects/{project_id}/secrets/{secret_id}/versions/{version}"
    try:
        response = client.access_secret_version(request={"name": name})
        return response.payload.data.decode("utf-8").strip()
    except Exception as exc:
        if required:
            raise SecretAccessError(
                f"Failed to access Secret Manager resource '{name}'. Verify IAM "
                "role roles/secretmanager.secretAccessor is granted."
            ) from exc
        return None


def bootstrap_runtime_credentials() -> dict[str, str]:
    """Ensures runtime API configuration is loaded without hardcoded keys.

    Returns:
        Summary dictionary indicating runtime mode and credential source
        (never returns raw secret values).
    """
    if is_standard_mode():
        project = os.getenv("GOOGLE_CLOUD_PROJECT", "")
        location = os.getenv("GOOGLE_CLOUD_LOCATION", "us-central1")
        webhook_secret_id = os.getenv(
            "SECRET_MANAGER_WEBHOOK_SECRET_ID", "cymbal-ops-guard-pager-token"
        )
        # Optional integration token fetched cleanly from Secret Manager when configured.
        token_loaded = (
            get_secret(webhook_secret_id, required=False) is not None
            if project
            else False
        )
        return {
            "mode": "vertex_ai_standard",
            "project": project,
            "location": location,
            "credential_source": "gcp_adc_and_secret_manager",
            "webhook_secret_loaded": str(token_loaded),
        }

    api_secret_id = os.getenv(
        "SECRET_MANAGER_API_KEY_SECRET_ID", "cymbal-ops-guard-api-key"
    )
    key = get_secret(api_secret_id, env_fallback="GOOGLE_API_KEY", required=False)
    return {
        "mode": "local_express",
        "credential_source": "env_var" if key else "unset",
    }
