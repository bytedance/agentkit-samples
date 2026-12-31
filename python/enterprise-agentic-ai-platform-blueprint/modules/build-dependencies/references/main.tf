# Existing CP parents remain read-only. This root can create only a missing bucket.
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

variable "region" { type = string }
variable "account_id" { type = string }
variable "user_id" { type = string }
variable "delivery_run" {
  type = string
  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{0,39}$", var.delivery_run))
    error_message = "Use a delivery run identifier of at most 40 lowercase letters, digits and hyphens."
  }
}
variable "tos_bucket" {
  type    = string
  default = null
}
variable "cp_workspace_id" {
  type = string
  validation {
    condition     = var.cp_workspace_id == null ? false : length(trimspace(var.cp_workspace_id)) > 0
    error_message = "Supply an independently verified CP workspace reference."
  }
}
variable "cp_pipeline_id" {
  type = string
  validation {
    condition     = var.cp_pipeline_id == null ? false : length(trimspace(var.cp_pipeline_id)) > 0
    error_message = "Supply an independently verified CP pipeline reference."
  }
}

locals {
  isolated = startswith(var.delivery_run, "s06-new-")
}

resource "volcenginecc_tos_bucket" "build" {
  count = var.tos_bucket == null ? 1 : 0
  name  = local.isolated ? "${var.delivery_run}-build" : "agentkit-build-${var.delivery_run}"
  # Match the ACL returned by Cloud Control, as in the full build root.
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

output "tos_bucket" {
  value = var.tos_bucket != null ? var.tos_bucket : one(volcenginecc_tos_bucket.build[*].name)
}
output "cp_workspace_id" { value = var.cp_workspace_id }
output "cp_pipeline_id" { value = var.cp_pipeline_id }
output "created" {
  value = {
    tos_bucket   = var.tos_bucket == null
    cp_workspace = false
    cp_pipeline  = false
  }
}
