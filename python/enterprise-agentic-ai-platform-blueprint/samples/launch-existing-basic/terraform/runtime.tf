variable "runtime_gateway_id" {
  description = "Existing exclusive Runtime Gateway with TLS enabled for E08; null keeps Shared."
  type        = string
  default     = null
  validation {
    condition     = var.runtime_gateway_id == null || can(regex("^g-[A-Za-z0-9]+$", var.runtime_gateway_id))
    error_message = "Use an existing g- Runtime Gateway ID."
  }
}

variable "runtime_model_key_version" {
  description = "Deprecated non-secret profile input. This value does not rotate the IAM-referenced Key."
  type        = number
  default     = 1
  validation {
    condition     = var.runtime_model_key_version >= 1 && floor(var.runtime_model_key_version) == var.runtime_model_key_version
    error_message = "The model key version must be a positive integer."
  }
}
variable "runtime_deployment" {
  description = "S02 Runtime deployment. AgentKit requires a tagged image. Verify its OCI digest before release."
  type = object({
    image                 = optional(string)
    expected_image_digest = optional(string)
    verify_image_locally  = optional(bool, true)
    role_name             = string
    inbound_key_name      = string
  })
  nullable = false
  validation {
    condition = try(
      (var.runtime_deployment.image == null || can(regex("^[A-Za-z0-9.-]+(:[0-9]+)?/[A-Za-z0-9._/-]+:[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$", var.runtime_deployment.image))) &&
      ((var.runtime_deployment.expected_image_digest == null) == (var.runtime_deployment.image == null)) &&
      (var.runtime_deployment.expected_image_digest == null || can(regex("^sha256:[a-f0-9]{64}$", var.runtime_deployment.expected_image_digest))) &&
      length(trimspace(var.runtime_deployment.role_name)) > 0 &&
      length(trimspace(var.runtime_deployment.inbound_key_name)) > 0, false
    )
    error_message = "Provide an execution role, inbound key name, and a tag plus expected OCI digest if supplying an existing image."
  }
}
locals {
  runtime_artifact_tag = var.runtime_image_build == null ? var.runtime_deployment.image : one(data.external.published_image[*].result.tag)
  runtime_resolved_image = (
    var.runtime_image_build != null ? one(data.external.published_image[*].result.image) :
    var.runtime_deployment.image == null ? null :
    var.runtime_deployment.verify_image_locally ? one(data.external.existing_image[*].result.image) : "${replace(var.runtime_deployment.image, "/:[^:/]+$/", "")}@${var.runtime_deployment.expected_image_digest}"
  )
  runtime_model_envs = [
    { Key = "MODEL_AGENT_PROVIDER", Value = "openai" },
    { Key = "MODEL_AGENT_API_BASE", Value = var.model_route.api_base_url },
    { Key = "MODEL_AGENT_NAME", Value = var.model_route.model_name },
  ]
}
output "runtime_model_envs" {
  value = local.runtime_model_envs
}
data "external" "existing_image" {
  count   = var.runtime_image_build != null ? 0 : (var.runtime_deployment.image != null && var.runtime_deployment.verify_image_locally ? 1 : 0)
  program = ["python3", "${path.module}/image_artifact.py", "resolve"]
  query   = { tag = var.runtime_deployment.image }
}

resource "volcenginecc_agentkit_runtime" "s02" {
  name                = "s02-${var.delivery_run}"
  artifact_type       = "image"
  artifact_url        = local.runtime_artifact_tag
  role_name           = var.runtime_deployment.role_name
  gateway_mode        = var.runtime_gateway_id == null ? "Shared" : "Exclusive"
  gateway_instance_id = var.runtime_gateway_id
  max_concurrency     = 10
  # CreateRuntime publishes the initial formal version itself. ReleaseEnable is an UpdateRuntime option.
  envs = concat([for env in local.runtime_model_envs : { key = env.Key, value = env.Value }], [
    { key = "MODEL_AGENT_REGION", value = var.region },
    { key = "MODEL_AGENT_CONSUMER_ID", value = var.consumer_reference == null ? one(volcenginecc_agentkit_gateway_consumer.s02[*].id) : var.consumer_reference.consumer_id },
    { key = "MODEL_AGENT_CONSUMER_API_KEY_ID", value = var.consumer_reference == null ? one(volcenginecc_agentkit_gateway_consumer_api_key.s02[*].id) : var.consumer_reference.api_key_id },
  ])
  apmplus_enable = true
  tags           = [for item in local.tags_native : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
  authorizer_configuration = {
    # Keep KeyAuth; let the platform supply the optional header location and casing.
    key_auth = { api_key_name = var.runtime_deployment.inbound_key_name }
  }
  depends_on = [volcenginecc_iam_role.s02, volcenginecc_iam_policy.runtime_supplement, volcenginecc_agentkit_model_gateway_consumer_config.s02, data.external.published_image]
  lifecycle {
    # Platform-injected env rows are read back as drift; keep the declared configuration.
    ignore_changes = [envs]
    precondition {
      condition     = (var.runtime_image_build == null) != (var.runtime_deployment.image == null)
      error_message = "Choose exactly one source: runtime_deployment.image or runtime_image_build."
    }
    precondition {
      condition     = var.runtime_deployment.expected_image_digest == null ? local.runtime_resolved_image != null : try(endswith(local.runtime_resolved_image, "@${var.runtime_deployment.expected_image_digest}"), false)
      error_message = "The Runtime image tag does not resolve to the expected OCI digest."
    }
  }
}
output "runtime_id" {
  value = volcenginecc_agentkit_runtime.s02.runtime_id
}
output "runtime_endpoint" {
  value = volcenginecc_agentkit_runtime.s02.endpoint
}
