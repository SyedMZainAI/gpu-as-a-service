output "cluster_name" {
  value = module.eks.cluster_name
}

output "cluster_endpoint" {
  value = module.eks.cluster_endpoint
}

output "kubeconfig_command" {
  value = "aws eks update-kubeconfig --name ${module.eks.cluster_name} --region ${var.region}"
}

output "datasets_bucket" {
  value = aws_s3_bucket.datasets.bucket
}

output "ecr_repositories" {
  value = { for k, r in aws_ecr_repository.platform : k => r.repository_url }
}

output "gpu_pools" {
  value = { for k, p in var.gpu_node_groups : k => "${p.instance_types[0]} x0-${p.max_size} (${p.gpus_per_node} GPU/node)" }
}
