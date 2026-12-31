variable "project_id" {
  description = "Google Cloud project ID hosting Cloud Run, Cloud Firestore, Firebase Auth, and Secret Manager."
  type        = string
}

variable "region" {
  description = "Google Cloud region for Cloud Run and Artifact Registry (London default for UK sailing venues)."
  type        = string
  default     = "europe-west2"
}

variable "firestore_location" {
  description = "Cloud Firestore Native Mode location."
  type        = string
  default     = "eur3"
}

variable "service_name" {
  description = "Cloud Run service name."
  type        = string
  default     = "should-i-sail"
}

variable "container_image" {
  description = "Fully qualified Artifact Registry image URI built from the root Dockerfile."
  type        = string
}

variable "model_fast" {
  description = "Fast Gemini model ID used for coordinator triage, tool calling, and ADK history compaction."
  type        = string
  default     = "gemini-3.5-flash-lite"
}

variable "model_reasoning" {
  description = "High-reasoning Gemini model ID used for 4-hour temporal synthesis and safety critique."
  type        = string
  default     = "gemini-3.8-flash"
}

variable "use_vertex_ai" {
  description = "Use Vertex AI ADC endpoints (true on billed GCP projects; false for Gemini Developer API key)."
  type        = bool
  default     = true
}

variable "enable_cloud_trace" {
  description = "Export OpenTelemetry spans directly to Google Cloud Trace."
  type        = bool
  default     = true
}

variable "enable_cloud_dlp" {
  description = "Enable Google Cloud Sensitive Data Protection (DLP) in PIIRedactor."
  type        = bool
  default     = true
}

variable "max_instances" {
  description = "Maximum Cloud Run container instances."
  type        = number
  default     = 5
}
