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
  type = string
}
variable "delivery_run" {
  type = string
  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{0,39}$", var.delivery_run))
    error_message = "Use a unique lowercase delivery run of at most 40 characters."
  }
}
variable "tags" {
  type    = map(string)
  default = {}
  validation {
    condition = alltrue([for key, value in var.tags :
      try(length(trimspace(key)) > 0 && key == trimspace(key) && length(trimspace(value)) > 0, false)
      && !contains(["blueprint", "blueprint-version", "delivery-run"], key)
    ])
    error_message = "Non-empty business tags cannot override blueprint attribution."
  }
}
variable "extra_tags" {
  description = "Optional extra tags merged onto tag-capable resources (for example AI SRE project/environment tags). Existing scenario baseline tags take precedence."
  type        = map(string)
  default     = {}
}
variable "model_route" {
  type = object({
    gateway_id   = string
    provider_id  = string
    model_id     = string
    model_name   = string
    api_base_url = string
  })
  validation {
    condition     = alltrue([for v in values(var.model_route) : length(trimspace(v)) > 0]) && can(regex("^https://[^?#[:space:]]+$", var.model_route.api_base_url))
    error_message = "Provide approved model IDs and an HTTPS base URL."
  }
}
variable "model_token_quota" {
  type = object({ time_window = number, value = number })
  validation {
    condition     = var.model_token_quota.time_window == 60 && var.model_token_quota.value > 0 && var.model_token_quota.value == floor(var.model_token_quota.value)
    error_message = "Use a positive per-minute token quota."
  }
}
variable "consumer_reference" {
  type    = object({ consumer_id = string, api_key_id = string, config_id = string })
  default = null
  validation {
    condition = var.consumer_reference == null ? true : (
      can(regex("^gc-[A-Za-z0-9-]+$", var.consumer_reference.consumer_id)) &&
      can(regex("^gck-[A-Za-z0-9-]+$", var.consumer_reference.api_key_id)) &&
      can(regex("^c-[A-Za-z0-9-]+$", var.consumer_reference.config_id))
    )
    error_message = "Consumer, selected key and config require gc-, gck- and c- IDs."
  }
}

locals {
  tags = merge(var.extra_tags, var.tags, {
    blueprint = "launch-existing-basic", blueprint-version = "0.1.0", delivery-run = var.delivery_run
  })
  tags_json     = jsonencode([for key, value in local.tags : { Key = key, Value = value }])
  tags_native   = [for key, value in local.tags : { key = key, value = value }]
  consumer_name = "s02-${substr(var.delivery_run, 0, 19)}-${substr(sha256(var.delivery_run), 0, 8)}"
}

resource "volcenginecc_agentkit_gateway_consumer" "s02" {
  count         = var.consumer_reference == null ? 1 : 0
  consumer_name = local.consumer_name
  enable        = true
  tags          = [for item in local.tags_native : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
}
resource "volcenginecc_agentkit_gateway_consumer_api_key" "s02" {
  count                 = var.consumer_reference == null ? 1 : 0
  consumer_id           = volcenginecc_agentkit_gateway_consumer.s02[0].id
  consumer_api_key_name = "s02-${var.delivery_run}"
}
resource "volcenginecc_agentkit_model_gateway_consumer_config" "s02" {
  count            = var.consumer_reference == null ? 1 : 0
  model_gateway_id = var.model_route.gateway_id
  consumer_source = {
    type = "GatewayConsumer", resource_id = volcenginecc_agentkit_gateway_consumer.s02[0].id
  }
  authz_config = {
    allow_all_providers = false, allow_all_model_gateway_models = false
    provider_authz_configs = [{
      provider_id             = var.model_route.provider_id, allow_all_provider_models = false
      allowed_provider_models = [{ provider_model_name = var.model_route.model_name }]
    }]
  }
  rate_limit_config = {
    enable = true, rules = [{
      type = "Token", period = { period_type = "Minute" }, value = var.model_token_quota.value
    }]
  }
  tags       = local.tags_native
  depends_on = [volcenginecc_agentkit_gateway_consumer_api_key.s02]
}
output "consumer_reference" {
  value = var.consumer_reference != null ? var.consumer_reference : {
    consumer_id = one(volcenginecc_agentkit_gateway_consumer.s02[*].id)
    api_key_id  = one(volcenginecc_agentkit_gateway_consumer_api_key.s02[*].id)
    config_id   = one(volcenginecc_agentkit_model_gateway_consumer_config.s02[*].id)
  }
}
