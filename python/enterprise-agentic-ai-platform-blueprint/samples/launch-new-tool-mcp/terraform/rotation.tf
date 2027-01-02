# Resource support is checked against the designated Provider's actual Schema.
variable "enable_rotation_backend" {
  description = "Prepare one parallel S03 backend without changing the live Toolset binding."
  type        = bool
  default     = false
}

variable "enable_rotation_service" {
  description = "Prepare the parallel Service after independently reading the new backend credential."
  type        = bool
  default     = false
}

variable "switch_toolset_to_rotation_service" {
  description = "Switch the existing Toolset to the parallel Service while retaining both backends."
  type        = bool
  default     = false
  validation {
    condition     = !var.switch_toolset_to_rotation_service || (var.enable_mcp && var.enable_rotation_service && var.enable_rotation_backend)
    error_message = "The existing MCP scenario and both parallel resources must be enabled before switching the Toolset."
  }
}

variable "retire_original_chain" {
  description = "Remove only the original Service and Runtime after switching the Toolset."
  type        = bool
  default     = false
  validation {
    condition     = !var.retire_original_chain || (var.enable_backend && var.switch_toolset_to_rotation_service)
    error_message = "Keep the shared image enabled and switch the Toolset to the parallel Service before retiring the original chain."
  }
}

variable "rotation_backend_expected_digest" {
  description = "Independently verified SHA-256 digest of the retained backend tag."
  type        = string
  default     = null
  validation {
    condition     = var.rotation_backend_expected_digest == null ? true : can(regex("^sha256:[a-f0-9]{64}$", var.rotation_backend_expected_digest))
    error_message = "Use a verified sha256 digest for the retained backend tag."
  }
}

variable "rotation_backend_key" {
  description = "New backend Authorization Header value, injected only when preparing the Service."
  type        = string
  sensitive   = true
  ephemeral   = true
  default     = null
  validation {
    condition     = var.rotation_backend_key == null
    error_message = "S03_BACKEND_SECRET_INPUT_UNSUPPORTED"
  }
}

variable "rotation_backend_key_names" {
  description = "Names-only Key set for an already-created rotation Runtime. null retains legacy create configuration; overlap then retain only the new name."
  type        = list(string)
  default     = null
  validation {
    condition     = var.rotation_backend_key_names == null
    error_message = "S03_LEGACY_BACKEND_ROTATION_UNSUPPORTED"
  }
}

variable "rotation_backend_key_version" {
  description = "Increment only when switching the Service's ephemeral outbound credential after verifying both Runtime Keys."
  type        = number
  default     = 1
  validation {
    condition     = var.rotation_backend_key_version == 1
    error_message = "S03_LEGACY_BACKEND_ROTATION_UNSUPPORTED"
  }
}

locals {
  rotation_backend_endpoint_parts = var.enable_rotation_backend ? split("/", trimprefix(trimsuffix(
  volcenginecc_agentkit_runtime.rotation_backend[0].endpoint, "/"), "https://")) : []
  verify_rotation_image = var.prebuilt_image == null ? true : var.prebuilt_image.verify_image_locally
  rotation_backend_resolved_image = (
    !var.enable_rotation_backend ? null :
    local.verify_rotation_image ? one(data.external.rotation_backend_image[*].result.image) :
    var.backend_image_tag != null && var.rotation_backend_expected_digest != null ? "${replace(var.backend_image_tag, "/:[^:/]+$/", "")}@${var.rotation_backend_expected_digest}" :
    null
  )
  rotation_tags = concat(
    local.base_tags,
    [{ Key = "rotation-stage", Value = "parallel" }],
    [for key in local.extra_tag_keys : { Key = key, Value = var.extra_tags[key] } if key != "rotation-stage"],
  )
}

data "external" "rotation_backend_image" {
  count   = var.enable_rotation_backend && local.verify_rotation_image ? 1 : 0
  program = ["python3", "${path.module}/image_artifact.py", "resolve"]
  query   = { tag = coalesce(var.backend_image_tag, local.image_tag) }
}

resource "volcenginecc_agentkit_runtime" "rotation_backend" {
  count               = var.enable_rotation_backend ? 1 : 0
  name                = "${var.run_name}-backend-rotate1"
  artifact_type       = "image"
  artifact_url        = var.backend_image_tag
  role_name           = var.role_name
  gateway_mode        = local.gateway_mode
  gateway_instance_id = local.runtime_gateway_id
  max_concurrency     = 10
  release_enable      = true
  apmplus_enable      = false
  max_instance        = 1
  cpu_milli           = 2000
  memory_mb           = 4096
  envs                = [for item in([{ key = "S03_COMPONENT", value = "backend" }]) : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
  authorizer_configuration = {
    key_auth = { api_key_name = "${var.run_name}-backend-rotate1", api_key_location = "Header" }
  }
  tags = [for tag in local.rotation_tags : { key = tag.Key, value = tag.Value }]

  lifecycle {
    precondition {
      condition     = !var.enable_rotation_backend
      error_message = "S03_LEGACY_BACKEND_ROTATION_UNSUPPORTED"
    }
    precondition {
      condition = var.enable_backend && var.backend_image_tag != null && var.rotation_backend_expected_digest != null && try(
        local.rotation_backend_resolved_image == "${replace(var.backend_image_tag, "/:[^:/]+$/", "")}@${var.rotation_backend_expected_digest}", false
      )
      error_message = "The verified retained backend image and exact remote digest are required for rotation."
    }
  }
}

resource "volcenginecc_agentkit_mcp_service" "rotation" {
  count = var.enable_rotation_service ? 1 : 0
  name  = "${var.run_name}-service-rotate1"
  path = "/${join("/", concat(
    slice(local.rotation_backend_endpoint_parts, 1, length(local.rotation_backend_endpoint_parts)), ["mcp"]
  ))}"
  gateway_mode          = local.gateway_mode
  gateway_instance_id   = local.mcp_gateway_id
  backend_type          = "Domain"
  protocol_type         = "MCP"
  network_configuration = local.public_network
  backend_configuration = {
    custom_configuration = {
      domain = local.rotation_backend_endpoint_parts[0]
      port   = 443, protocol_type = "HTTPS", tls_settings = { tls_mode = "SIMPLE" }
    }
  }
  inbound_authorizer_configuration = local.header_auth
  tags                             = [for tag in local.rotation_tags : { key = tag.Key, value = tag.Value }]

  lifecycle {
    precondition {
      condition     = var.enable_mcp && var.enable_rotation_backend
      error_message = "The existing S03 MCP scenario and the parallel Runtime must both be enabled."
    }
  }
}
