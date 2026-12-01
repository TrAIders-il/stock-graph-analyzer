# --- OCI API access (the tofu-ci user's API key) ----------------------------
variable "tenancy_ocid" {
  description = "Tenancy OCID."
  type        = string
}

variable "user_ocid" {
  description = "OCID of the API user OpenTofu runs as (tofu-ci)."
  type        = string
}

variable "fingerprint" {
  description = "Fingerprint of that user's API signing key."
  type        = string
}

variable "private_key" {
  description = "PEM private key of that API signing key."
  type        = string
  sensitive   = true
}

variable "region" {
  description = "Home region identifier, e.g. eu-frankfurt-1. Always Free compute only exists there."
  type        = string
}

# --- Placement ----------------------------------------------------------------
variable "compartment_ocid" {
  description = "OCID of the stock-analyzer compartment every resource goes into."
  type        = string
}

variable "availability_domain_number" {
  description = "Which availability domain (1-based) to use. Try another one on 'Out of host capacity'."
  type        = number
  default     = 1
}

# --- Hosts --------------------------------------------------------------------
variable "hosts" {
  description = "App hosts, keyed by environment. Defaults fill the Always Free Ampere allowance exactly."
  type = map(object({
    ocpus           = number
    memory_gbs      = number
    boot_volume_gbs = optional(number, 50)
    data_volume_gbs = optional(number, 50)
  }))
  default = {
    prod    = { ocpus = 1, memory_gbs = 8 }
    staging = { ocpus = 1, memory_gbs = 4 }
  }

  validation {
    condition = (
      sum([for h in values(var.hosts) : h.ocpus]) <= var.free_tier_limits.ocpus &&
      sum([for h in values(var.hosts) : h.memory_gbs]) <= var.free_tier_limits.memory_gbs &&
      sum([for h in values(var.hosts) : h.boot_volume_gbs + h.data_volume_gbs]) <= var.free_tier_limits.storage_gbs
    )
    error_message = "The hosts exceed the Always Free allowance (free_tier_limits): reduce OCPUs, memory or volume sizes, or raise the limits deliberately on a paid account."
  }
}

variable "admin_ssh_public_keys" {
  description = "Public keys of the people who administer the hosts (user ubuntu)."
  type        = list(string)
}

variable "deploy_ssh_public_keys" {
  description = "Public key(s) of the CI deploy user (the DEPLOY_SSH_KEY secret's public half)."
  type        = list(string)
}

variable "ssh_ingress_cidrs" {
  description = "Sources allowed to reach SSH. Keep open while GitHub-hosted runners deploy over SSH."
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

# --- Always Free guardrails ---------------------------------------------------
variable "free_tier_limits" {
  description = "Always Free Ampere A1 and block storage allowance (2026: 2 OCPU, 12 GB, 200 GB). Plans that exceed it fail."
  type = object({
    ocpus       = number
    memory_gbs  = number
    storage_gbs = number
  })
  default = {
    ocpus       = 2
    memory_gbs  = 12
    storage_gbs = 200
  }
}
