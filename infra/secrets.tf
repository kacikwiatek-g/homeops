# Secret Manager containers only — secret version payloads are NEVER committed in Terraform or Git.
# Populate secret versions out-of-band via `gcloud secrets versions add ...`.

resource "google_secret_manager_secret" "gemini_api_key" {
  project   = var.project_id
  secret_id = "homeops-gemini-api-key"

  replication {
    auto {}
  }

  labels = {
    app        = "homeops"
    managed_by = "terraform"
  }

  depends_on = [google_project_service.required["secretmanager.googleapis.com"]]
}

resource "google_secret_manager_secret" "vendor_api_token" {
  project   = var.project_id
  secret_id = "homeops-vendor-api-token"

  replication {
    auto {}
  }

  labels = {
    app        = "homeops"
    managed_by = "terraform"
  }

  depends_on = [google_project_service.required["secretmanager.googleapis.com"]]
}
