# Secret Manager shells ONLY — never commit secret values into Terraform files or state!
# Populate secret versions out-of-band via:
#   gcloud secrets versions add admiralty-tidal-api-key --data-file=-

resource "google_secret_manager_secret" "admiralty_tidal_api_key" {
  project   = var.project_id
  secret_id = "admiralty-tidal-api-key"

  replication {
    auto {}
  }

  depends_on = [google_project_service.enabled]
}

resource "google_secret_manager_secret" "pii_hash_salt" {
  project   = var.project_id
  secret_id = "should-i-sail-pii-salt"

  replication {
    auto {}
  }

  depends_on = [google_project_service.enabled]
}

resource "google_secret_manager_secret_iam_member" "admiralty_accessor" {
  project   = var.project_id
  secret_id = google_secret_manager_secret.admiralty_tidal_api_key.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.cloud_run_sa.email}"
}

resource "google_secret_manager_secret_iam_member" "pii_salt_accessor" {
  project   = var.project_id
  secret_id = google_secret_manager_secret.pii_hash_salt.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.cloud_run_sa.email}"
}
