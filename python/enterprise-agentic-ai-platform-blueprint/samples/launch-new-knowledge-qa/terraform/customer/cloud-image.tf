# Resource support is checked against the designated Provider's actual Schema.
variable "cloud_image" {
  description = "Frozen cloud build references; only a missing TOS bucket can be created by this plan."
  type = object({
    tos_bucket      = string
    cp_workspace_id = string
    cp_pipeline_id  = string
    tools           = string
    receipt         = string
    account_id      = string
    delivery_run    = string
    user_id         = optional(string, "0")
  })
  default = null
  validation {
    condition     = var.prebuilt_image != null || var.cloud_image != null
    error_message = "Supply cloud_image when Terraform builds the Runtime image."
  }
  validation {
    condition = var.prebuilt_image != null || try(
      length(trimspace(var.cloud_image.cp_workspace_id)) > 0 &&
    length(trimspace(var.cloud_image.cp_pipeline_id)) > 0, false)
    error_message = "S04_BUILD_CP_REFERENCES_REQUIRED: Supply a verified CP workspace and pipeline."
  }
}

locals {
  build_bucket = var.prebuilt_image != null ? null : var.cloud_image.tos_bucket != null ? var.cloud_image.tos_bucket : volcenginecc_tos_bucket.build[0].name
  resolved_cloud_image = var.prebuilt_image != null ? null : merge(var.cloud_image, {
    tos_bucket = local.build_bucket
  })
}

# Same reviewed YAML and parameter contract as S01/S02 build-dependencies.
resource "volcenginecc_tos_bucket" "build" {
  count     = var.prebuilt_image == null && try(var.cloud_image.tos_bucket == null, false) ? 1 : 0
  name      = "agentkit-build-${var.name}"
  acl_grant = { acl = "private" }
  tags      = [for item in local.tags : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
}

output "build_dependencies" {
  value = var.prebuilt_image != null ? null : {
    tos_bucket      = local.build_bucket
    cp_workspace_id = var.cloud_image.cp_workspace_id
    cp_pipeline_id  = var.cloud_image.cp_pipeline_id
    created = {
      tos_bucket   = var.cloud_image.tos_bucket == null
      cp_workspace = false
      cp_pipeline  = false
    }
  }
}

data "external" "published_image" {
  count      = var.prebuilt_image == null ? 1 : 0
  depends_on = [terraform_data.publish_image]
  program    = ["python3", "${path.module}/../hosted-runtime/publish_image.py", "resolve"]
  query = {
    tag         = local.image_tag
    receipt     = var.cloud_image.receipt
    fingerprint = local.fingerprint
  }
}
