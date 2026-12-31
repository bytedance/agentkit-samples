variable "runtime_role_create" {
  description = "Create a delivery-owned execution role when discovery found no approved default role."
  type        = bool
  default     = false
  nullable    = false
}

variable "runtime_role_policy_document" {
  description = "Discovered missing Runtime permissions; null when the referenced role is sufficient."
  type        = string
  default     = null
}

resource "volcenginecc_iam_policy" "runtime_supplement" {
  count           = var.runtime_role_policy_document == null ? 0 : 1
  policy_name     = "S01_Runtime_${var.delivery_run}_supplement"
  policy_type     = "Custom"
  description     = "S01 missing Runtime permissions for the referenced execution role"
  policy_document = var.runtime_role_policy_document
  policy_roles    = [{ name = var.runtime_deployment.role_name }]
  lifecycle {
    precondition {
      condition     = !var.runtime_role_create
      error_message = "IAM_ROLE_SUPPLEMENT_REQUIRES_REFERENCED_ROLE"
    }
  }
}

# Actual candidate schema: Volcengine::IAM::Role; Policies are attached during Create.
resource "volcenginecc_iam_role" "s01" {
  count       = var.runtime_role_create ? 1 : 0
  role_name   = var.runtime_deployment.role_name
  description = "S01 delivery ${var.delivery_run}"
  trust_policy_document = jsonencode({
    Statement = [{
      Effect    = "Allow"
      Action    = ["sts:AssumeRole"]
      Principal = { Service = ["vefaas", "apig"] }
    }]
  })
  policies = [
    { policy_name = "AgentKitDefaultRuntimeAccess", policy_type = "System" },
    { policy_name = volcenginecc_iam_policy.runtime_model_key[0].policy_name, policy_type = "Custom" },
  ]
  tags = [for item in local.resource_tags_native : { key = try(item.key, item.Key), value = try(item.value, item.Value) }]
}

resource "volcenginecc_iam_policy" "runtime_model_key" {
  count       = var.runtime_role_create ? 1 : 0
  policy_name = "S01_ModelKey_${substr(sha256(var.delivery_run), 0, 16)}"
  policy_type = "Custom"
  description = "Read Consumer API Keys for the S01 Runtime."
  policy_document = jsonencode({
    Statement = [{ Effect = "Allow", Action = ["agentkit:GetGatewayConsumerApiKey"], Resource = ["*"] }]
  })
}
