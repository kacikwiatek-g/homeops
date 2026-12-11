resource "google_service_account" "homeops_runtime" {
  account_id   = "${var.service_name}-sa"
  display_name = "HomeOps Concierge Least-Privilege Runtime SA"
  description  = "Dedicated non-default runtime identity for HomeOps on Cloud Run."
  depends_on   = [google_project_service.required["iam.googleapis.com"]]
}

locals {
  runtime_project_roles = toset([
    "roles/aiplatform.user",
    "roles/datastore.user",
    "roles/cloudtrace.agent",
    "roles/logging.logWriter",
    "roles/dlp.user",
    "roles/modelarmor.user",
  ])
}

resource "google_project_iam_member" "homeops_runtime_roles" {
  for_each = local.runtime_project_roles
  project  = var.project_id
  role     = each.value
  member   = "serviceAccount:${google_service_account.homeops_runtime.email}"
}

# Least-privilege secret access scoped strictly to individual secret containers (not project-wide)
resource "google_secret_manager_secret_iam_member" "runtime_gemini_key_accessor" {
  project   = var.project_id
  secret_id = google_secret_manager_secret.gemini_api_key.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.homeops_runtime.email}"
}

resource "google_secret_manager_secret_iam_member" "runtime_vendor_token_accessor" {
  project   = var.project_id
  secret_id = google_secret_manager_secret.vendor_api_token.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.homeops_runtime.email}"
}
