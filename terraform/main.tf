terraform {
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 5.0"
    }
  }
}

variable "project_id" {
  description = "GCP project ID"
  type        = string
}

variable "region" {
  description = "GCP region"
  type        = string
  default     = "us-central1"
}

variable "gemini_api_key" {
  description = "Gemini API key"
  type        = string
  sensitive   = true
}

provider "google" {
  project = var.project_id
  region  = var.region
}

# Artifact Registry repository for TestPilot Docker images
resource "google_artifact_registry_repository" "testpilot" {
  location      = var.region
  repository_id = "gemini-testpilot"
  format        = "DOCKER"
}

# Secret Manager — store the Gemini API key securely
resource "google_secret_manager_secret" "gemini_key" {
  secret_id = "testpilot-gemini-api-key"
  replication {
    auto {}
  }
}

resource "google_secret_manager_secret_version" "gemini_key_v1" {
  secret      = google_secret_manager_secret.gemini_key.id
  secret_data = var.gemini_api_key
}

# Cloud Run service — TestPilot backend + frontend
resource "google_cloud_run_v2_service" "testpilot" {
  name     = "gemini-testpilot"
  location = var.region

  template {
    scaling {
      # min-instances=1 prevents cold starts during demos
      min_instance_count = 1
      max_instance_count = 5
    }

    containers {
      image = "${var.region}-docker.pkg.dev/${var.project_id}/gemini-testpilot/testpilot:latest"

      ports {
        container_port = 8080
      }

      env {
        name = "GEMINI_API_KEY"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.gemini_key.secret_id
            version = "latest"
          }
        }
      }

      resources {
        limits = {
          cpu    = "2"
          memory = "2Gi"
        }
      }
    }

    # Long timeout for multi-step navigation sessions
    timeout = "3600s"
  }

  traffic {
    type    = "TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST"
    percent = 100
  }
}

# IAM — allow unauthenticated public access (for demo)
resource "google_cloud_run_v2_service_iam_member" "public" {
  name     = google_cloud_run_v2_service.testpilot.name
  location = var.region
  role     = "roles/run.invoker"
  member   = "allUsers"
}

output "service_url" {
  description = "TestPilot public Cloud Run URL"
  value       = google_cloud_run_v2_service.testpilot.uri
}

output "image_push_command" {
  description = "Command to push the Docker image"
  value       = "docker push ${var.region}-docker.pkg.dev/${var.project_id}/gemini-testpilot/testpilot:latest"
}
