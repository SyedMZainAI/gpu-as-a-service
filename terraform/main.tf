data "aws_availability_zones" "available" {
  state = "available"
}

locals {
  cluster_name = "${var.name}-${var.environment}"
  azs          = slice(data.aws_availability_zones.available.names, 0, 3)

  tags = {
    Project     = "gpu-as-a-service"
    Environment = var.environment
    ManagedBy   = "terraform"
  }
}

# ---------------------------------------------------------------------------- network
module "vpc" {
  source  = "terraform-aws-modules/vpc/aws"
  version = "~> 5.13"

  name = local.cluster_name
  cidr = var.vpc_cidr
  azs  = local.azs

  private_subnets = [for i, _ in local.azs : cidrsubnet(var.vpc_cidr, 4, i)]
  public_subnets  = [for i, _ in local.azs : cidrsubnet(var.vpc_cidr, 8, 48 + i)]

  enable_nat_gateway = true
  single_nat_gateway = var.environment != "prod"

  public_subnet_tags = {
    "kubernetes.io/role/elb" = 1
  }

  private_subnet_tags = {
    "kubernetes.io/role/internal-elb" = 1
  }
}

# ---------------------------------------------------------------------------- EKS
module "eks" {
  source  = "terraform-aws-modules/eks/aws"
  version = "~> 20.24"

  cluster_name    = local.cluster_name
  cluster_version = var.kubernetes_version

  vpc_id     = module.vpc.vpc_id
  subnet_ids = module.vpc.private_subnets

  cluster_endpoint_public_access           = true
  enable_cluster_creator_admin_permissions = true
  enable_irsa                              = true

  cluster_addons = {
    coredns                = {}
    kube-proxy             = {}
    vpc-cni                = {}
    eks-pod-identity-agent = {}
  }

  eks_managed_node_groups = merge(
    {
      # always-on pool for the control plane API, autoscaler and device plugin
      system = {
        instance_types = ["m6i.large"]
        min_size       = 2
        max_size       = 3
        desired_size   = 2
        labels = {
          "gpu.platform/pool" = "system"
        }
      }
    },
    {
      for key, pool in var.gpu_node_groups : "gpu-${key}" => {
        ami_type       = "AL2_x86_64_GPU"
        instance_types = pool.instance_types
        capacity_type  = pool.capacity_type
        min_size       = 0
        desired_size   = 0
        max_size       = pool.max_size
        disk_size      = 200

        labels = {
          "gpu.platform/type" = key
        }

        taints = {
          gpu = {
            key    = "nvidia.com/gpu"
            value  = "present"
            effect = "NO_SCHEDULE"
          }
        }
      }
    }
  )
}

# Cluster Autoscaler can only scale a node group up from 0 if the ASG tells it which
# labels, taints and GPUs a new node will have.
locals {
  asg_template_tags = merge([
    for key, pool in var.gpu_node_groups : {
      "${key}/label" = {
        asg   = module.eks.eks_managed_node_groups["gpu-${key}"].node_group_autoscaling_group_names[0]
        key   = "k8s.io/cluster-autoscaler/node-template/label/gpu.platform/type"
        value = key
      }
      "${key}/taint" = {
        asg   = module.eks.eks_managed_node_groups["gpu-${key}"].node_group_autoscaling_group_names[0]
        key   = "k8s.io/cluster-autoscaler/node-template/taint/nvidia.com/gpu"
        value = "present:NoSchedule"
      }
      "${key}/gpus" = {
        asg   = module.eks.eks_managed_node_groups["gpu-${key}"].node_group_autoscaling_group_names[0]
        key   = "k8s.io/cluster-autoscaler/node-template/resources/nvidia.com/gpu"
        value = tostring(pool.gpus_per_node)
      }
    }
  ]...)
}

resource "aws_autoscaling_group_tag" "gpu_node_template" {
  for_each = local.asg_template_tags

  autoscaling_group_name = each.value.asg

  tag {
    key                 = each.value.key
    value               = each.value.value
    propagate_at_launch = false
  }
}
