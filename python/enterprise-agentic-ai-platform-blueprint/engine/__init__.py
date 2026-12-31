"""Shared delivery engine for the scenario samples.

Terraform remains the only resource writer. Modules that call cloud APIs import
the Volcengine SDK only where the original sample code did, so preflight and
dependency listings keep working without it.

Runtime key helpers stay at their stable paths: build contexts copy them as
standalone sources and the registered S02 image source binds those bytes.
"""
