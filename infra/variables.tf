variable "project_id" {
  description = "Target Google Cloud project ID."
  type        = string
}

variable "region" {
  description = "Google Cloud region for Cloud Run and Vertex AI."
  type        = string
  default     = "us-central1"
}

variable "service_name" {
  description = "Cloud Run service name for HomeOps."
  type        = string
  default     = "homeops-concierge"
}

variable "container_image" {
  description = "Artifact Registry container image URI built from the root Dockerfile."
  type        = string
  default     = "us-central1-docker.pkg.dev/REPLACE_PROJECT/homeops/homeops-concierge:latest"
}

variable "firestore_database_name" {
  description = "Firestore database name for persistent ADK sessions."
  type        = string
  default     = "(default)"
}

variable "firestore_location" {
  description = "Firestore multi-region or regional location."
  type        = string
  default     = "nam5"
}

variable "model_fast" {
  description = "Gemini Flash model ID for fast routing, triage, and lookups."
  type        = string
  default     = "gemini-3.8-flash"
}

variable "model_reasoning" {
  description = "Gemini Pro model ID for deep repair planning and safety critique."
  type        = string
  default     = "gemini-3.1-pro-preview"
}

variable "enable_cloud_dlp" {
  description = "Enable Google Cloud DLP in addition to local regex PII redaction."
  type        = bool
  default     = false
}

variable "enable_model_armor" {
  description = "Enable Google Cloud Model Armor screening on prompts/responses."
  type        = bool
  default     = false
}

variable "model_armor_template_id" {
  description = "Optional Model Armor template ID when enable_model_armor is true."
  type        = string
  default     = ""
}

variable "min_instances" {
  description = "Minimum Cloud Run instances."
  type        = number
  default     = 0
}

variable "max_instances" {
  description = "Maximum Cloud Run instances."
  type        = number
  default     = 5
}
