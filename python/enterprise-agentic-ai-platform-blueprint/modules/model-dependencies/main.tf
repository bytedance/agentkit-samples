# Resource support is checked against the designated Provider's actual Schema.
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

variable "region" {
  type = string
}
variable "delivery_run" {
  type = string
  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{3,39}$", var.delivery_run))
    error_message = "Use a delivery identifier with 4–40 lowercase letters, digits or hyphens."
  }
}
variable "scenario" {
  type = string
  validation {
    condition     = contains(["s01", "s02", "s03", "s05"], var.scenario)
    error_message = "Model dependencies apply to S01, S02, S03 and S05."
  }
}
variable "model_name" {
  type = string
}
variable "model_gateway_id" {
  type    = string
  default = null
}
variable "gateway_egress_id" {
  type    = string
  default = null
  validation {
    condition     = var.gateway_egress_id == null || can(regex("^eg-[A-Za-z0-9-]{1,128}$", var.gateway_egress_id))
    error_message = "Use an independently verified bound public EgressId."
  }
}
variable "gateway_instance_id" {
  type    = string
  default = null
}
variable "instance_spec_code" {
  type    = string
  default = null
}
variable "zone" {
  type    = string
  default = null
  # Deprecated: accept legacy varfiles, but never use a single zone for creation.
}
variable "zone_ids" {
  type     = list(string)
  default  = []
  nullable = false
}
variable "upstream_base_url" {
  type = string
  validation {
    condition     = can(regex("^https://[^/@?#\\r\\n]+(/[^?#\\r\\n]*)?$", var.upstream_base_url))
    error_message = "Use a credential-free HTTPS model endpoint."
  }
}
variable "upstream_api_key" {
  type      = string
  sensitive = true
  default   = ""
  # The ordinary Registry field can retain the temporary Key in private
  # plans and State. Do not put it in configuration files or outputs.
}
variable "upstream_api_key_version" {
  type    = number
  default = 1
  # 0.0.83 已移除上游 Key 版本字段，保留声明仅为与 engine tfvars 入参兼容，资源块不再引用。
}

locals {
  tags = [
    { Key = "scenario", Value = var.scenario },
    { Key = "delivery-run", Value = var.delivery_run },
    { Key = "ownership", Value = "created" },
  ]
  instance = var.gateway_instance_id != null ? var.gateway_instance_id : (
  var.model_gateway_id != null ? null : volcenginecc_agentkit_gateway.model[0].id)
  gateway         = var.model_gateway_id != null ? var.model_gateway_id : volcenginecc_agentkit_model_gateway.model[0].id
  models          = volcenginecc_agentkit_model_gateway_provider.model.provider_models
  urls            = volcenginecc_agentkit_model_gateway_provider.model.base_urls
  created_gateway = one(volcenginecc_agentkit_gateway.model)
  egress_enabled  = try(local.created_gateway.egress_service_enabled == true, false)
  egress_bindings = try(local.created_gateway.network_egress_bindings, null)
  public_egress_ids = [
    for binding in(local.egress_bindings == null ? [] : local.egress_bindings) : binding.egress_id
    if try(contains(["Public", "Public_Standard"], binding.egress_type), false)
  ]
  verified_public_egress_id = length(local.public_egress_ids) == 1 ? (
    can(regex("^eg-[A-Za-z0-9-]{1,128}$", local.public_egress_ids[0])) ? local.public_egress_ids[0] : null
  ) : null
  egress_id = var.gateway_egress_id != null ? var.gateway_egress_id : (
    local.verified_public_egress_id
  )
}

resource "volcenginecc_agentkit_gateway" "model" {
  count                  = var.model_gateway_id == null && var.gateway_instance_id == null ? 1 : 0
  name                   = "model-${var.delivery_run}"
  spec_code              = var.instance_spec_code
  zone_ids               = var.zone_ids
  enable_public_network  = true
  enable_private_network = false
  tags                   = [for item in(local.tags) : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
  lifecycle {
    precondition {
      condition     = var.instance_spec_code != null
      error_message = "Creation requires an independently discovered specification."
    }
    precondition {
      condition = length(var.zone_ids) == 2 && length(distinct(var.zone_ids)) == 2 && alltrue([
        for zone in var.zone_ids : try(
          startswith(zone, "${var.region}-") && can(regex("^[a-z0-9]+$", trimprefix(zone, "${var.region}-"))), false
        )
      ])
      error_message = "Creation requires two distinct zone_ids in the target region."
    }
  }
}

resource "volcenginecc_agentkit_model_gateway" "model" {
  count               = var.model_gateway_id == null ? 1 : 0
  type                = "Standard"
  gateway_instance_id = local.instance
  model_gateway_name  = "model-${var.delivery_run}"
}

resource "volcenginecc_agentkit_model_gateway_provider" "model" {
  model_gateway_id = local.gateway
  provider_name    = "ark-${var.delivery_run}"
  provider_type    = "Custom"
  protocols        = ["OpenAICompatible"]
  provider_source  = "Domain"
  credentials      = { type = "APIKey", api_keys = [{ name = "upstream-${var.delivery_run}", value = var.upstream_api_key }] }
  provider_spec = { base_url = var.upstream_base_url, network_spec = local.egress_id == null ? null : {
    type = "Public", egress_config = { egress_id = local.egress_id }
  } }
  provider_models = [{ provider_model_name = var.model_name }]
  # 0.0.83 无 upstream_api_key_wo / upstream_api_key_version 字段：Key 经 credentials.api_keys[].value 传入（见上）。
  lifecycle {
    precondition {
      condition     = !local.egress_enabled || local.verified_public_egress_id != null
      error_message = "An egress-enabled gateway must have one verified public EgressId."
    }
    precondition {
      condition     = !local.egress_enabled || var.gateway_egress_id == null || var.gateway_egress_id == local.verified_public_egress_id
      error_message = "The declared EgressId must match the unique public binding of the gateway."
    }
  }
}

output "model_route" {
  value = {
    gateway_id  = local.gateway
    provider_id = volcenginecc_agentkit_model_gateway_provider.model.id
    model_name  = var.model_name
    # 0.0.83 agentkit_model_gateway_provider.provider_models[] 不回读 provider_model_id，
    # try 兜底为 null；真实 model_id 需上游补齐该属性后在目标环境验证。
    model_id = one([
      for model in local.models : try(model.provider_model_id, null) if model.provider_model_name == var.model_name
    ])
    api_base_url = one([
      for url in local.urls : url.base_url if url.type == "Public"
    ])
  }
  precondition {
    condition = length([for model in local.models : model if model.provider_model_name == var.model_name]) == 1 && (
    length([for url in local.urls : url if url.type == "Public"]) == 1)
    error_message = "Readback must contain exactly the requested model and one public route."
  }
}

output "created" {
  value = {
    gateway_instance = var.model_gateway_id == null && var.gateway_instance_id == null
    model_gateway    = var.model_gateway_id == null
    model_provider   = true
  }
}
