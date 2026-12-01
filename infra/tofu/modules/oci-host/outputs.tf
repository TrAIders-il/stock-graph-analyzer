output "public_ip" {
  description = "Public IPv4 address of the host (ephemeral: it changes if the instance is replaced)."
  value       = oci_core_instance.this.public_ip
}

output "instance_id" {
  description = "OCID of the instance."
  value       = oci_core_instance.this.id
}

output "data_device" {
  description = "Device path the data volume is attached at."
  value       = oci_core_volume_attachment.data.device
}
