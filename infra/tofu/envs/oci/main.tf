# Production and staging app hosts on Oracle Cloud (Always Free Ampere A1).
#
# Only modules/oci-* are Oracle-specific. The host bootstrap
# (infra/cloud-init/app-host.yaml.tftpl) and everything above it (compose files,
# deploy workflow) are provider-neutral: another provider needs its own
# network/host modules producing a public IP, nothing else.
locals {
  name = "stock"

  # Same sums as the validation on var.hosts (which fails the plan if exceeded).
  totals = {
    ocpus       = sum([for h in values(var.hosts) : h.ocpus])
    memory_gbs  = sum([for h in values(var.hosts) : h.memory_gbs])
    storage_gbs = sum([for h in values(var.hosts) : h.boot_volume_gbs + h.data_volume_gbs])
  }

  data_device = "/dev/oracleoci/oraclevdb"
}

data "oci_identity_availability_domains" "this" {
  compartment_id = var.tenancy_ocid
}

module "network" {
  source            = "../../modules/oci-network"
  compartment_id    = var.compartment_ocid
  name              = local.name
  ssh_ingress_cidrs = var.ssh_ingress_cidrs
}

module "host" {
  source   = "../../modules/oci-host"
  for_each = var.hosts

  compartment_id      = var.compartment_ocid
  availability_domain = data.oci_identity_availability_domains.this.availability_domains[var.availability_domain_number - 1].name
  subnet_id           = module.network.subnet_id
  name                = "${local.name}-${each.key}"

  ocpus           = each.value.ocpus
  memory_gbs      = each.value.memory_gbs
  boot_volume_gbs = each.value.boot_volume_gbs
  data_volume_gbs = each.value.data_volume_gbs

  admin_ssh_public_keys = var.admin_ssh_public_keys
  user_data = templatefile("${path.module}/../../../cloud-init/app-host.yaml.tftpl", {
    hostname        = "${local.name}-${each.key}"
    deploy_ssh_keys = var.deploy_ssh_public_keys
    data_device     = local.data_device
  })
}
