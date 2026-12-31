variable "runtime_image_build" {
  type = object({
    registry          = string, namespace = string, repository = string
    existing_registry = bool, existing_namespace = bool, existing_repository = bool
    public_endpoint   = optional(bool, false)
    tos_bucket        = optional(string)
    cp_workspace_id   = optional(string)
    cp_pipeline_id    = optional(string)
  })
  default = null
  validation {
    condition = var.runtime_image_build == null ? true : (
      can(regex("^[a-z][a-z0-9-]{1,28}[a-z0-9]$", var.runtime_image_build.registry)) &&
      length(var.runtime_image_build.namespace) >= 2 && length(var.runtime_image_build.namespace) <= 90 &&
      can(regex("^[a-z0-9]+([._-][a-z0-9]+)*$", var.runtime_image_build.namespace)) &&
      length(var.runtime_image_build.repository) <= 128 &&
      can(regex("^[a-z0-9]+(([./]|-+|_{1,2})[a-z0-9]+)*$", var.runtime_image_build.repository)) &&
      (!var.runtime_image_build.existing_namespace || var.runtime_image_build.existing_registry) &&
      (!var.runtime_image_build.existing_repository || var.runtime_image_build.existing_namespace) &&
      (!var.runtime_image_build.existing_registry || !var.runtime_image_build.public_endpoint)
    )
    error_message = "Supply valid CR names. Existing children require existing parents; only new registries may configure the endpoint."
  }
}
locals {
  build_context        = "${path.module}/.."
  platform             = "linux/amd64"
  build_files          = [for input in jsondecode(file("${local.build_context}/runtime/build-inputs.json")) : input.source]
  agentkit_cli_version = "0.57.4"
  build_fingerprint = var.runtime_image_build == null ? null : sha256(join(":", concat(
    [for file in local.build_files : filesha256("${local.build_context}/${file}")],
    [filesha256("${path.module}/../../../engine/runtime_model_key.py"),
    local.platform, local.agentkit_cli_version, filesha256("${path.module}/../../../modules/cloud-pipeline.yaml")]
  )))
  repository_url   = var.runtime_image_build == null ? null : "${var.runtime_image_build.registry}-${var.region}.cr.volces.com/${var.runtime_image_build.namespace}/${var.runtime_image_build.repository}"
  target_registry  = var.runtime_image_build == null ? null : coalesce(one(volcenginecc_cr_registry.s02[*].name), one(data.volcenginecc_cr_registry.s02[*].name))
  target_namespace = var.runtime_image_build == null ? null : coalesce(one(volcenginecc_cr_name_space.s02[*].name), one(data.volcenginecc_cr_name_space.s02[*].name))
}
resource "volcenginecc_cr_registry" "s02" {
  count    = var.runtime_image_build == null ? 0 : var.runtime_image_build.existing_registry ? 0 : 1
  name     = var.runtime_image_build.registry
  type     = "Enterprise"
  endpoint = { enabled = var.runtime_image_build.public_endpoint }
  tags     = [for item in local.tags_native : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
}
data "volcenginecc_cr_registry" "s02" {
  count = var.runtime_image_build == null ? 0 : var.runtime_image_build.existing_registry ? 1 : 0
  id    = var.runtime_image_build.registry
}
resource "volcenginecc_cr_name_space" "s02" {
  count    = var.runtime_image_build == null ? 0 : var.runtime_image_build.existing_namespace ? 0 : 1
  registry = local.target_registry
  name     = var.runtime_image_build.namespace
}
data "volcenginecc_cr_name_space" "s02" {
  count = var.runtime_image_build == null ? 0 : var.runtime_image_build.existing_namespace ? 1 : 0
  id    = "${local.target_registry}|${var.runtime_image_build.namespace}"
}
resource "volcenginecc_cr_repository" "s02" {
  count        = var.runtime_image_build == null ? 0 : var.runtime_image_build.existing_repository ? 0 : 1
  registry     = local.target_registry
  namespace    = local.target_namespace
  name         = var.runtime_image_build.repository
  access_level = "Private"
  description  = "S02 migration ${var.delivery_run}"
}
data "volcenginecc_cr_repository" "s02" {
  count = var.runtime_image_build == null ? 0 : var.runtime_image_build.existing_repository ? 1 : 0
  id    = "${var.runtime_image_build.registry}|${var.runtime_image_build.namespace}|${var.runtime_image_build.repository}"
}
moved {
  from = terraform_data.publish_image
  to   = terraform_data.publish_image[0]
}

resource "terraform_data" "publish_image" {
  count            = var.runtime_image_build == null ? 0 : 1
  input            = { tag = "${local.repository_url}:s02-${var.delivery_run}-${substr(local.build_fingerprint, 0, 24)}" }
  triggers_replace = [local.repository_url, var.delivery_run, local.build_fingerprint, var.runtime_image_build]
  depends_on       = [volcenginecc_cr_repository.s02, data.volcenginecc_cr_repository.s02]
  provisioner "local-exec" {
    command = "python3 \"$S02_IMAGE_SCRIPT\" build"
    environment = {
      S02_IMAGE_SCRIPT  = abspath("${path.module}/image_artifact.py")
      S02_IMAGE_TAG     = self.input.tag, S02_IMAGE_PLATFORM = local.platform
      S02_BUILD_CONTEXT = abspath(local.build_context), S02_BUILD_FINGERPRINT = local.build_fingerprint
      S02_DELIVERY_RUN  = var.delivery_run
      S02_IMAGE_RECEIPT = "${var.image_receipt_directory}/${local.build_fingerprint}.json"
      S02_CLOUD_BUILD = jsonencode({
        tos_bucket      = var.runtime_image_build.tos_bucket
        cp_workspace_id = var.runtime_image_build.cp_workspace_id
        cp_pipeline_id  = var.runtime_image_build.cp_pipeline_id
      })
    }
  }
  lifecycle {
    precondition {
      condition = alltrue([for v in [var.runtime_image_build.tos_bucket,
      var.runtime_image_build.cp_workspace_id, var.runtime_image_build.cp_pipeline_id] : v != null && v != ""])
      error_message = "AgentKit cloud build requires verified TOS and Code Pipeline references."
    }
  }
}
variable "image_receipt_directory" {
  description = "Private image receipt directory outside the repository."
  type        = string
  default     = "/tmp/s02-image-receipts"
}
data "external" "published_image" {
  count   = var.runtime_image_build == null ? 0 : 1
  program = ["python3", "${path.module}/image_artifact.py", "resolve"]
  query = {
    tag         = terraform_data.publish_image[0].output.tag
    receipt     = "${var.image_receipt_directory}/${local.build_fingerprint}.json"
    fingerprint = local.build_fingerprint
  }
}
output "runtime_image_tag" {
  value = local.runtime_artifact_tag
}
output "runtime_image_digest" {
  value = local.runtime_resolved_image
}
