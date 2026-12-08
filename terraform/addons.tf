# ---------------------------------------------------------------------------- IAM for the autoscaler
module "cluster_autoscaler_irsa" {
  source  = "terraform-aws-modules/iam/aws//modules/iam-role-for-service-accounts-eks"
  version = "~> 5.44"

  role_name                        = "${local.cluster_name}-cluster-autoscaler"
  attach_cluster_autoscaler_policy = true
  cluster_autoscaler_cluster_names = [module.eks.cluster_name]

  oidc_providers = {
    main = {
      provider_arn               = module.eks.oidc_provider_arn
      namespace_service_accounts = ["kube-system:cluster-autoscaler"]
    }
  }
}

# ---------------------------------------------------------------------------- cluster add-ons
# Exposes nvidia.com/gpu on GPU nodes (drivers come with the EKS GPU AMI)
resource "helm_release" "nvidia_device_plugin" {
  name             = "nvidia-device-plugin"
  repository       = "https://nvidia.github.io/k8s-device-plugin"
  chart            = "nvidia-device-plugin"
  version          = "0.16.2"
  namespace        = "nvidia-device-plugin"
  create_namespace = true

  values = [yamlencode({
    affinity = {
      nodeAffinity = {
        requiredDuringSchedulingIgnoredDuringExecution = {
          nodeSelectorTerms = [{
            matchExpressions = [{ key = "gpu.platform/type", operator = "Exists" }]
          }]
        }
      }
    }
    tolerations = [{ key = "nvidia.com/gpu", operator = "Exists", effect = "NoSchedule" }]
  })]
}

# Adds GPU nodes when instances are waiting for GPUs, removes them when idle
resource "helm_release" "cluster_autoscaler" {
  name       = "cluster-autoscaler"
  repository = "https://kubernetes.github.io/autoscaler"
  chart      = "cluster-autoscaler"
  version    = "9.43.0"
  namespace  = "kube-system"

  values = [yamlencode({
    autoDiscovery = { clusterName = module.eks.cluster_name }
    awsRegion     = var.region
    rbac = {
      serviceAccount = {
        name        = "cluster-autoscaler"
        annotations = { "eks.amazonaws.com/role-arn" = module.cluster_autoscaler_irsa.iam_role_arn }
      }
    }
    extraArgs = {
      "scale-down-unneeded-time"      = "5m"
      "scale-down-delay-after-add"    = "5m"
      "skip-nodes-with-local-storage" = false
      "balance-similar-node-groups"   = true
      "expander"                      = "least-waste"
    }
    nodeSelector = { "gpu.platform/pool" = "system" }
  })]
}

# ---------------------------------------------------------------------------- the platform itself
resource "helm_release" "gpu_platform" {
  name             = "gpu-platform"
  chart            = "${path.module}/../charts/gpu-platform"
  namespace        = "gpu-platform"
  create_namespace = true

  values = [yamlencode({
    image = {
      repository = var.platform_image != "" ? split(":", var.platform_image)[0] : aws_ecr_repository.platform["api"].repository_url
      tag        = var.platform_image != "" ? split(":", var.platform_image)[1] : "latest"
    }
    defaultTenantGpuQuota = var.default_tenant_gpu_quota
    ingress = {
      enabled   = true
      className = "alb"
      annotations = {
        "alb.ingress.kubernetes.io/scheme"      = "internet-facing"
        "alb.ingress.kubernetes.io/target-type" = "ip"
      }
    }
  })]

  depends_on = [helm_release.nvidia_device_plugin, helm_release.cluster_autoscaler]
}
