variable "name" {
  description = "Name prefix for all resources"
  type        = string
  default     = "gpuaas"
}

variable "environment" {
  description = "Environment name (dev, staging, prod)"
  type        = string
  default     = "dev"
}

variable "region" {
  description = "AWS region"
  type        = string
  default     = "us-east-1"
}

variable "kubernetes_version" {
  description = "EKS control plane version"
  type        = string
  default     = "1.31"
}

variable "vpc_cidr" {
  description = "CIDR block for the VPC"
  type        = string
  default     = "10.40.0.0/16"
}

variable "gpu_node_groups" {
  description = "GPU pools. Each pool scales from 0, so idle GPUs cost nothing."
  type = map(object({
    instance_types = list(string)
    gpus_per_node  = number
    max_size       = number
    capacity_type  = optional(string, "ON_DEMAND")
  }))
  default = {
    t4 = {
      instance_types = ["g4dn.xlarge"]
      gpus_per_node  = 1
      max_size       = 4
    }
    a10g = {
      instance_types = ["g5.12xlarge"]
      gpus_per_node  = 4
      max_size       = 2
    }
  }
}

variable "platform_image" {
  description = "Control-plane API image (pushed to the ECR repo created here)"
  type        = string
  default     = ""
}

variable "default_tenant_gpu_quota" {
  description = "GPUs a new client may use at the same time"
  type        = number
  default     = 4
}
