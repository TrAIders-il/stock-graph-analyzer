output "subnet_id" {
  description = "OCID of the public subnet."
  value       = oci_core_subnet.public.id
}
