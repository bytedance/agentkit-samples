variable "runtime_image_build" {
  description = "AgentKit CLI cloud build. CR resources may be created by Terraform; TOS and Code Pipeline are existing references."
  type = object({
    registry            = string
    namespace           = string
    repository          = string
    existing_registry   = optional(bool, false)
    existing_namespace  = optional(bool, false)
    existing_repository = optional(bool, false)
    public_endpoint     = optional(bool, false)
    tos_bucket          = optional(string)
    cp_workspace_id     = optional(string)
    cp_pipeline_id      = optional(string)
  })
  default = null

  validation {
    condition = var.runtime_image_build == null ? true : try(
      can(regex("^[a-z][a-z0-9-]{1,28}[a-z0-9]$", var.runtime_image_build.registry)) &&
      length(var.runtime_image_build.namespace) >= 2 && length(var.runtime_image_build.namespace) <= 90 &&
      can(regex("^[a-z0-9]+([._-][a-z0-9]+)*$", var.runtime_image_build.namespace)) &&
      length(var.runtime_image_build.repository) <= 128 &&
      can(regex("^[a-z0-9]+(([./]|-+|_{1,2})[a-z0-9]+)*$", var.runtime_image_build.repository)) &&
      (!var.runtime_image_build.existing_namespace || var.runtime_image_build.existing_registry) &&
      (!var.runtime_image_build.existing_repository || var.runtime_image_build.existing_namespace) &&
      (!var.runtime_image_build.existing_registry || !var.runtime_image_build.public_endpoint),
      false
    )
    error_message = "Supply valid CR names. An existing repository requires an existing namespace and registry. Only a new registry can configure its public endpoint."
  }
}

locals {
  image_build          = var.runtime_image_build
  build_context        = "${path.module}/../runtime"
  platform             = "linux/amd64"
  agentkit_cli_version = "0.57.4"
  build_fingerprint = sha256(join(":", [
    filesha256("${local.build_context}/Dockerfile"),
    filesha256("${local.build_context}/model_key_bootstrap.py"),
    filesha256("${local.build_context}/.dockerignore"),
    filesha256("${path.module}/../../../engine/runtime_model_key.py"),
    local.platform,
    local.agentkit_cli_version,
    filesha256("${path.module}/../../../modules/cloud-pipeline.yaml"),
  ]))
  target_registry = coalesce(one(volcenginecc_cr_registry.s01[*].name), one(data.volcenginecc_cr_registry.s01[*].name), "unused")
  namespace_name  = coalesce(one(volcenginecc_cr_name_space.s01[*].name), one(data.volcenginecc_cr_name_space.s01[*].name), "unused")
  repository_name = coalesce(one(volcenginecc_cr_repository.s01[*].name), one(data.volcenginecc_cr_repository.s01[*].name), "unused")
  repository_url  = local.image_build == null ? null : "${local.target_registry}-${var.region}.cr.volces.com/${local.namespace_name}/${local.repository_name}"
}

resource "volcenginecc_cr_registry" "s01" {
  count    = local.image_build == null ? 0 : (local.image_build.existing_registry ? 0 : 1)
  name     = local.image_build.registry
  type     = "Enterprise"
  endpoint = { enabled = local.image_build.public_endpoint }
  tags     = [for item in local.resource_tags_native : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
}

data "volcenginecc_cr_registry" "s01" {
  count = local.image_build == null ? 0 : (local.image_build.existing_registry ? 1 : 0)
  id    = local.image_build.registry
}

resource "volcenginecc_cr_name_space" "s01" {
  count    = local.image_build == null ? 0 : (local.image_build.existing_namespace ? 0 : 1)
  registry = local.target_registry
  name     = local.image_build.namespace
}

data "volcenginecc_cr_name_space" "s01" {
  count = local.image_build == null ? 0 : (local.image_build.existing_namespace ? 1 : 0)
  id    = "${local.target_registry}|${local.image_build.namespace}"
}

resource "volcenginecc_cr_repository" "s01" {
  count        = local.image_build == null ? 0 : (local.image_build.existing_repository ? 0 : 1)
  registry     = local.target_registry
  namespace    = local.namespace_name
  name         = local.image_build.repository
  access_level = "Private"
  description  = "VeADK image for S01 delivery ${var.delivery_run}"
}

data "volcenginecc_cr_repository" "s01" {
  count = local.image_build == null ? 0 : (local.image_build.existing_repository ? 1 : 0)
  id    = "${local.target_registry}|${local.namespace_name}|${local.image_build.repository}"
}

resource "terraform_data" "publish_image" {
  count = local.image_build == null ? 0 : 1
  input = {
    tag = "${local.repository_url}:s01-${var.delivery_run}-${substr(local.build_fingerprint, 0, 24)}"
  }
  triggers_replace = [local.repository_url, var.delivery_run, local.build_fingerprint]

  provisioner "local-exec" {
    command = "python3 \"$S01_IMAGE_SCRIPT\" build"
    environment = {
      S01_IMAGE_SCRIPT      = abspath("${path.module}/image_artifact.py")
      S01_IMAGE_TAG         = self.input.tag
      S01_IMAGE_PLATFORM    = local.platform
      S01_BUILD_CONTEXT     = abspath(local.build_context)
      S01_BUILD_FINGERPRINT = local.build_fingerprint
      S01_DELIVERY_RUN      = var.delivery_run
      S01_IMAGE_RECEIPT     = "${var.image_receipt_directory}/${local.build_fingerprint}.json"
      S01_CLOUD_BUILD = jsonencode({
        tos_bucket      = local.image_build.tos_bucket
        cp_workspace_id = local.image_build.cp_workspace_id
        cp_pipeline_id  = local.image_build.cp_pipeline_id
      })
    }
  }

  lifecycle {
    precondition {
      condition     = alltrue([for v in [local.image_build.tos_bucket, local.image_build.cp_workspace_id, local.image_build.cp_pipeline_id] : v != null && v != ""])
      error_message = "AgentKit cloud build requires verified existing TOS bucket and Code Pipeline references."
    }
  }
}

variable "image_receipt_directory" {
  description = "Private image receipt directory outside the repository; contains no credentials."
  type        = string
  default     = "/tmp/s01-image-receipts"
}

data "external" "published_image" {
  count   = local.image_build == null ? 0 : 1
  program = ["python3", "${path.module}/image_artifact.py", "resolve"]
  query = {
    tag         = terraform_data.publish_image[0].output.tag
    receipt     = "${var.image_receipt_directory}/${local.build_fingerprint}.json"
    fingerprint = local.build_fingerprint
  }
}

output "runtime_image_digest" {
  description = "Remote S01 image reference resolved from its publication tag."
  value       = local.runtime_resolved_image
}

output "runtime_image_tag" {
  description = "Runtime artifact tag; verify the OCI digest separately."
  value       = local.runtime_artifact_tag
}
