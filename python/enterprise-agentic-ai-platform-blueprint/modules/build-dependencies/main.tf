# Resource support is checked against the designated Provider's actual Schema.
terraform {
  required_version = ">= 1.11.0, < 2.0.0"
  required_providers {
    volcenginecc = {
      source  = "volcengine/volcenginecc"
      version = "= 0.0.84"
    }
  }
}

provider "volcenginecc" {
  region    = var.region
  endpoints = { cloudcontrolapi = "open.volcengineapi.com" }
}

variable "region" {
  type = string
}
variable "delivery_run" {
  type = string
  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{0,39}$", var.delivery_run))
    error_message = "Use a delivery run identifier of at most 40 lowercase letters, digits and hyphens."
  }
}
variable "account_id" {
  type = string
  validation {
    condition     = can(regex("^[1-9][0-9]{4,17}$", var.account_id))
    error_message = "Supply the independently verified account ID."
  }
}
variable "user_id" {
  type = string
  validation {
    condition     = can(regex("^(0|[1-9][0-9]{0,17})$", var.user_id))
    error_message = "Supply the independently verified execution user ID, or 0 for root."
  }
}
variable "tos_bucket" {
  type    = string
  default = null
}
variable "cp_workspace_id" {
  type    = string
  default = null
}
variable "cp_pipeline_id" {
  type    = string
  default = null
  validation {
    condition     = var.cp_pipeline_id == null || var.cp_workspace_id != null
    error_message = "An existing pipeline must include its workspace ID."
  }
}

locals {
  name_suffix = length(var.delivery_run) <= 26 ? var.delivery_run : "${substr(var.delivery_run, 0, 15)}-${substr(sha256(var.delivery_run), 0, 10)}"
  bucket      = var.tos_bucket != null ? var.tos_bucket : volcenginecc_tos_bucket.build[0].name
  workspace   = var.cp_workspace_id != null ? var.cp_workspace_id : volcenginecc_cp_workspace.build[0].id
  pipeline    = var.cp_pipeline_id != null ? var.cp_pipeline_id : volcenginecc_cp_pipeline.build[0].pipeline_id
  isolated    = startswith(var.delivery_run, "s06-new-")
}

resource "volcenginecc_tos_bucket" "build" {
  count = var.tos_bucket == null ? 1 : 0
  name  = local.isolated ? "${var.delivery_run}-build" : "agentkit-build-${var.delivery_run}"
  # Cloud Control reads back ACL, not the canned ACLGrant used on create.
  acl = {
    owner = { owner_id = var.account_id }
    grants = [{
      grantee = {
        type         = "CanonicalUser"
        grantee_id   = var.account_id
        display_name = null
        canned       = null
      }
      permission = "FULL_CONTROL"
    }]
  }
  tags = [
    { key = "blueprint", value = "launch-build-dependencies" },
    { key = "delivery-run", value = var.delivery_run },
  ]
}

resource "volcenginecc_cp_workspace" "build" {
  count       = var.cp_workspace_id == null ? 1 : 0
  name        = local.isolated ? "${local.name_suffix}-workspace" : "agentkit-cli-workspace-${local.name_suffix}"
  description = "Terraform build dependencies; delivery-run=${var.delivery_run}"
  visibility  = "Specified"
  visible_users = concat(
    [{ account_id = tonumber(var.account_id), user_id = 0 }],
    var.user_id == "0" ? [] : [{ account_id = tonumber(var.account_id), user_id = tonumber(var.user_id) }]
  )
}

resource "volcenginecc_cp_pipeline" "build" {
  count        = var.cp_pipeline_id == null ? 1 : 0
  workspace_id = local.workspace
  name         = local.isolated ? "${local.name_suffix}-pipeline" : "agentkit-cli-build-${local.name_suffix}"
  description  = "Terraform build dependencies; delivery-run=${var.delivery_run}"
  # The Provider compares the YAML as text. Keep the serialization returned by CP.
  spec = file("${path.module}/../cloud-pipeline.yaml")
  # Terraform iterates this map by key, matching the Cloud Control readback.
  parameters = [
    for key, parameter in { for p in jsondecode(file("${path.module}/../cloud-pipeline-parameters.json")) : p.Key => p } : {
      key = key
      value = (key == "TOS_BUCKET_NAME" ? local.bucket :
      key == "TOS_REGION" ? var.region : parameter.Value)
      dynamic = parameter.Dynamic
      secret  = parameter.Secret
    }
  ]
}

output "tos_bucket" {
  value = local.bucket
}
output "cp_workspace_id" {
  value = local.workspace
}
output "cp_pipeline_id" {
  value = local.pipeline
}
output "created" {
  value = {
    tos_bucket   = var.tos_bucket == null
    cp_workspace = var.cp_workspace_id == null
    cp_pipeline  = var.cp_pipeline_id == null
  }
}
