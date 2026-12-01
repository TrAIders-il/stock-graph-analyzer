variable "compartment_id" {
  description = "OCID of the compartment that holds the host."
  type        = string
}

variable "availability_domain" {
  description = "Availability domain name (tenancy-specific, e.g. \"Abcd:EU-FRANKFURT-1-AD-1\")."
  type        = string
}

variable "subnet_id" {
  description = "OCID of the subnet the host's VNIC joins."
  type        = string
}

variable "name" {
  description = "Host name, used for display names and the hostname label."
  type        = string
}

variable "shape" {
  description = "Compute shape. VM.Standard.A1.Flex is the Always Free Ampere (arm64) shape."
  type        = string
  default     = "VM.Standard.A1.Flex"
}

variable "ocpus" {
  description = "OCPUs for the flexible shape."
  type        = number
}

variable "memory_gbs" {
  description = "Memory in GB for the flexible shape."
  type        = number
}

variable "boot_volume_gbs" {
  description = "Boot volume size in GB (Oracle's minimum is 50)."
  type        = number
  default     = 50
}

variable "data_volume_gbs" {
  description = "Data volume size in GB (Docker data root, including the PostgreSQL volume)."
  type        = number
  default     = 50
}

variable "ubuntu_version" {
  description = "Canonical Ubuntu release of the platform image."
  type        = string
  default     = "24.04"
}

variable "admin_ssh_public_keys" {
  description = "Public keys authorized for the image's default admin user (ubuntu)."
  type        = list(string)
}

variable "user_data" {
  description = "Rendered cloud-init document (plain text; encoded here)."
  type        = string
}
