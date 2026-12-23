output "runtime_service_account_email" {
  description = "Least-privilege service account email for Agent Runtime deployment."
  value       = google_service_account.agent_runtime.email
}

output "staging_bucket_uri" {
  description = "GCS bucket URI used by agents-cli and ADK artifact offloading."
  value       = "gs://${google_storage_bucket.agent_staging.name}"
}

output "artifact_registry_repository" {
  description = "Artifact Registry repository path for container builds."
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.agent_images.repository_id}"
}

output "secret_manager_secret_ids" {
  description = "Secret Manager secret IDs bound to the runtime service account."
  value = {
    api_key             = google_secret_manager_secret.api_key.secret_id
    pager_webhook_token = google_secret_manager_secret.pager_webhook_token.secret_id
  }
}
