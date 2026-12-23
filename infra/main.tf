terraform {
  required_version = ">= 1.6.0"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

locals {
  required_apis = toset([
    "aiplatform.googleapis.com",
    "secretmanager.googleapis.com",
    "cloudtrace.googleapis.com",
    "logging.googleapis.com",
    "monitoring.googleapis.com",
    "artifactregistry.googleapis.com",
    "cloudbuild.googleapis.com",
    "discoveryengine.googleapis.com",
    "run.googleapis.com",
  ])
}

resource "google_project_service" "enabled_apis" {
  for_each           = local.required_apis
  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}

resource "google_storage_bucket" "agent_staging" {
  name                        = "${var.project_id}-${var.service_name}-staging-${var.environment}"
  location                    = var.region
  uniform_bucket_level_access = true
  force_destroy               = var.environment != "prod"

  versioning {
    enabled = true
  }

  lifecycle_rule {
    condition {
      age = 30
    }
    action {
      type = "Delete"
    }
  }

  depends_on = [google_project_service.enabled_apis]
}

resource "google_artifact_registry_repository" "agent_images" {
  location      = var.region
  repository_id = "${var.service_name}-${var.environment}"
  description   = "Container and agent package artifacts for Cymbal Ops Guard"
  format        = "DOCKER"

  depends_on = [google_project_service.enabled_apis]
}

# Secret Manager containers only - secret versions are populated out-of-band
# via gcloud or CI secret sync, never hardcoded in Terraform state.
resource "google_secret_manager_secret" "api_key" {
  secret_id = "${var.service_name}-api-key"

  replication {
    auto {}
  }

  depends_on = [google_project_service.enabled_apis]
}

resource "google_secret_manager_secret" "pager_webhook_token" {
  secret_id = "${var.service_name}-pager-token"

  replication {
    auto {}
  }

  depends_on = [google_project_service.enabled_apis]
}
