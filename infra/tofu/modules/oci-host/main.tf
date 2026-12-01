# One app host: an Ubuntu instance plus a separate data volume.
#
# The data volume holds Docker's data root (/srv/stock), including the PostgreSQL
# volume, so rebuilding the instance (`tofu apply -replace=...`) keeps the
# database. Changes to the image or to cloud-init are ignored on existing hosts on
# purpose: they only apply when a host is created or explicitly replaced.
data "oci_core_images" "ubuntu" {
  compartment_id           = var.compartment_id
  operating_system         = "Canonical Ubuntu"
  operating_system_version = var.ubuntu_version
  shape                    = var.shape
  sort_by                  = "TIMECREATED"
  sort_order               = "DESC"
}

resource "oci_core_instance" "this" {
  compartment_id      = var.compartment_id
  availability_domain = var.availability_domain
  display_name        = var.name
  shape               = var.shape

  shape_config {
    ocpus         = var.ocpus
    memory_in_gbs = var.memory_gbs
  }

  source_details {
    source_type             = "image"
    source_id               = data.oci_core_images.ubuntu.images[0].id
    boot_volume_size_in_gbs = var.boot_volume_gbs
  }

  create_vnic_details {
    subnet_id        = var.subnet_id
    assign_public_ip = true
    hostname_label   = var.name
  }

  metadata = {
    ssh_authorized_keys = join("\n", var.admin_ssh_public_keys)
    user_data           = base64encode(var.user_data)
  }

  preserve_boot_volume = false

  lifecycle {
    ignore_changes = [source_details[0].source_id, metadata]
  }
}

resource "oci_core_volume" "data" {
  compartment_id      = var.compartment_id
  availability_domain = var.availability_domain
  display_name        = "${var.name}-data"
  size_in_gbs         = var.data_volume_gbs

  # Holds the database. Remove this guard deliberately before destroying a host.
  lifecycle {
    prevent_destroy = true
  }
}

resource "oci_core_volume_attachment" "data" {
  attachment_type = "paravirtualized"
  instance_id     = oci_core_instance.this.id
  volume_id       = oci_core_volume.data.id
  # Oracle's consistent device path; cloud-init mounts it by this name.
  device       = "/dev/oracleoci/oraclevdb"
  is_read_only = false
}
