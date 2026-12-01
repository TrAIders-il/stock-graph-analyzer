variable "compartment_id" {
  description = "OCID of the compartment that holds the network."
  type        = string
}

variable "name" {
  description = "Prefix for display names."
  type        = string
}

variable "vcn_cidr" {
  description = "CIDR block of the VCN."
  type        = string
  default     = "10.20.0.0/16"
}

variable "subnet_cidr" {
  description = "CIDR block of the public subnet the hosts live in."
  type        = string
  default     = "10.20.1.0/24"
}

variable "ssh_ingress_cidrs" {
  description = "Sources allowed to reach SSH (22/tcp). GitHub-hosted runners deploy over SSH, so the default is open; hosts accept keys only."
  type        = list(string)
  default     = ["0.0.0.0/0"]
}
