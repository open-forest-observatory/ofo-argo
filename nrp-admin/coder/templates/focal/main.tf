# Coder workspace template for NRP, adapted from
# https://github.com/coder/coder/tree/main/examples/templates/kubernetes
# NRP-specific changes: requests == limits (20% rule), rook-ceph-block home PVC,
# preferred US-West node affinity (same region as the storage), excluded broken nodes, path-based code-server,
# optional single-GPU toggle, optional OFO image (images/workspace: Selkies KDE desktop) with desktop +
# JupyterLab apps.

terraform {
  required_providers {
    # Pinned to the versions resolved at first push (no .terraform.lock.hcl is committed).
    coder = {
      source  = "coder/coder"
      version = "~> 2.20.0"
    }
    kubernetes = {
      source  = "hashicorp/kubernetes"
      version = "~> 3.6.0"
    }
  }
}

variable "namespace" {
  type        = string
  default     = "ucdavis-focal"
  description = "Namespace workspaces are created in (must be the Coder server's namespace for its ServiceAccount RBAC)."
}

provider "coder" {}

# In-cluster auth via the Coder server's ServiceAccount.
provider "kubernetes" {}

data "coder_workspace" "me" {}
data "coder_workspace_owner" "me" {}

data "coder_parameter" "cpu" {
  name         = "cpu"
  display_name = "CPU cores"
  default      = "2"
  mutable      = true
  option {
    name  = "1 core"
    value = "1"
  }
  option {
    name  = "2 cores"
    value = "2"
  }
  option {
    name  = "4 cores"
    value = "4"
  }
  option {
    name  = "8 cores"
    value = "8"
  }
}

data "coder_parameter" "memory" {
  name         = "memory"
  display_name = "Memory (GB)"
  default      = "4"
  mutable      = true
  option {
    name  = "2 GB"
    value = "2"
  }
  option {
    name  = "4 GB"
    value = "4"
  }
  option {
    name  = "8 GB"
    value = "8"
  }
  option {
    name  = "16 GB"
    value = "16"
  }
  option {
    name  = "32 GB"
    value = "32"
  }
}

data "coder_parameter" "home_disk_size" {
  name         = "home_disk_size"
  display_name = "Home disk size (GB)"
  default      = "20"
  type         = "number"
  mutable      = false
  validation {
    min = 5
    max = 200
  }
}

data "coder_parameter" "gpu" {
  name         = "gpu"
  display_name = "Attach a GPU"
  description  = "Adds one NVIDIA GPU."
  type         = "bool"
  default      = "false"
  mutable      = true
}

data "coder_parameter" "image" {
  name         = "image"
  display_name = "Image"
  description  = "Container image. Switching keeps your home directory."
  type         = "string"
  default      = "ghcr.io/open-forest-observatory/coder-workspace-selkies"
  mutable      = true
  option {
    # Built from nrp-admin/coder/images/workspace by GitHub Actions: OFO tools on Selkies' KDE Plasma
    # desktop image (uses the GPU if one is attached).
    name  = "OFO dev image with Ubuntu 26.04 and KDE desktop (Selkies remote desktop)"
    value = "ghcr.io/open-forest-observatory/coder-workspace-selkies"
  }
  option {
    name  = "Ubuntu stock image (terminal + code-server)"
    value = "codercom/enterprise-base:ubuntu"
  }
}

data "coder_parameter" "image_tag" {
  name         = "image_tag"
  display_name = "OFO image tag"
  description  = "Only used with the OFO images. `latest` = built from main. For testing, enter a branch tag (e.g. `dy-nrp-coder`) or a commit tag (e.g. `sha-8c0ca20`)."
  type         = "string"
  default      = "latest"
  mutable      = true
  validation {
    regex = "^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$"
    error = "Not a valid image tag."
  }
}

locals {
  # Nodes workspaces must never land on. Keep in sync with helm/values.yaml and postgres/coder-db.yaml;
  # see README "Excluded nodes" for why each is listed.
  excluded_nodes = ["ucm-fiona01.ucmerced.edu"]

  # Where the team's shared volume (PVC ofo-share) appears in every workspace.
  shared_mount = "/ofo-share"

  is_selkies_image = data.coder_parameter.image.value == "ghcr.io/open-forest-observatory/coder-workspace-selkies"
  is_ofo_image     = local.is_selkies_image # the only OFO image, for now
  image            = local.is_ofo_image ? "${data.coder_parameter.image.value}:${data.coder_parameter.image_tag.value}" : data.coder_parameter.image.value

  # UID 1000 is `ubuntu` in the OFO image and `coder` in the stock Coder image.
  home_dir = local.is_ofo_image ? "/home/ubuntu" : "/home/coder"
  # Selkies image: `sudo` is a fakeroot alias, `sudo-root` is real root. Hand the (new) home volume
  # to the user before the agent starts, as NRP's Selkies template does. Same for the top folder of
  # /ofo-share: CephFS ignores fsGroup, so a new volume's root is root:root 755. Not recursive, so it's
  # instant; every workspace user is UID 1000, so this makes the share writable for all of them.
  container_command = local.is_selkies_image ? "sudo-root chown ubuntu:ubuntu /home/ubuntu /ofo-share; ${coder_agent.main.init_script}" : coder_agent.main.init_script

  # Path at which Coder serves this workspace's path-based apps (agent name is "main").
  app_path_prefix = "/@${data.coder_workspace_owner.me.name}/${data.coder_workspace.me.name}.main/apps"

  # Extended resources (GPUs) must have requests == limits.
  gpu_resources = data.coder_parameter.gpu.value == "true" ? { "nvidia.com/gpu" = "1" } : {}

  labels = {
    "app.kubernetes.io/name"     = "coder-workspace"
    "app.kubernetes.io/instance" = "coder-workspace-${data.coder_workspace.me.id}"
    "app.kubernetes.io/part-of"  = "coder"
    "com.coder.workspace.id"     = data.coder_workspace.me.id
    "com.coder.workspace.name"   = data.coder_workspace.me.name
    "com.coder.user.id"          = data.coder_workspace_owner.me.id
    "com.coder.user.username"    = data.coder_workspace_owner.me.name
  }
}

resource "coder_agent" "main" {
  os   = "linux"
  arch = "amd64"
  # Seconds before Coder flags the agent as "taking too long to connect" (default 120). First pulls of
  # the OFO images on a node take ~3.5 min; this only affects the warning, not the workspace itself.
  connection_timeout = 240
  startup_script     = <<-EOT
    set -e
    # Seed a fresh home volume with the image's skeleton files on first start.
    if [ ! -f ~/.init_done ]; then
      cp -rT /etc/skel ~
      touch ~/.init_done
    fi
    # Metashape GUI license: point it at the floating license server given in AGISOFT_FLS (host:port).
    if [ -d /opt/metashape-pro ] && [ -n "$${AGISOFT_FLS:-}" ]; then
      printf '[license_server]\nhost = %s\nport = %s\n' "$${AGISOFT_FLS%:*}" "$${AGISOFT_FLS##*:}" \
        > /opt/metashape-pro/server.lic
    fi
    # OFO image: start JupyterLab (:8888). Its desktop is started by the selkies module.
    # JupyterLab runs from the image env (/opt/envs/ofo), which is never on PATH; use its full path.
    if [ -x /opt/envs/ofo/bin/jupyter-lab ]; then
      nohup /opt/envs/ofo/bin/jupyter-lab --no-browser --ServerApp.ip=127.0.0.1 --ServerApp.port=8888 \
        --ServerApp.token='' --ServerApp.password='' --ServerApp.allow_remote_access=True \
        --ServerApp.base_url='${local.app_path_prefix}/jupyter/' \
        --ServerApp.root_dir="$HOME" >/tmp/jupyter.log 2>&1 &
    fi
  EOT

  metadata {
    display_name = "CPU Usage"
    key          = "cpu"
    script       = "coder stat cpu"
    interval     = 10
    timeout      = 1
  }
  metadata {
    display_name = "RAM Usage"
    key          = "mem"
    script       = "coder stat mem"
    interval     = 10
    timeout      = 1
  }
  metadata {
    display_name = "Home Disk"
    key          = "home"
    script       = "coder stat disk --path $HOME"
    interval     = 60
    timeout      = 1
  }
}

module "code-server" {
  count     = data.coder_workspace.me.start_count
  source    = "registry.coder.com/coder/code-server/coder"
  version   = "~> 1.6.0"
  agent_id  = coder_agent.main.id
  subdomain = false # no wildcard access URL on NRP; serve from a path
  open_in   = "tab"
  order     = 1
}

# Selkies desktop app: the module starts `selkies session` (KDE) on :8080 and adds the app.
# subdomain = false because we have no wildcard access URL; Selkies' support for being served under
# a path prefix is undocumented, so if the app loads but doesn't connect, this is the likely cause.
module "selkies" {
  count               = local.is_selkies_image ? data.coder_workspace.me.start_count : 0
  source              = "./modules/selkies" # vendored copy of upstream addons/coder; see its UPSTREAM.md
  agent_id            = coder_agent.main.id
  desktop_environment = "kde"
  subdomain           = false
  open_in             = "tab" # added in our copy; upstream always opens a popup window
  order               = 2
}

resource "coder_app" "jupyter" {
  count        = local.is_ofo_image ? data.coder_workspace.me.start_count : 0
  agent_id     = coder_agent.main.id
  slug         = "jupyter"
  display_name = "JupyterLab"
  icon         = "/icon/jupyter.svg"
  url          = "http://localhost:8888${local.app_path_prefix}/jupyter/"
  subdomain    = false
  share        = "owner"
  open_in      = "tab"
  order        = 3
  healthcheck {
    url       = "http://localhost:8888${local.app_path_prefix}/jupyter/api"
    interval  = 5
    threshold = 15
  }
}

resource "kubernetes_persistent_volume_claim_v1" "home" {
  metadata {
    name      = "coder-${data.coder_workspace.me.id}-home"
    namespace = var.namespace
    labels    = merge(local.labels, { "app.kubernetes.io/component" = "home" })
  }
  wait_until_bound = false
  spec {
    access_modes       = ["ReadWriteOnce"]
    storage_class_name = "rook-ceph-block"
    resources {
      requests = {
        storage = "${data.coder_parameter.home_disk_size.value}Gi"
      }
    }
  }
  # Home volume persists across workspace stop/start; deleted only with the workspace.
  lifecycle {
    ignore_changes = all
  }
}

# Deployment exists only while the workspace is running (start_count = 0 when stopped),
# so stopped workspaces hold no compute -- important for NRP's idle-resource rules.
resource "kubernetes_deployment_v1" "main" {
  count            = data.coder_workspace.me.start_count
  depends_on       = [kubernetes_persistent_volume_claim_v1.home]
  wait_for_rollout = false

  metadata {
    name      = "coder-${data.coder_workspace.me.id}"
    namespace = var.namespace
    labels    = merge(local.labels, { "app.kubernetes.io/component" = "workspace" })
  }

  spec {
    replicas = 1
    selector {
      match_labels = local.labels
    }
    strategy {
      type = "Recreate"
    }

    template {
      metadata {
        labels = local.labels
      }
      spec {
        security_context {
          run_as_user     = 1000
          fs_group        = 1000
          run_as_non_root = true
          # Give volumes group 1000 only if their top folder doesn't already have it. The default
          # ("Always") re-chowns every file on every start, which would crawl the 4 TiB shared volume.
          fs_group_change_policy = "OnRootMismatch"
        }

        container {
          name              = "dev"
          image             = local.image
          # Always re-checks the tag's digest; unchanged layers are reused from the node's cache.
          image_pull_policy = "Always"
          command           = ["sh", "-c", local.container_command]
          security_context {
            run_as_user = "1000"
          }
          env {
            name  = "CODER_AGENT_TOKEN"
            value = coder_agent.main.token
          }
          # Metashape floating license server, same secret the Argo workflows use (optional).
          env {
            name = "AGISOFT_FLS"
            value_from {
              secret_key_ref {
                name     = "agisoft-license"
                key      = "license_server"
                optional = true
              }
            }
          }
          # Selkies image: NRP's TURN server, used if a session switches to the WebRTC transport.
          env {
            name  = "SELKIES_TURN_REST_URI"
            value = "http://turn-rest.nrp-nautilus.io"
          }
          env {
            name  = "SELKIES_TURN_PROTOCOL"
            value = "tcp"
          }
          # NRP: limits must be within 20% of requests -> keep them equal.
          resources {
            requests = merge({
              cpu    = data.coder_parameter.cpu.value
              memory = "${data.coder_parameter.memory.value}Gi"
            }, local.gpu_resources)
            limits = merge({
              cpu    = data.coder_parameter.cpu.value
              memory = "${data.coder_parameter.memory.value}Gi"
            }, local.gpu_resources)
          }
          volume_mount {
            mount_path = local.home_dir
            name       = "home"
          }
          # Larger /dev/shm (default is 64 MiB) for PyTorch data loaders, browsers, etc.
          # Memory-backed: usage counts toward the workspace's memory limit.
          volume_mount {
            mount_path = "/dev/shm"
            name       = "dshm"
          }
          # Team-wide shared storage: one CephFS volume, read-write in every workspace (see README
          # "Shared storage" and shared/ofo-share.yaml).
          volume_mount {
            mount_path = local.shared_mount
            name       = "ofo-share"
          }
        }

        volume {
          name = "home"
          persistent_volume_claim {
            claim_name = kubernetes_persistent_volume_claim_v1.home.metadata[0].name
          }
        }

        volume {
          name = "dshm"
          empty_dir {
            medium = "Memory"
          }
        }

        # Created once outside the template (kubectl apply -f shared/ofo-share.yaml), so it outlives
        # workspaces. If it's missing, workspaces stay Pending until it exists.
        volume {
          name = "ofo-share"
          persistent_volume_claim {
            claim_name = "ofo-share"
          }
        }

        # rook-ceph-block lives in US West; prefer nodes there for disk I/O. Never schedule on nodes
        # known to be broken (local.excluded_nodes; see README "Excluded nodes").
        affinity {
          node_affinity {
            required_during_scheduling_ignored_during_execution {
              node_selector_term {
                match_expressions {
                  key      = "kubernetes.io/hostname"
                  operator = "NotIn"
                  values   = local.excluded_nodes
                }
              }
            }
            preferred_during_scheduling_ignored_during_execution {
              weight = 100
              preference {
                match_expressions {
                  key      = "topology.kubernetes.io/region"
                  operator = "In"
                  values   = ["us-west"]
                }
              }
            }
          }
        }
      }
    }
  }
}
