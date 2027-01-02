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

provider "volcenginecc" {
  region    = "cn-beijing"
  endpoints = { cloudcontrolapi = "open.volcengineapi.com" }
}

variable "name" {
  type = string
  validation {
    condition     = can(regex("^s04-[a-z0-9][a-z0-9-]{2,20}[a-z0-9]$", var.name))
    error_message = "S04_CUSTOMER_NAME"
  }
}

variable "account_id" {
  type = string
}

variable "zone_id" {
  type = string
}

variable "references" {
  type = object({
    network          = optional(object({ vpc_id = string, subnet_id = string }))
    session_store_id = optional(string)
    runtime_role     = optional(string)
    registry         = optional(string)
    namespace        = optional(string)
  })
  default = {}
  validation {
    condition     = var.references.session_store_id == null || var.references.network != null
    error_message = "S04_CUSTOMER_SESSION_NETWORK: an existing session store requires its VPC and subnet references."
  }
  validation {
    condition     = var.references.namespace == null || var.references.registry != null
    error_message = "S04_CUSTOMER_CR_REFERENCE_PAIR"
  }
}

variable "identity_reference" {
  type = object({
    pool_uid  = string
    issuer    = string
    discovery = string
    users     = object({ a = object({ id = string, sub = string }), b = object({ id = string, sub = string }) })
  })
  nullable = false
  validation {
    condition = (
      var.identity_reference.users.a.id != var.identity_reference.users.b.id &&
      var.identity_reference.users.a.sub != var.identity_reference.users.b.sub &&
      alltrue([for user in values(var.identity_reference.users) : user.id != "" && user.sub != ""])
    )
    error_message = "S04_CUSTOMER_IDENTITY_REFERENCES_REQUIRED: use two distinct users from the referenced pool."
  }
}

variable "openviking" {
  description = "Approved existing Beijing OpenViking collection, data scope and pinned KMS version; never a key value."
  type = object({
    collection_id   = string
    space_id        = string
    user_id         = string
    agent_id        = string
    knowledge_uri   = string
    key_secret_name = string
    key_version_id  = string
  })
  nullable = false
  validation {
    condition = alltrue([
      can(regex("^ov-[a-z0-9-]{4,63}$", var.openviking.collection_id)),
      can(regex("^[A-Za-z0-9_-]{1,128}$", var.openviking.space_id)),
      can(regex("^[A-Za-z0-9_-]{1,128}$", var.openviking.user_id)),
      can(regex("^[A-Za-z0-9_-]{1,128}$", var.openviking.agent_id)),
      can(regex("^viking://resources/s04-[a-z0-9-]+(/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127})*$", var.openviking.knowledge_uri)),
      can(regex("^[A-Za-z0-9/_+=.@-]{2,128}$", var.openviking.key_secret_name)),
      can(regex("^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$", var.openviking.key_version_id)),
    ])
    error_message = "Use approved OpenViking IDs, an S04-only knowledge subtree, and a pinned KMS secret version."
  }
}

variable "extra_tags" {
  description = "Optional extra tags merged onto tag-capable resources (for example AI SRE project/environment tags). Existing scenario baseline tags take precedence."
  type        = map(string)
  default     = {}
}

locals {
  base_tags = [
    { key = "scenario", value = "s04" },
    { key = "blueprint", value = "launch-new-knowledge-qa" },
    { key = "blueprint-version", value = "0.1.0" },
    { key = "delivery-run", value = var.name },
    { key = "ownership", value = "created" },
  ]
  base_tag_keys = toset([for tag in local.base_tags : tag.key])
  extra_tag_keys = [
    for key in sort(keys(var.extra_tags)) : key
    if !contains(local.base_tag_keys, key)
  ]
  tags = concat(
    local.base_tags,
    [for key in local.extra_tag_keys : { key = key, value = var.extra_tags[key] }],
  )
  runtime_tags = concat(
    [for tag in local.base_tags : { Key = tag.key, Value = tag.value }],
    [for key in local.extra_tag_keys : { Key = key, Value = var.extra_tags[key] }],
  )
  openviking_env = concat([
    { key = "S04_KNOWLEDGE_BACKEND", value = "openviking" },
  ], [for key, value in var.openviking : { key = "S04_OPENVIKING_${upper(key)}", value = value }])
  registry  = coalesce(var.references.registry, var.name)
  namespace = coalesce(var.references.namespace, var.name)
  network = var.references.network == null ? {
    vpc_id    = volcenginecc_vpc_vpc.network[0].vpc_id
    subnet_id = volcenginecc_vpc_subnet.network[0].subnet_id
  } : var.references.network
  foundation = {
    name             = var.name
    image_repository = "${local.registry}-cn-beijing.cr.volces.com/${local.namespace}/${var.name}"
    session_store_id = var.references.session_store_id == null ? volcenginecc_agentkit_session_store.session[0].session_store_id : var.references.session_store_id
    vpc_id           = local.network.vpc_id
    subnet_id        = local.network.subnet_id
    runtime_role     = var.references.runtime_role == null ? volcenginecc_iam_role.runtime[0].role_name : var.references.runtime_role
  }
  identity = {
    issuer          = var.identity_reference.issuer
    discovery       = var.identity_reference.discovery
    client_id       = volcenginecc_id_user_pool_client.demo.client_uid
    allowed_subject = var.identity_reference.users.a.sub
  }
}

resource "volcenginecc_vpc_vpc" "network" {
  count      = var.references.network == null ? 1 : 0
  vpc_name   = "${var.name}-vpc"
  cidr_block = "10.94.0.0/24"
  tags       = [for item in local.tags : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
}

resource "volcenginecc_vpc_subnet" "network" {
  count       = var.references.network == null ? 1 : 0
  subnet_name = "${var.name}-subnet"
  vpc_id      = volcenginecc_vpc_vpc.network[0].vpc_id
  zone_id     = var.zone_id
  cidr_block  = "10.94.0.0/26"
  tags        = [for item in local.tags : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
}

resource "volcenginecc_agentkit_session_store" "session" {
  count         = var.references.session_store_id == null ? 1 : 0
  name          = "${var.name}-sessions"
  provider_type = "SERVERLESS_PG"
  vpc_config    = { vpc_id = local.network.vpc_id, subnet_ids = [local.network.subnet_id] }
}

variable "runtime_role_policy_document" {
  description = "Discovered missing Runtime permissions for the referenced execution role."
  type        = string
  default     = null
}

resource "volcenginecc_iam_policy" "runtime_supplement" {
  count           = var.runtime_role_policy_document == null ? 0 : 1
  policy_name     = "${var.name}-runtime-supplement"
  policy_type     = "Custom"
  description     = "S04 missing Runtime permissions for the referenced execution role"
  policy_document = var.runtime_role_policy_document
  policy_roles    = [{ name = var.references.runtime_role }]
  lifecycle {
    precondition {
      condition     = var.references.runtime_role != null
      error_message = "IAM_ROLE_SUPPLEMENT_REQUIRES_REFERENCED_ROLE"
    }
  }
}

resource "volcenginecc_iam_role" "runtime" {
  count       = var.references.runtime_role == null ? 1 : 0
  role_name   = "${var.name}-runtime"
  description = "S04 delivery-owned Runtime execution role"
  trust_policy_document = jsonencode({
    Statement = [{ Effect = "Allow", Action = ["sts:AssumeRole"], Principal = { Service = ["vefaas", "apig"] } }]
  })
  policies = [{ policy_name = "AgentKitDefaultRuntimeAccess", policy_type = "System" }]
  tags     = [for item in local.tags : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
}

resource "volcenginecc_cr_registry" "image" {
  count    = var.prebuilt_image == null && var.references.registry == null ? 1 : 0
  name     = local.registry
  type     = "Enterprise"
  endpoint = { enabled = true }
  tags     = [for item in local.tags : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
}

resource "volcenginecc_cr_name_space" "image" {
  count      = var.prebuilt_image == null && var.references.namespace == null ? 1 : 0
  registry   = local.registry
  name       = local.namespace
  depends_on = [volcenginecc_cr_registry.image]
}

resource "volcenginecc_iam_policy" "openviking" {
  count       = var.references.runtime_role == null ? 1 : 0
  policy_name = "${var.name}-openviking-secret"
  policy_type = "Custom"
  description = "S04 Runtime read access to the referenced OpenViking KMS Secret"
  policy_document = jsonencode({
    Statement = [{
      Effect   = "Allow"
      Action   = ["kms:GetSecretValue"]
      Resource = ["trn:kms:cn-beijing:${var.account_id}:secrets/${var.openviking.key_secret_name}"]
    }]
  })
  policy_roles = [{ name = volcenginecc_iam_role.runtime[0].role_name }]
}

resource "volcenginecc_id_user_pool_client" "demo" {
  user_pool_uid            = var.identity_reference.pool_uid
  name                     = "${var.name}-login"
  client_type              = "WEB_APPLICATION"
  allowed_callback_urls    = ["http://localhost:18764/callback"]
  development_mode_enabled = true
}

output "runtimes" {
  value = { for name, node in volcenginecc_agentkit_runtime.node : name => {
    id = node.runtime_id, endpoint = node.endpoint
  } }
}

output "delivery_config" {
  sensitive = true
  value = {
    foundation    = local.foundation
    identity      = local.identity
    user_pool_uid = var.identity_reference.pool_uid
    users         = var.identity_reference.users
  }
}
