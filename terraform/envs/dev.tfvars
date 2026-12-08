environment = "dev"
region      = "us-east-1"

gpu_node_groups = {
  t4 = {
    instance_types = ["g4dn.xlarge"]
    gpus_per_node  = 1
    max_size       = 2
    capacity_type  = "SPOT"
  }
}
