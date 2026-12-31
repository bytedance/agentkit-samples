variable "runtime_model_key" {
  description = "Deprecated compatibility input; Runtime reads the selected Consumer Key through its IAM role."
  type        = string
  ephemeral   = true
  sensitive   = true
  default     = null
}

variable "runtime_model_key_version" {
  description = "Non-secret rotation marker. Changing it may replace the Runtime; review the plan."
  type        = number
  default     = 1
  validation {
    condition     = var.runtime_model_key_version >= 1 && floor(var.runtime_model_key_version) == var.runtime_model_key_version
    error_message = "The model key version must be a positive integer."
  }
}

variable "runtime_gateway_id" {
  description = "Existing exclusive Runtime Gateway with TLS access logs enabled; required for E08 denial audit. null keeps the shared gateway unless runtime_gateway_create is set."
  type        = string
  default     = null
  validation {
    condition     = var.runtime_gateway_id == null || can(regex("^g-[A-Za-z0-9]+$", var.runtime_gateway_id))
    error_message = "runtime_gateway_id must be an existing g- Runtime Gateway ID, or null for the shared gateway."
  }
}

variable "runtime_gateway_create" {
  description = "Create a dedicated Runtime Gateway with TLS access logs (log_spec) enabled for E08 denial audit. Mutually exclusive with runtime_gateway_id; both null keeps the shared gateway."
  type = object({
    spec_code = string
    zone_ids  = list(string)
  })
  default = null
  validation {
    condition = var.runtime_gateway_create == null ? true : (
      var.runtime_gateway_id == null &&
      can(regex("^gateway_[a-z0-9_]+$", var.runtime_gateway_create.spec_code)) &&
      length(distinct(var.runtime_gateway_create.zone_ids)) >= 2 &&
      length(distinct(var.runtime_gateway_create.zone_ids)) == length(var.runtime_gateway_create.zone_ids) &&
      alltrue([for zone in var.runtime_gateway_create.zone_ids : can(regex("^${var.region}-[a-z0-9]+$", zone))])
    )
    error_message = "runtime_gateway_create needs a gateway_ spec and at least two distinct AZs in the selected region; it cannot be combined with runtime_gateway_id."
  }
}

variable "gateway_tls_project_id" {
  description = "Existing TLS (log service) project ID for dedicated gateway access-log delivery. null creates a dedicated project tagged to this run; the platform requires a valid project_id whenever log_spec.enable is true."
  type        = string
  default     = null
  validation {
    condition     = var.gateway_tls_project_id == null || can(regex("^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", var.gateway_tls_project_id))
    error_message = "gateway_tls_project_id must be a TLS project ID (UUID) or null to create one."
  }
}

variable "runtime_deployment" {
  description = "Optional S01 Runtime deployment. AgentKit requires a tagged image. Verify its OCI digest before release."
  type = object({
    image                 = optional(string)
    expected_image_digest = optional(string)
    verify_image_locally  = optional(bool, true)
    role_name             = string
    inbound_key_name      = string
  })
  default = null
  validation {
    condition = var.runtime_deployment == null ? true : try(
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
  runtime_artifact_tag = local.image_build == null ? try(var.runtime_deployment.image, null) : one(data.external.published_image[*].result.tag)
  runtime_resolved_image = (
    local.image_build != null ? one(data.external.published_image[*].result.image) :
    try(var.runtime_deployment.image, null) == null ? null :
    var.runtime_deployment.verify_image_locally ? one(data.external.existing_image[*].result.image) : "${replace(var.runtime_deployment.image, "/:[^:/]+$/", "")}@${var.runtime_deployment.expected_image_digest}"
  )
  # Derive the binding mode from inputs (known at plan) instead of the computed
  # gateway id, so plan deterministically reports Exclusive vs Shared.
  runtime_gateway_create_enabled = var.runtime_gateway_create != null
  # Prefer a created dedicated gateway, then a referenced one; null keeps the shared entry.
  runtime_gateway_resolved_id   = local.runtime_gateway_create_enabled ? one(volcenginecc_agentkit_gateway.s01[*].gateway_id) : var.runtime_gateway_id
  gateway_log_project_create    = local.runtime_gateway_create_enabled && var.gateway_tls_project_id == null
  gateway_log_project_reference = local.runtime_gateway_create_enabled && var.gateway_tls_project_id != null
  gateway_log_project_id        = local.gateway_log_project_create ? one(volcenginecc_tls_project.gateway_log[*].project_id) : one(data.volcenginecc_tls_project.gateway_log[*].project_id)
}

data "external" "existing_image" {
  count   = try(var.runtime_deployment.image != null && var.runtime_deployment.verify_image_locally && local.image_build == null, false) ? 1 : 0
  program = ["python3", "${path.module}/image_artifact.py", "resolve"]
  query   = { tag = var.runtime_deployment.image }
}

# Dedicated TLS log project for gateway access-log delivery (E08 denial audit).
# Created only when a dedicated gateway is provisioned and no existing project is
# referenced; the topic_id is backfilled by the platform after the gateway binds.
resource "volcenginecc_tls_project" "gateway_log" {
  count        = local.gateway_log_project_create ? 1 : 0
  project_name = "s01-${var.delivery_run}-tls"
  # TLS Project Description: length 0-64 chars; must not contain < > ' \ or emoji (CreateProject).
  description = "S01 dedicated gateway TLS access log for E08 denial audit"
  tags        = local.resource_tags_native
}

data "volcenginecc_tls_project" "gateway_log" {
  count = local.gateway_log_project_reference ? 1 : 0
  id    = var.gateway_tls_project_id
  lifecycle {
    postcondition {
      condition     = self.project_id != ""
      error_message = "S01_GATEWAY_TLS_PROJECT_NOT_FOUND"
    }
  }
}

# Dedicated Runtime Gateway with TLS access-log delivery enabled (E08 denial audit).
# Created only when runtime_gateway_create is supplied; otherwise the Runtime falls back
# to a referenced exclusive gateway or the shared entry.
resource "volcenginecc_agentkit_gateway" "s01" {
  count                  = var.runtime_gateway_create == null ? 0 : 1
  name                   = "s01-${var.delivery_run}"
  spec_code              = var.runtime_gateway_create.spec_code
  zone_ids               = var.runtime_gateway_create.zone_ids
  gateway_types          = ["RuntimeGateway"]
  enable_public_network  = true
  enable_private_network = false
  log_spec               = { enable = true, project_id = local.gateway_log_project_id }
  tags                   = [for item in local.resource_tags_native : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
}

resource "volcenginecc_agentkit_runtime" "s01" {
  count               = var.runtime_deployment == null ? 0 : 1
  name                = "s01-${var.delivery_run}"
  artifact_type       = "image"
  artifact_url        = local.runtime_artifact_tag
  role_name           = var.runtime_deployment.role_name
  gateway_mode        = local.runtime_gateway_create_enabled || var.runtime_gateway_id != null ? "Exclusive" : "Shared"
  gateway_instance_id = local.runtime_gateway_resolved_id
  max_concurrency     = 10
  # CreateRuntime publishes the initial version without ReleaseEnable, an update-only option.
  envs = concat([for env in local.runtime_model_envs : { key = env.Key, value = env.Value }], [
    { key = "MODEL_AGENT_REGION", value = var.region },
    { key = "MODEL_AGENT_CONSUMER_ID", value = var.consumer_reference == null ? one(volcenginecc_agentkit_gateway_consumer.s01[*].id) : var.consumer_reference.consumer_id },
    { key = "MODEL_AGENT_CONSUMER_API_KEY_ID", value = var.consumer_reference == null ? one(volcenginecc_agentkit_gateway_consumer_api_key.s01[*].id) : var.consumer_reference.api_key_id },
  ])
  apmplus_enable = true
  authorizer_configuration = {
    key_auth = {
      api_key_name = var.runtime_deployment.inbound_key_name
    }
  }
  tags       = [for item in local.resource_tags_native : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
  depends_on = [volcenginecc_agentkit_model_gateway_consumer_config.s01, volcenginecc_iam_role.s01, volcenginecc_iam_policy.runtime_supplement]

  lifecycle {
    # Platform-injected env rows are read back as drift; keep the declared configuration.
    ignore_changes = [envs]
    precondition {
      condition     = (local.image_build == null) != (var.runtime_deployment.image == null)
      error_message = "Choose exactly one source: runtime_deployment.image or runtime_image_build."
    }
    precondition {
      condition     = var.runtime_deployment.expected_image_digest == null ? local.runtime_resolved_image != null : try(split("@", local.runtime_resolved_image)[1] == var.runtime_deployment.expected_image_digest, false)
      error_message = "The Runtime image tag does not resolve to the expected OCI digest."
    }
  }
}

output "runtime_id" {
  value = one(volcenginecc_agentkit_runtime.s01[*].runtime_id)
}

output "runtime_endpoint" {
  value = one(volcenginecc_agentkit_runtime.s01[*].endpoint)
}

output "runtime_gateway_id" {
  value = local.runtime_gateway_resolved_id
}
