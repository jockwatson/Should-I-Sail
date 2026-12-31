output "cloud_run_url" {
  description = "Live HTTPS URL for the single-container Should-I-Sail Cloud Run service."
  value       = google_cloud_run_v2_service.should_i_sail.uri
}

output "runtime_service_account" {
  description = "Least-privilege service account attached to Cloud Run."
  value       = google_service_account.cloud_run_sa.email
}

output "artifact_registry_repository" {
  description = "Docker image repository path."
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.app_repo.repository_id}"
}
