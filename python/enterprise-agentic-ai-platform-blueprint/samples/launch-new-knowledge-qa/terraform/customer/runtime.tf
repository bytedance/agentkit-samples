variable "prebuilt_image" {
  description = "Builder-published tag and expected OCI digest."
  type = object({
    image                 = string
    expected_image_digest = string
    verify_image_locally  = optional(bool, true)
  })
  default = null
  validation {
    condition = var.prebuilt_image == null ? true : (
      can(regex("^[A-Za-z0-9.-]+(:[0-9]+)?/[A-Za-z0-9._/-]+:[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$", var.prebuilt_image.image)) &&
      can(regex("^sha256:[a-f0-9]{64}$", var.prebuilt_image.expected_image_digest))
    )
    error_message = "Supply a tagged image and sha256 expected_image_digest when prebuilt_image is set."
  }
}

locals {
  context = abspath("${path.module}/../../runtime")
  files = ["Dockerfile", ".dockerignore", "requirements-hosted.txt", "hosted_app.py", "hosted_logic.py",
  "openviking_client.py", "oidc_app.py", "agent.py", "fixtures/faq.json", "runtime-wheels.json"]
  fingerprint = var.prebuilt_image != null ? null : sha256(join(":", concat(
    [for name in local.files : filesha256("${local.context}/${name}")],
    [filesha256("${path.module}/../../../../engine/verify/oidc.py"),
    filesha256("${path.module}/../../../../engine/build/runtime_wheels.py")],
    [for wheel in jsondecode(file("${local.context}/runtime-wheels.json")).wheels :
    wheel.sha256 if startswith(wheel.url, "https://files.pythonhosted.org/packages/")],
  ["linux/amd64", "0.57.4", filesha256("${path.module}/../../../../modules/cloud-pipeline.yaml")])))
  image_tag            = var.prebuilt_image != null ? var.prebuilt_image.image : "${local.registry}-cn-beijing.cr.volces.com/${local.namespace}/${var.name}:s04-${substr(local.fingerprint, 0, 24)}"
  runtime_artifact_tag = var.prebuilt_image != null ? var.prebuilt_image.image : one(data.external.published_image[*].result.tag)
  runtime_resolved_image = var.prebuilt_image == null ? one(data.external.published_image[*].result.image) : (
    var.prebuilt_image.verify_image_locally ? one(data.external.existing_image[*].result.image) : "${replace(var.prebuilt_image.image, "/:[^:/]+$/", "")}@${var.prebuilt_image.expected_image_digest}"
  )
}

moved {
  from = volcenginecc_cr_repository.image
  to   = volcenginecc_cr_repository.image[0]
}

resource "volcenginecc_cr_repository" "image" {
  count        = var.prebuilt_image == null ? 1 : 0
  registry     = local.registry
  namespace    = local.namespace
  name         = var.name
  access_level = "Private"
  description  = "Dedicated S04 customer delivery Runtime image"
  depends_on   = [volcenginecc_cr_registry.image, volcenginecc_cr_name_space.image]
}

moved {
  from = terraform_data.publish_image
  to   = terraform_data.publish_image[0]
}

resource "terraform_data" "publish_image" {
  count      = var.prebuilt_image == null ? 1 : 0
  depends_on = [volcenginecc_cr_repository.image, volcenginecc_tos_bucket.build]
  input = {
    tag       = local.image_tag
    publisher = filesha256("${path.module}/publish_image.py")
  }
  triggers_replace = [local.image_tag, local.fingerprint, filesha256("${path.module}/publish_image.py"),
    filesha256("${path.module}/../hosted-runtime/publish_image.py"),
    filesha256("${path.module}/../../../../engine/build/cloud_image.py"),
  filesha256("${path.module}/../../../../engine/build/cloud_build.py"), var.cloud_image]
  provisioner "local-exec" {
    command = "python3 \"$S04_PUBLISHER\""
    environment = {
      S04_PUBLISHER           = abspath("${path.module}/publish_image.py")
      S04_BUILD_CONTEXT       = local.context
      S04_IMAGE_TAG           = self.input.tag
      S04_BUILD_FINGERPRINT   = local.fingerprint
      S04_PUBLISHER_SHA256    = self.input.publisher
      S04_IMAGE_PLATFORM      = "linux/amd64"
      S04_CLOUD_BUILD         = jsonencode(local.resolved_cloud_image)
      S04_AGENTKIT_TOOLS      = var.cloud_image.tools
      S04_IMAGE_RECEIPT       = var.cloud_image.receipt
      S04_EXPECTED_ACCOUNT_ID = var.cloud_image.account_id
      S04_DELIVERY_RUN        = var.cloud_image.delivery_run
    }
  }
}

data "external" "existing_image" {
  count   = var.prebuilt_image == null ? 0 : (var.prebuilt_image.verify_image_locally ? 1 : 0)
  program = ["python3", "${path.module}/../../../../engine/build/read_cr_image.py"]
  query   = { tag = var.prebuilt_image.image }
}

resource "volcenginecc_agentkit_runtime" "node" {
  depends_on    = [volcenginecc_iam_policy.runtime_supplement, volcenginecc_iam_policy.openviking]
  for_each      = toset(["writer", "reader"])
  name          = "${var.name}-${each.key}"
  artifact_type = "image"
  artifact_url  = local.runtime_artifact_tag
  role_name     = local.foundation.runtime_role
  gateway_mode  = "Shared"
  # ReleaseEnable is accepted by UpdateRuntime only.
  apmplus_enable   = true
  min_instance     = 0
  max_instance     = 1
  cpu_milli        = 2000
  memory_mb        = 4096
  max_concurrency  = 10
  session_store_id = local.foundation.session_store_id
  authorizer_configuration = {
    custom_jwt_authorizer = {
      discovery_url   = local.identity.discovery
      allowed_clients = [local.identity.client_id]
    }
  }
  network_configuration = {
    enable_private_network = true
    enable_public_network  = true
    vpc_configuration = {
      vpc_id                        = local.network.vpc_id
      subnet_ids                    = [local.network.subnet_id]
      enable_shared_internet_access = true
    }
  }
  envs = concat([
    { key = "S04_OIDC_ISSUER", value = local.identity.issuer },
    { key = "S04_OIDC_DISCOVERY", value = local.identity.discovery },
    { key = "S04_OIDC_CLIENT", value = local.identity.client_id },
    { key = "S04_ALLOWED_SUBJECT", value = local.identity.allowed_subject },
    { key = "S04_EXPECT_PLATFORM_TRACE", value = "true" },
  ], local.openviking_env)
  tags = [for tag in local.runtime_tags : { key = tag.Key, value = tag.Value }]
  lifecycle {
    precondition {
      condition     = var.prebuilt_image == null ? true : local.runtime_resolved_image == "${replace(var.prebuilt_image.image, "/:[^:/]+$/", "")}@${var.prebuilt_image.expected_image_digest}"
      error_message = "The Runtime image tag does not resolve to the expected OCI digest."
    }
  }
}

# Use the reader as the primary endpoint. The writer and reader remain in runtimes.
output "runtime_id" { value = volcenginecc_agentkit_runtime.node["reader"].runtime_id }
output "runtime_endpoint" { value = volcenginecc_agentkit_runtime.node["reader"].endpoint }
output "runtime_image_tag" { value = local.runtime_artifact_tag }
output "runtime_image_digest" { value = local.runtime_resolved_image }
