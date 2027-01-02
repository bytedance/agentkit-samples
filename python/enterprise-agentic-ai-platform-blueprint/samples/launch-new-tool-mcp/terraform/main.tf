# Resource support is checked against the designated Provider's actual Schema.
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

# Keep the designated Registry release; no Provider extensions.
provider "volcenginecc" {
  region    = var.region
  endpoints = { cloudcontrolapi = "open.volcengineapi.com" }
}
variable "region" { type = string }
variable "role_name" { type = string }
variable "registry" {
  type    = string
  default = null
  validation {
    condition     = var.prebuilt_image != null || var.registry != null
    error_message = "Supply registry for the Terraform build."
  }
}
variable "namespace" {
  type    = string
  default = null
  validation {
    condition     = var.prebuilt_image != null || var.namespace != null
    error_message = "Supply namespace for the Terraform build."
  }
}
variable "existing_registry" {
  type    = bool
  default = true
}
variable "existing_namespace" {
  type    = bool
  default = true
  validation {
    condition     = !var.existing_namespace || var.existing_registry
    error_message = "An existing namespace requires its existing registry."
  }
}
variable "public_endpoint" {
  type    = bool
  default = false
  validation {
    condition     = !var.existing_registry || !var.public_endpoint
    error_message = "Do not change the endpoint of a referenced registry."
  }
}
variable "runtime_role_create" {
  type    = bool
  default = false
}
variable "run_name" {
  type = string
  validation {
    condition     = can(regex("^s03-[a-z0-9-]{4,40}$", var.run_name))
    error_message = "Use a unique S03 validation name."
  }
}
variable "model" {
  type = object({
    name        = string, api_base = string, gateway_id = string, provider_id = string,
    token_quota = number
  })
}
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

variable "build_context" {
  type    = string
  default = null
  validation {
    condition     = var.prebuilt_image != null || var.build_context != null
    error_message = "Supply build_context for the Terraform build."
  }
}
variable "cloud_build" {
  description = "Verified existing cloud build references; missing parents are prepared by Terraform in the customer entry."
  type = object({
    tos_bucket      = string
    cp_workspace_id = string
    cp_pipeline_id  = string
  })
  default = null
}
variable "image_receipt_directory" {
  description = "Private cloud build receipt directory."
  type        = string
  default     = "/tmp/s03-image-receipts"
}
variable "enable_backend" {
  type    = bool
  default = false
}
variable "backend_type" {
  description = "New deliveries use a Service-managed private image. Domain is retained only for explicit legacy references."
  type        = string
  default     = "CustomPrivate"
  validation {
    condition     = contains(["CustomPrivate", "Domain"], var.backend_type)
    error_message = "S03_BACKEND_TYPE_UNSUPPORTED"
  }
}
variable "enable_mcp" {
  type    = bool
  default = false
}
variable "enable_agent" {
  type    = bool
  default = false
}
variable "exclusive_gateway_create" {
  description = "Create dedicated MCP and Runtime gateways with TLS access logs (log_spec) enabled for E08 denial audit. null keeps the shared entry for all resources."
  type = object({
    spec_code = string
    zone_ids  = list(string)
  })
  default = null
  validation {
    condition = var.exclusive_gateway_create == null ? true : (
      can(regex("^gateway_[a-z0-9_]+$", var.exclusive_gateway_create.spec_code)) &&
      length(distinct(var.exclusive_gateway_create.zone_ids)) >= 2 &&
      length(distinct(var.exclusive_gateway_create.zone_ids)) == length(var.exclusive_gateway_create.zone_ids) &&
      alltrue([for zone in var.exclusive_gateway_create.zone_ids : can(regex("^${var.region}-[a-z0-9]+$", zone))])
    )
    error_message = "exclusive_gateway_create needs a gateway_ spec and at least two distinct AZs in the selected region."
  }
}

variable "gateway_tls_project_id" {
  description = "Existing TLS (log service) project ID for dedicated gateway access-log delivery. null creates a dedicated project shared by the MCP and Runtime gateways; the platform requires a valid project_id whenever log_spec.enable is true."
  type        = string
  default     = null
  validation {
    condition     = var.gateway_tls_project_id == null || can(regex("^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", var.gateway_tls_project_id))
    error_message = "gateway_tls_project_id must be a TLS project ID (UUID) or null to create one."
  }
}

variable "backend_image_tag" {
  description = "Retain an independently verified backend image while publishing an Agent-only repair."
  type        = string
  default     = null
  validation {
    condition = var.backend_image_tag == null ? true : try(startswith(
      var.backend_image_tag,
      "${var.registry}-${var.region}.cr.volces.com/${var.namespace}/${var.run_name}:"
    ) && can(regex(":[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$", var.backend_image_tag)), false)
    error_message = "The retained backend image must belong to this S03 delivery repository."
  }
}
variable "backend_key" {
  type      = string
  sensitive = true
  ephemeral = true
  default   = null
  validation {
    condition     = var.backend_key == null
    error_message = "S03_BACKEND_SECRET_INPUT_UNSUPPORTED"
  }
}
variable "backend_key_version" {
  type    = number
  default = 1
  validation {
    condition     = var.backend_key_version == 1
    error_message = "S03_BACKEND_KEY_ROTATION_UNSUPPORTED"
  }
}
variable "model_key" {
  type      = string
  sensitive = true
  ephemeral = true
  default   = null
  validation {
    condition     = var.model_key == null
    error_message = "S03_MODEL_KEY_USE_RUNTIME_REFERENCE"
  }
}
variable "mcp_key" {
  type      = string
  sensitive = true
  ephemeral = true
  default   = null
  validation {
    condition     = var.mcp_key == null
    error_message = "S03_MCP_KEY_USE_RUNTIME_REFERENCE"
  }
}

variable "extra_tags" {
  description = "Optional extra tags merged onto tag-capable resources (for example AI SRE project/environment tags). Existing scenario baseline tags take precedence."
  type        = map(string)
  default     = {}
}

locals {
  base_iaas_tags = [
    { key = "scenario", value = "s03" },
    { key = "blueprint", value = "launch-new-tool-mcp" },
    { key = "blueprint-version", value = "0.1.0" },
    { key = "delivery-run", value = var.run_name },
    { key = "ownership", value = "created" },
  ]
  base_tags = [
    { Key = "scenario", Value = "s03" },
    { Key = "blueprint", Value = "launch-new-tool-mcp" },
    { Key = "blueprint-version", Value = "0.1.0" },
    { Key = "delivery-run", Value = var.run_name },
    { Key = "ownership", Value = "created" },
  ]
  base_tag_keys = toset([for tag in local.base_tags : tag.Key])
  extra_tag_keys = [
    for key in sort(keys(var.extra_tags)) : key
    if !contains(local.base_tag_keys, key)
  ]
  iaas_tags = concat(
    local.base_iaas_tags,
    [for key in local.extra_tag_keys : { key = key, value = var.extra_tags[key] }],
  )
  files = jsondecode(file("${path.module}/../runtime/build-inputs.json"))
  fingerprint = var.prebuilt_image != null ? null : sha256(join(":", concat([
    for name in local.files : filesha256("${var.build_context}/${name}")
    ], [
    filesha256("${path.module}/../../../engine/runtime_model_key.py"),
    filesha256("${path.module}/../../../engine/runtime_mcp_key.py"),
    filesha256("${path.module}/../../../engine/build/runtime_wheels.py"),
    ], [
    for wheel in jsondecode(file("${var.build_context}/runtime-wheels.json")).wheels :
    wheel.sha256 if startswith(wheel.url, "https://files.pythonhosted.org/packages/")
  ], ["linux/amd64", "0.57.4", filesha256("${path.module}/../../../modules/cloud-pipeline.yaml")])))
  publisher_fingerprint = var.prebuilt_image != null ? null : sha256(join(":", [
    filesha256("${path.module}/image_artifact.py"),
    filesha256("${path.module}/../../../engine/build/cloud_image.py"),
    filesha256("${path.module}/../../../engine/build/cloud_build.py"),
    filesha256("${path.module}/../../../engine/build/runtime_wheels.py"),
  ]))
  image_tag = var.prebuilt_image != null ? var.prebuilt_image.image : "${var.registry}-${var.region}.cr.volces.com/${var.namespace}/${var.run_name}:s03-${substr(local.fingerprint, 0, 24)}"
  runtime_artifact_tag = var.prebuilt_image != null ? var.prebuilt_image.image : (
    var.enable_backend ? data.external.published_image[0].result.tag : local.image_tag
  )
  runtime_resolved_image = var.prebuilt_image == null ? one(data.external.published_image[*].result.image) : (
    var.prebuilt_image.verify_image_locally ? one(data.external.existing_image[*].result.image) : "${replace(var.prebuilt_image.image, "/:[^:/]+$/", "")}@${var.prebuilt_image.expected_image_digest}"
  )
  # GatewayConsumer names are at most 32 characters, shorter than the API Key or Runtime name limit.
  consumer_name = length("${var.run_name}-agent") <= 32 ? "${var.run_name}-agent" : (
    "${substr(var.run_name, 0, 13)}-${substr(sha256(var.run_name), 0, 12)}-agent"
  )
  tags = concat(
    local.base_tags,
    [for key in local.extra_tag_keys : { Key = key, Value = var.extra_tags[key] }],
  )
  header_auth = {
    authorizer_type = "ApiKey"
    authorizer      = { key_auth = { api_key_location = "HEADER", parameter = "Authorization", api_keys = [{ name = "${var.run_name}-auth" }] } }
  }
  outbound_header_auth = merge(local.header_auth, {
    authorizer = { key_auth = merge(local.header_auth.authorizer.key_auth, { api_key_location = "header" }) }
  })
  public_network = { enable_public_network = true, enable_private_network = false }
  # Dedicated gateways with TLS access-log delivery (E08 denial audit); null keeps the shared entry.
  mcp_gateway_id                = var.exclusive_gateway_create == null ? null : one(volcenginecc_agentkit_gateway.mcp[*].gateway_id)
  runtime_gateway_id            = var.exclusive_gateway_create == null ? null : one(volcenginecc_agentkit_gateway.runtime[*].gateway_id)
  gateway_mode                  = var.exclusive_gateway_create == null ? "Shared" : "Exclusive"
  gateway_log_project_create    = var.exclusive_gateway_create != null && var.gateway_tls_project_id == null
  gateway_log_project_reference = var.exclusive_gateway_create != null && var.gateway_tls_project_id != null
  gateway_log_project_id        = local.gateway_log_project_create ? one(volcenginecc_tls_project.gateway_log[*].project_id) : one(data.volcenginecc_tls_project.gateway_log[*].project_id)
  # Shared Runtime endpoints include /runtime/<id>; Domain accepts only a host.
  backend_endpoint_parts = var.backend_type == "Domain" && var.enable_backend && !var.retire_original_chain ? split("/", trimprefix(trimsuffix(
  volcenginecc_agentkit_runtime.backend[0].endpoint, "/"), "https://")) : []
}

# Dedicated TLS log project shared by the MCP and Runtime gateways for access-log
# delivery (E08 denial audit). Created only when exclusive gateways are provisioned
# and no existing project is referenced; the topic_id is backfilled by the platform.
resource "volcenginecc_tls_project" "gateway_log" {
  count        = local.gateway_log_project_create ? 1 : 0
  project_name = "${var.run_name}-tls"
  # TLS Project Description: length 0-64 chars; must not contain < > ' \ or emoji (CreateProject).
  description = "S03 dedicated gateway TLS access log for E08 denial audit"
  tags        = local.iaas_tags
}

data "volcenginecc_tls_project" "gateway_log" {
  count = local.gateway_log_project_reference ? 1 : 0
  id    = var.gateway_tls_project_id
  lifecycle {
    postcondition {
      condition     = self.project_id != ""
      error_message = "S03_GATEWAY_TLS_PROJECT_NOT_FOUND"
    }
  }
}

# Dedicated MCP and Runtime gateways with TLS access-log delivery (E08 denial audit).
resource "volcenginecc_agentkit_gateway" "mcp" {
  count                  = var.exclusive_gateway_create == null ? 0 : 1
  name                   = "${var.run_name}-mcp"
  spec_code              = var.exclusive_gateway_create.spec_code
  zone_ids               = var.exclusive_gateway_create.zone_ids
  gateway_types          = ["MCPGateway"]
  enable_public_network  = true
  enable_private_network = false
  log_spec               = { enable = true, project_id = local.gateway_log_project_id }
  tags                   = [for item in(local.tags) : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
}

resource "volcenginecc_agentkit_gateway" "runtime" {
  count                  = var.exclusive_gateway_create == null ? 0 : 1
  name                   = "${var.run_name}-runtime"
  spec_code              = var.exclusive_gateway_create.spec_code
  zone_ids               = var.exclusive_gateway_create.zone_ids
  gateway_types          = ["RuntimeGateway"]
  enable_public_network  = true
  enable_private_network = false
  log_spec               = { enable = true, project_id = local.gateway_log_project_id }
  tags                   = [for item in(local.tags) : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
}

data "external" "existing_cr_registry" {
  count   = var.prebuilt_image == null && var.existing_registry ? 1 : 0
  program = ["python3", "${path.module}/../../../engine/provision/cr_reference.py"]
  query   = { kind = "registry", region = var.region, registry = var.registry }
}
data "external" "existing_cr_namespace" {
  # Read existing CR parents through production CloudControl; keep managed resources on the Registry Provider.
  count   = var.prebuilt_image == null && var.existing_namespace ? 1 : 0
  program = ["python3", "${path.module}/../../../engine/provision/cr_reference.py"]
  query   = { kind = "namespace", region = var.region, registry = var.registry, namespace = var.namespace }
}
resource "volcenginecc_cr_registry" "s03" {
  count    = var.prebuilt_image != null || var.existing_registry ? 0 : 1
  name     = var.registry
  type     = "Enterprise"
  endpoint = { enabled = var.public_endpoint }
  tags     = [for item in local.iaas_tags : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
}
resource "volcenginecc_cr_name_space" "s03" {
  count      = var.prebuilt_image != null || var.existing_namespace ? 0 : 1
  registry   = var.registry
  name       = var.namespace
  depends_on = [volcenginecc_cr_registry.s03, data.external.existing_cr_registry]
}
resource "volcenginecc_iam_role" "s03" {
  count       = var.runtime_role_create ? 1 : 0
  role_name   = var.role_name
  description = "S03 delivery ${var.run_name}"
  trust_policy_document = jsonencode({
    Statement = [{
      Effect    = "Allow", Action = ["sts:AssumeRole"]
      Principal = { Service = ["vefaas", "apig"] }
    }]
  })
  policies = [{ policy_name = "AgentKitDefaultRuntimeAccess", policy_type = "System" }]
  tags     = [for item in local.iaas_tags : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
}

variable "runtime_role_policy_document" {
  description = "Discovered missing Runtime permissions for a referenced role."
  type        = string
  default     = null
}
resource "volcenginecc_iam_policy" "runtime_supplement" {
  count           = var.runtime_role_policy_document == null ? 0 : 1
  policy_name     = "${substr(var.run_name, 0, 40)}-${substr(sha256(var.run_name), 0, 8)}-supplement"
  policy_type     = "Custom"
  description     = "S03 missing Runtime permissions for the referenced execution role"
  policy_document = var.runtime_role_policy_document
  policy_roles    = [{ name = var.role_name }]
  lifecycle {
    precondition {
      condition     = !var.runtime_role_create
      error_message = "IAM_ROLE_SUPPLEMENT_REQUIRES_REFERENCED_ROLE"
    }
  }
}
moved {
  from = volcenginecc_cr_repository.s03
  to   = volcenginecc_cr_repository.s03[0]
}

resource "volcenginecc_cr_repository" "s03" {
  count        = var.prebuilt_image == null ? 1 : 0
  registry     = var.registry
  namespace    = var.namespace
  name         = var.run_name
  access_level = "Private"
  description  = "Disposable S03 MCP acceptance image"
  depends_on   = [volcenginecc_cr_name_space.s03, data.external.existing_cr_registry, data.external.existing_cr_namespace]
}
resource "terraform_data" "publish_image" {
  count            = var.enable_backend && var.prebuilt_image == null ? 1 : 0
  input            = { tag = local.image_tag }
  triggers_replace = [local.image_tag, local.fingerprint, local.publisher_fingerprint]
  depends_on       = [volcenginecc_cr_repository.s03]
  provisioner "local-exec" {
    command = "python3 \"$S03_IMAGE_SCRIPT\" build"
    environment = {
      S03_IMAGE_SCRIPT      = abspath("${path.module}/image_artifact.py")
      S03_IMAGE_TAG         = self.input.tag
      S03_BUILD_CONTEXT     = var.build_context
      S03_BUILD_FINGERPRINT = local.fingerprint
      S03_IMAGE_PLATFORM    = "linux/amd64"
      S03_DELIVERY_RUN      = var.run_name
      S03_IMAGE_RECEIPT     = "${var.image_receipt_directory}/${local.fingerprint}.json"
      S03_CLOUD_BUILD       = jsonencode(var.cloud_build)
    }
  }
  lifecycle {
    precondition {
      condition     = var.cloud_build == null ? false : alltrue([for value in var.cloud_build : value != ""])
      error_message = "S03_CLOUD_BUILD_REFERENCES_REQUIRED"
    }
  }
}
data "external" "published_image" {
  count   = var.enable_backend && var.prebuilt_image == null ? 1 : 0
  program = ["python3", "${path.module}/image_artifact.py", "resolve"]
  query = {
    tag         = terraform_data.publish_image[0].output.tag
    receipt     = "${var.image_receipt_directory}/${local.fingerprint}.json"
    fingerprint = local.fingerprint
  }
}
data "external" "existing_image" {
  count   = var.prebuilt_image == null ? 0 : (var.prebuilt_image.verify_image_locally ? 1 : 0)
  program = ["python3", "${path.module}/image_artifact.py", "resolve"]
  query   = { tag = var.prebuilt_image.image }
}

resource "volcenginecc_iam_policy" "runtime_key_read" {
  count       = var.runtime_role_create ? 1 : 0
  policy_name = "${substr(var.run_name, 0, 40)}-${substr(sha256(var.run_name), 0, 8)}-key-read"
  policy_type = "Custom"
  policy_document = jsonencode({
    Statement = [{
      Effect   = "Allow"
      Action   = ["agentkit:GetGatewayConsumerApiKey", "agentkit:GetMCPToolset"]
      Resource = ["*"]
    }]
  })
  policy_roles = [{ name = var.role_name }]
  depends_on   = [volcenginecc_iam_role.s03]
}

resource "volcenginecc_agentkit_runtime" "backend" {
  count               = var.backend_type == "Domain" && var.enable_backend && !var.retire_original_chain ? 1 : 0
  name                = "${var.run_name}-backend"
  artifact_type       = "image"
  artifact_url        = var.backend_image_tag != null ? var.backend_image_tag : local.runtime_artifact_tag
  role_name           = var.role_name
  depends_on          = [volcenginecc_iam_role.s03, volcenginecc_iam_policy.runtime_supplement]
  gateway_mode        = local.gateway_mode
  gateway_instance_id = local.runtime_gateway_id
  max_concurrency     = 10
  apmplus_enable      = true
  max_instance        = 1
  cpu_milli           = 2000
  memory_mb           = 4096
  envs                = [for item in([{ key = "S03_COMPONENT", value = "backend" }]) : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
  authorizer_configuration = {
    key_auth = { api_key_name = "${var.run_name}-backend", api_key_location = "header" }
  }
  tags = [for item in(local.tags) : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
  lifecycle {
    precondition {
      condition     = var.prebuilt_image == null ? can(regex("@sha256:[a-f0-9]{64}$", local.runtime_resolved_image)) : local.runtime_resolved_image == "${replace(var.prebuilt_image.image, "/:[^:/]+$/", "")}@${var.prebuilt_image.expected_image_digest}"
      error_message = "S03_RUNTIME_IMAGE_DIGEST_REQUIRED"
    }
  }
}
resource "volcenginecc_agentkit_gateway_consumer" "s03" {
  consumer_name = local.consumer_name
  enable        = true
  tags          = [for item in(local.tags) : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
}
resource "volcenginecc_agentkit_gateway_consumer_api_key" "s03" {
  consumer_id           = volcenginecc_agentkit_gateway_consumer.s03.id
  consumer_api_key_name = "${var.run_name}-agent"
}
resource "volcenginecc_agentkit_model_gateway_consumer_config" "s03" {
  model_gateway_id = var.model.gateway_id
  consumer_source = {
    type = "GatewayConsumer", resource_id = volcenginecc_agentkit_gateway_consumer.s03.id
  }
  authz_config = {
    allow_all_providers = false, allow_all_model_gateway_models = false
    provider_authz_configs = [{
      provider_id             = var.model.provider_id, allow_all_provider_models = false
      allowed_provider_models = [{ provider_model_name = var.model.name }]
    }]
  }
  rate_limit_config = {
    enable = true, rules = [{ type = "Token", period = { period_type = "Minute" }, value = var.model.token_quota }]
  }
  depends_on = [volcenginecc_agentkit_gateway_consumer_api_key.s03]
}
resource "volcenginecc_agentkit_mcp_service" "s03" {
  count = var.enable_mcp && !var.retire_original_chain ? 1 : 0
  name  = "${var.run_name}-service"
  path = var.backend_type == "CustomPrivate" ? "/mcp" : "/${join("/", concat(
  slice(local.backend_endpoint_parts, 1, length(local.backend_endpoint_parts)), ["mcp"]))}"
  gateway_mode        = local.gateway_mode
  gateway_instance_id = local.mcp_gateway_id
  backend_type        = var.backend_type
  role_name           = var.role_name
  protocol_type       = "MCP"
  # Shared defaults to the public endpoint; require its actual readback in delivery.
  # The API does not return this creation-only object.
  backend_configuration = {
    custom_mcp_configuration = var.backend_type == "CustomPrivate" ? {
      enable_apmplus = true
      private_package = {
        image_url = coalesce(var.backend_image_tag, local.runtime_artifact_tag)
        command   = "python /app/backend_app.py"
        envs      = [{ key = "S03_COMPONENT", value = "backend" }]
      }
    } : null
    custom_configuration = var.backend_type == "Domain" ? {
      domain = local.backend_endpoint_parts[0]
      port   = 443, protocol_type = "HTTPS"
    } : null
  }
  inbound_authorizer_configuration = local.header_auth
  tags                             = [for item in(local.tags) : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
  depends_on                       = [volcenginecc_iam_role.s03, volcenginecc_iam_policy.runtime_supplement]
  lifecycle {
    precondition {
      condition     = var.backend_type == "CustomPrivate"
      error_message = "S03_MCP_BACKEND_CREDENTIAL_PATH_UNAVAILABLE"
    }
    precondition {
      condition     = can(regex("@sha256:[a-f0-9]{64}$", local.runtime_resolved_image))
      error_message = "S03_RUNTIME_IMAGE_DIGEST_REQUIRED"
    }
    precondition {
      condition     = var.backend_image_tag == null
      error_message = "S03_MANAGED_BACKEND_USE_VERIFIED_PREBUILT_IMAGE"
    }
  }
}
variable "toolset_replacement" {
  description = "Create a replacement before reconnecting the existing Agent; requires an explicit recovery scope."
  type        = bool
  default     = false
}
variable "retire_original_toolset" {
  description = "Delete the original Toolset only after the replacement Agent path has been independently verified."
  type        = bool
  default     = false
  validation {
    condition     = !var.retire_original_toolset || var.toolset_replacement
    error_message = "S03_TOOLSET_REPLACEMENT_REQUIRED"
  }
}
variable "mcp_key_version" {
  type    = number
  default = 1
  validation {
    condition     = var.mcp_key_version == 1
    error_message = "S03_MCP_KEY_VERSION_USE_RUNTIME_REFERENCE"
  }
}
resource "volcenginecc_agentkit_mcp_toolset" "s03" {
  count               = var.enable_mcp && !var.retire_original_toolset ? 1 : 0
  name                = "${var.run_name}-toolset"
  path                = "/mcp"
  mode                = "AllTools"
  gateway_mode        = local.gateway_mode
  gateway_instance_id = local.mcp_gateway_id
  mcp_services = [{
    mcp_service_id = var.switch_toolset_to_rotation_service ? volcenginecc_agentkit_mcp_service.rotation[0].id : volcenginecc_agentkit_mcp_service.s03[0].id
    is_all_tools   = false
    mcp_tools      = [{ name = "lookup_order" }]
  }]
  authorizer_configuration = local.header_auth
  tags                     = [for item in(local.tags) : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
}
resource "volcenginecc_agentkit_mcp_toolset" "replacement" {
  count               = var.enable_mcp && var.toolset_replacement ? 1 : 0
  name                = "${var.run_name}-toolset-r2"
  path                = "/mcp"
  mode                = "AllTools"
  gateway_mode        = local.gateway_mode
  gateway_instance_id = local.mcp_gateway_id
  mcp_services = [{
    mcp_service_id = volcenginecc_agentkit_mcp_service.s03[0].id
    is_all_tools   = false
    mcp_tools      = [{ name = "lookup_order" }]
  }]
  authorizer_configuration = local.header_auth
  tags                     = [for item in local.tags : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
}
locals {
  active_toolset_id = var.toolset_replacement ? one(volcenginecc_agentkit_mcp_toolset.replacement[*].id) : one(volcenginecc_agentkit_mcp_toolset.s03[*].id)
  active_toolset_base_endpoint = one([
    for service in(var.toolset_replacement ? volcenginecc_agentkit_mcp_toolset.replacement : volcenginecc_agentkit_mcp_toolset.s03) :
    one([for network in service.network_configurations : network.endpoint if lower(network.network_type) == "public"])
  ])
  active_toolset_endpoint = local.active_toolset_base_endpoint == null ? null : (
    endswith(local.active_toolset_base_endpoint, "/mcp") ? local.active_toolset_base_endpoint : "${trimsuffix(local.active_toolset_base_endpoint, "/")}/mcp"
  )
}
resource "volcenginecc_agentkit_runtime" "agent" {
  count               = var.enable_agent ? 1 : 0
  name                = "${var.run_name}-agent"
  artifact_type       = "image"
  artifact_url        = local.runtime_artifact_tag
  role_name           = var.role_name
  gateway_mode        = local.gateway_mode
  gateway_instance_id = local.runtime_gateway_id
  max_concurrency     = 10
  apmplus_enable      = true
  max_instance        = 1
  cpu_milli           = 2000
  memory_mb           = 4096
  # The app uses its IAM role and the exact Toolset/Service references below.
  # A second native binding causes Runtime readback to include the router key.
  envs = [for item in([
    { key = "S03_COMPONENT", value = "agent" },
    { key = "MODEL_AGENT_PROVIDER", value = "openai" },
    { key = "MODEL_AGENT_NAME", value = var.model.name },
    { key = "MODEL_AGENT_API_BASE", value = var.model.api_base },
    { key = "MODEL_AGENT_REGION", value = var.region },
    { key = "MODEL_AGENT_CONSUMER_ID", value = volcenginecc_agentkit_gateway_consumer.s03.id },
    { key = "MODEL_AGENT_CONSUMER_API_KEY_ID", value = volcenginecc_agentkit_gateway_consumer_api_key.s03.id },
    { key = "MCP_GATEWAY_REGION", value = var.region },
    { key = "MCP_GATEWAY_TOOLSET_ID", value = local.active_toolset_id },
    { key = "MCP_GATEWAY_SERVICE_ID", value = var.switch_toolset_to_rotation_service ? volcenginecc_agentkit_mcp_service.rotation[0].id : volcenginecc_agentkit_mcp_service.s03[0].id },
    { key = "MCP_GATEWAY_KEY_NAME", value = "${var.run_name}-auth" },
    { key = "MCP_GATEWAY_URL", value = local.active_toolset_endpoint }
  ]) : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
  authorizer_configuration = {
    # Keep KeyAuth and use the provider's optional platform default for its location.
    key_auth = { api_key_name = "${var.run_name}-agent" }
  }
  tags       = [for item in(local.tags) : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
  depends_on = [volcenginecc_agentkit_model_gateway_consumer_config.s03, volcenginecc_iam_role.s03, volcenginecc_iam_policy.runtime_supplement, volcenginecc_iam_policy.runtime_key_read]
  lifecycle {
    precondition {
      condition     = var.prebuilt_image == null ? can(regex("@sha256:[a-f0-9]{64}$", local.runtime_resolved_image)) : local.runtime_resolved_image == "${replace(var.prebuilt_image.image, "/:[^:/]+$/", "")}@${var.prebuilt_image.expected_image_digest}"
      error_message = "S03_RUNTIME_IMAGE_DIGEST_REQUIRED"
    }
  }
}
output "consumer_reference" {
  value = {
    consumer_id = volcenginecc_agentkit_gateway_consumer.s03.id
    api_key_id  = volcenginecc_agentkit_gateway_consumer_api_key.s03.id
    config_id   = volcenginecc_agentkit_model_gateway_consumer_config.s03.id
  }
}
output "backend_id" { value = one(volcenginecc_agentkit_runtime.backend[*].id) }
output "backend_endpoint" { value = one(volcenginecc_agentkit_runtime.backend[*].endpoint) }
output "backend_type" { value = var.backend_type }
output "service_id" { value = var.switch_toolset_to_rotation_service ? one(volcenginecc_agentkit_mcp_service.rotation[*].id) : one(volcenginecc_agentkit_mcp_service.s03[*].id) }
output "toolset_id" { value = local.active_toolset_id }
output "toolset_endpoint" { value = local.active_toolset_endpoint }
output "agent_id" { value = one(volcenginecc_agentkit_runtime.agent[*].id) }
output "agent_endpoint" { value = one(volcenginecc_agentkit_runtime.agent[*].endpoint) }
output "image_tag" {
  value      = var.backend_image_tag != null ? var.backend_image_tag : local.runtime_artifact_tag
  depends_on = [terraform_data.publish_image]
}
output "image_digest" { value = local.runtime_resolved_image }
output "runtime_id" { value = one(volcenginecc_agentkit_runtime.agent[*].id) }
output "runtime_endpoint" { value = one(volcenginecc_agentkit_runtime.agent[*].endpoint) }
output "runtime_image_tag" { value = local.runtime_artifact_tag }
output "runtime_image_digest" { value = local.runtime_resolved_image }
