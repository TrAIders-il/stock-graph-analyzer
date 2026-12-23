terraform {
  required_version = ">= 1.9"

  required_providers {
    oci = {
      source  = "oracle/oci"
      version = "~> 9.14"
    }
  }

  # State lives in an OCI Object Storage bucket through its S3-compatible API.
  # Bucket, key, region and endpoint come from backend.hcl (see
  # backend.hcl.example); credentials from AWS_ACCESS_KEY_ID /
  # AWS_SECRET_ACCESS_KEY (an OCI "customer secret key"). Moving the state to
  # another provider is `tofu init -migrate-state` with a new backend.hcl.
  backend "s3" {
    skip_region_validation      = true
    skip_credentials_validation = true
    skip_requesting_account_id  = true
    skip_metadata_api_check     = true
    skip_s3_checksum            = true
    use_path_style              = true
  }
}

provider "oci" {
  tenancy_ocid = var.tenancy_ocid
  user_ocid    = var.user_ocid
  fingerprint  = var.fingerprint
  private_key  = var.private_key
  region       = var.region
}
