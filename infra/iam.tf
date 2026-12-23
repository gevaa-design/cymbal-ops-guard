# Least-privilege runtime identity for Cymbal Ops Guard on Agent Runtime / Cloud Run.

resource "google_service_account" "agent_runtime" {
  account_id   = "${var.service_name}-${var.environment}-sa"
  display_name = "Cymbal Ops Guard Runtime (${var.environment})"
  description  = "Least-privilege service account for Vertex AI Agent Runtime, Secret Manager, and Cloud Trace."
}

locals {
  runtime_roles = toset([
    "roles/aiplatform.user",
    "roles/cloudtrace.agent",
    "roles/logging.logWriter",
    "roles/monitoring.metricWriter",
    "roles/discoveryengine.viewer",
  ])
}

resource "google_project_iam_member" "agent_runtime_roles" {
  for_each = local.runtime_roles
  project  = var.project_id
  role     = each.value
  member   = "serviceAccount:${google_service_account.agent_runtime.email}"
}

resource "google_storage_bucket_iam_member" "staging_object_admin" {
  bucket = google_storage_bucket.agent_staging.name
  role   = "roles/storage.objectUser"
  member = "serviceAccount:${google_service_account.agent_runtime.email}"
}

resource "google_secret_manager_secret_iam_member" "api_key_accessor" {
  secret_id = google_secret_manager_secret.api_key.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.agent_runtime.email}"
}

resource "google_secret_manager_secret_iam_member" "pager_token_accessor" {
  secret_id = google_secret_manager_secret.pager_webhook_token.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.agent_runtime.email}"
}
