variable "project_id" {
  description = "Target Google Cloud project ID for synthetic Cymbal Ops Guard deployment."
  type        = string
}

variable "region" {
  description = "Primary GCP region for Vertex AI Agent Runtime and storage."
  type        = string
  default     = "us-central1"
}

variable "environment" {
  description = "Deployment stage (dev, staging, or prod)."
  type        = string
  default     = "dev"

  validation {
    condition     = contains(["dev", "staging", "prod"], var.environment)
    error_message = "environment must be one of: dev, staging, prod."
  }
}

variable "service_name" {
  description = "Short logical name prefix for provisioned resources."
  type        = string
  default     = "cymbal-ops-guard"
}
