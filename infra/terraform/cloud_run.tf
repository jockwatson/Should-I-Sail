resource "google_artifact_registry_repository" "app_repo" {
  project       = var.project_id
  location      = var.region
  repository_id = var.service_name
  format        = "DOCKER"
  description   = "Container images for Should-I-Sail single-container Cloud Run service."

  depends_on = [google_project_service.enabled]
}

resource "google_service_account" "cloud_run_sa" {
  project      = var.project_id
  account_id   = "${var.service_name}-runner"
  display_name = "Should-I-Sail Cloud Run Least-Privilege Runtime"
}

locals {
  runtime_roles = toset([
    "roles/datastore.user",
    "roles/aiplatform.user",
    "roles/cloudtrace.agent",
    "roles/dlp.user",
    "roles/logging.logWriter",
  ])
}

resource "google_project_iam_member" "runtime_permissions" {
  for_each = local.runtime_roles
  project  = var.project_id
  role     = each.value
  member   = "serviceAccount:${google_service_account.cloud_run_sa.email}"
}

resource "google_cloud_run_v2_service" "should_i_sail" {
  project  = var.project_id
  name     = var.service_name
  location = var.region
  ingress  = "INGRESS_TRAFFIC_ALL"

  template {
    service_account = google_service_account.cloud_run_sa.email

    scaling {
      min_instance_count = 0
      max_instance_count = var.max_instances
    }

    containers {
      image = var.container_image

      ports {
        container_port = 8080
      }

      resources {
        limits = {
          cpu    = "1"
          memory = "1Gi"
        }
      }

      env {
        name  = "APP_ENV"
        value = "production"
      }
      env {
        name  = "GCP_PROJECT_ID"
        value = var.project_id
      }
      env {
        name  = "FIREBASE_PROJECT_ID"
        value = var.project_id
      }
      env {
        name  = "USE_FIRESTORE"
        value = "true"
      }
      env {
        name  = "ALLOW_DEV_MOCK_AUTH"
        value = "false"
      }
      env {
        name  = "GOOGLE_GENAI_USE_VERTEXAI"
        value = var.use_vertex_ai ? "TRUE" : "FALSE"
      }
      env {
        name  = "MODEL_FAST"
        value = var.model_fast
      }
      env {
        name  = "MODEL_REASONING"
        value = var.model_reasoning
      }
      env {
        name  = "ENABLE_CLOUD_TRACE"
        value = var.enable_cloud_trace ? "true" : "false"
      }
      env {
        name  = "ENABLE_CLOUD_DLP"
        value = var.enable_cloud_dlp ? "true" : "false"
      }

      # Secure Secret Manager injection (zero hardcoded credentials)
      env {
        name = "ADMIRALTY_API_KEY"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.admiralty_tidal_api_key.secret_id
            version = "latest"
          }
        }
      }
      env {
        name = "PII_HASH_SALT"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.pii_hash_salt.secret_id
            version = "latest"
          }
        }
      }

      liveness_probe {
        http_get {
          path = "/api/v1/health"
        }
      }
    }
  }

  depends_on = [
    google_project_service.enabled,
    google_firestore_database.default,
    google_secret_manager_secret_iam_member.admiralty_accessor,
    google_secret_manager_secret_iam_member.pii_salt_accessor,
  ]
}

resource "google_cloud_run_v2_service_iam_member" "public_invoker" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.should_i_sail.name
  role     = "roles/run.invoker"
  member   = "allUsers"
}
