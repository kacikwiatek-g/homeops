output "cloud_run_service_url" {
  description = "HTTPS URL of the deployed HomeOps Cloud Run service."
  value       = google_cloud_run_v2_service.homeops.uri
}

output "runtime_service_account_email" {
  description = "Least-privilege service account email assigned to HomeOps."
  value       = google_service_account.homeops_runtime.email
}

output "firestore_database_id" {
  description = "Provisioned Firestore database resource ID."
  value       = google_firestore_database.homeops_sessions.id
}

output "secret_ids" {
  description = "Secret Manager secret container IDs (populate versions out-of-band)."
  value = {
    gemini_api_key   = google_secret_manager_secret.gemini_api_key.secret_id
    vendor_api_token = google_secret_manager_secret.vendor_api_token.secret_id
  }
}
