terraform {
  required_version = ">= 1.11.0, < 2.0.0"
  required_providers {
    external = {
      source  = "hashicorp/external"
      version = "= 2.3.5"
    }
    volcenginecc = {
      source  = "volcengine/volcenginecc"
      version = "= 0.0.84"
    }
  }
}

provider "volcenginecc" {
  region = var.region
  endpoints = {
    cloudcontrolapi = "open.volcengineapi.com"
  }
}

variable "region" {
  description = "Volcengine region for this S01 environment."
  type        = string
  default     = "cn-beijing"
  validation {
    condition     = can(regex("^[a-z]{2}-[a-z0-9]+(-[a-z0-9]+)*$", var.region))
    error_message = "Supply a Volcengine region identifier."
  }
}

variable "consumer_reference" {
  description = "Optional read-only reference to an existing identity (gc-), selected API key (gck-) and model gateway config (c-). Omit to create all three."
  type = object({
    consumer_id = string
    api_key_id  = string
    config_id   = string
  })
  default = null
  validation {
    condition = var.consumer_reference == null ? true : (
      can(regex("^gc-[a-zA-Z0-9-]+$", var.consumer_reference.consumer_id)) &&
      can(regex("^gck-[a-zA-Z0-9-]+$", var.consumer_reference.api_key_id)) &&
      can(regex("^c-[a-zA-Z0-9-]+$", var.consumer_reference.config_id))
    )
    error_message = "Supply the identity, selected key and gateway config with gc-, gck- and c- IDs respectively."
  }
}

variable "delivery_run" {
  type     = string
  nullable = false
  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{0,39}$", var.delivery_run))
    error_message = "Use a unique delivery run identifier of up to 40 lowercase letters, digits and hyphens."
  }
}

variable "tags" {
  description = "Additional non-secret business tags for created, tag-capable resources. Blueprint attribution keys are reserved."
  type        = map(string)
  default     = {}
  nullable    = false
  validation {
    condition = alltrue([
      for key, value in var.tags :
      try(length(trimspace(key)) > 0 && key == trimspace(key) && length(trimspace(value)) > 0, false) &&
      !contains(["blueprint", "blueprint-version", "delivery-run"], key)
    ])
    error_message = "Use non-empty tag keys and values. Keys must have no surrounding whitespace and cannot override blueprint, blueprint-version or delivery-run."
  }
}

variable "extra_tags" {
  description = "Optional extra tags merged onto tag-capable resources (for example AI SRE project/environment tags). Existing scenario baseline tags take precedence."
  type        = map(string)
  default     = {}
}

variable "model_route" {
  description = "Gateway, provider and its single allowed model, verified together via GetModelGatewayProvider. Verify OpenAI compatibility separately before wiring Runtime."
  type = object({
    gateway_id   = string
    provider_id  = string
    model_id     = string
    model_name   = string
    api_base_url = string
  })
  nullable = false
  validation {
    condition = try(
      alltrue([for v in [var.model_route.gateway_id, var.model_route.provider_id, var.model_route.model_id, var.model_route.model_name] : length(trimspace(v)) > 0 && v == trimspace(v)]) &&
      can(regex("^https://[A-Za-z0-9.-]+(:[0-9]+)?(/[^?#[:space:]]*)?$", var.model_route.api_base_url)) &&
      !endswith(trimsuffix(var.model_route.api_base_url, "/"), "/chat/completions"),
      false
    )
    error_message = "Specify the approved IDs and model name, and a clean HTTPS API base URL without /chat/completions."
  }
}

variable "model_token_quota" {
  description = "Approved per-minute token limit; time_window must be 60 seconds."
  type        = object({ time_window = number, value = number })
  nullable    = false
  validation {
    condition     = try(var.model_token_quota.time_window == 60 && var.model_token_quota.value > 0 && var.model_token_quota.value == floor(var.model_token_quota.value), false)
    error_message = "Use a 60-second window and a positive integer token limit."
  }
}

locals {
  resource_tags = merge(var.extra_tags, var.tags, {
    blueprint         = "launch-new-basic"
    blueprint-version = "0.1.0"
    delivery-run      = var.delivery_run
  })
  resource_tags_json   = jsonencode([for key, value in local.resource_tags : { Key = key, Value = value }])
  resource_tags_native = [for key, value in local.resource_tags : { key = key, value = value }]
  # The API caps identity names at 32 characters; retain a hash of the full run.
  consumer_name = "s01-${substr(var.delivery_run, 0, 19)}-${substr(sha256(var.delivery_run), 0, 8)}"
}

resource "volcenginecc_agentkit_gateway_consumer" "s01" {
  count         = var.consumer_reference == null ? 1 : 0
  consumer_name = local.consumer_name
  enable        = true
  tags          = [for item in local.resource_tags_native : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
}

resource "volcenginecc_agentkit_gateway_consumer_api_key" "s01" {
  count                 = var.consumer_reference == null ? 1 : 0
  consumer_id           = volcenginecc_agentkit_gateway_consumer.s01[0].id
  consumer_api_key_name = "s01-${var.delivery_run}"
}

resource "volcenginecc_agentkit_model_gateway_consumer_config" "s01" {
  count            = var.consumer_reference == null ? 1 : 0
  model_gateway_id = var.model_route.gateway_id
  consumer_source = {
    type        = "GatewayConsumer"
    resource_id = volcenginecc_agentkit_gateway_consumer.s01[0].id
  }
  authz_config = {
    allow_all_providers            = false
    allow_all_model_gateway_models = false
    # An empty gateway-model list is returned as absent. The explicit deny-by-default
    # flags and the single provider-model grant define the authorized scope.
    provider_authz_configs = [{
      provider_id               = var.model_route.provider_id
      allow_all_provider_models = false
      allowed_provider_models   = [{ provider_model_name = var.model_route.model_name }]
    }]
  }
  rate_limit_config = {
    enable = true
    rules = [{
      type   = "Token"
      period = { period_type = "Minute" }
      value  = var.model_token_quota.value
    }]
  }
  tags       = [for item in local.resource_tags_native : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
  depends_on = [volcenginecc_agentkit_gateway_consumer_api_key.s01]
}

output "consumer_reference" {
  description = "Non-secret references. The runner verifies ownership and reads only the selected key into memory."
  value = var.consumer_reference != null ? var.consumer_reference : {
    consumer_id = one(volcenginecc_agentkit_gateway_consumer.s01[*].id)
    api_key_id  = one(volcenginecc_agentkit_gateway_consumer_api_key.s01[*].id)
    config_id   = one(volcenginecc_agentkit_model_gateway_consumer_config.s01[*].id)
  }
}

locals {
  runtime_model_envs = [
    { Key = "MODEL_AGENT_PROVIDER", Value = "openai" },
    { Key = "MODEL_AGENT_API_BASE", Value = var.model_route.api_base_url },
    { Key = "MODEL_AGENT_NAME", Value = var.model_route.model_name },
  ]
}

output "runtime_model_envs" {
  description = "Non-secret model routing envs. The Runtime environment must separately provide MODEL_AGENT_API_KEY."
  value       = local.runtime_model_envs
}
