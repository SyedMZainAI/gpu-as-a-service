environment = "prod"
region      = "us-east-1"

gpu_node_groups = {
  t4 = {
    instance_types = ["g4dn.xlarge"]
    gpus_per_node  = 1
    max_size       = 6
  }
  a10g = {
    instance_types = ["g5.12xlarge"]
    gpus_per_node  = 4
    max_size       = 4
  }
  a100 = {
    instance_types = ["p4d.24xlarge"]
    gpus_per_node  = 8
    max_size       = 1
  }
}
