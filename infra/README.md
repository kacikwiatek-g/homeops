# HomeOps Infrastructure as Code (`infra/`)

Modular Terraform configuration provisioning the Google Cloud foundation for HomeOps:

- **`main.tf`**: Enables required GCP APIs (Vertex AI, Cloud Run, Secret Manager, Firestore, Cloud Trace, Model Armor, DLP, Artifact Registry, IAM), creates a Firestore Native database for persistent sessions, and defines the Cloud Run v2 service skeleton.
- **`iam.tf`**: Provisions a dedicated least-privilege runtime service account (`homeops-concierge-sa`) with scoped project roles and per-secret `roles/secretmanager.secretAccessor` bindings.
- **`secrets.tf`**: Creates empty Secret Manager containers (`homeops-gemini-api-key`, `homeops-vendor-api-token`) without committing any secret values.
- **`variables.tf` / `outputs.tf`**: Parameterized project, region, image, model routing, and feature flags.

## Usage

```bash
# 1. Initialize & validate
terraform -chdir=infra init
terraform -chdir=infra fmt -check
terraform -chdir=infra validate

# 2. Plan against your GCP project
terraform -chdir=infra plan \
  -var="project_id=YOUR_PROJECT_ID" \
  -var="region=us-central1" \
  -var="container_image=us-central1-docker.pkg.dev/YOUR_PROJECT_ID/homeops/homeops-concierge:v1"

# 3. Populate secret versions out-of-band (never commit values)
printf '%s' "$GEMINI_API_KEY" | gcloud secrets versions add homeops-gemini-api-key \
  --project="YOUR_PROJECT_ID" --data-file=-

# 4. Apply after reviewing the plan
terraform -chdir=infra apply \
  -var="project_id=YOUR_PROJECT_ID" \
  -var="region=us-central1" \
  -var="container_image=us-central1-docker.pkg.dev/YOUR_PROJECT_ID/homeops/homeops-concierge:v1"
```
