output "hosts" {
  description = "Per environment: public IP, a free HTTPS-capable host name (sslip.io) and the next steps' values."
  value = {
    for env, host in module.host : env => {
      public_ip    = host.public_ip
      site_address = "${replace(host.public_ip, ".", "-")}.sslip.io"
      ssh          = "ssh ubuntu@${host.public_ip}"
    }
  }
}

output "always_free_usage" {
  description = "Resources the hosts use against the Always Free allowance."
  value       = { used = local.totals, limits = var.free_tier_limits }
}
