resource "google_firestore_database" "default" {
  project     = var.project_id
  name        = "(default)"
  location_id = var.firestore_location
  type        = "FIRESTORE_NATIVE"

  depends_on = [google_project_service.enabled]
}

# Native 24-hour TTL policies on shared upstream environmental caches
resource "google_firestore_field" "cache_tides_ttl" {
  project    = var.project_id
  database   = google_firestore_database.default.name
  collection = "cache_tides"
  field      = "expires_at"

  ttl_config {}
}

resource "google_firestore_field" "cache_weather_ttl" {
  project    = var.project_id
  database   = google_firestore_database.default.name
  collection = "cache_weather"
  field      = "expires_at"

  ttl_config {}
}

resource "google_firestore_field" "cache_marine_ttl" {
  project    = var.project_id
  database   = google_firestore_database.default.name
  collection = "cache_marine"
  field      = "expires_at"

  ttl_config {}
}
