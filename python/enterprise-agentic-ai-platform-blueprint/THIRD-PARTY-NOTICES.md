# Third-party notices

This file covers the upstream components referenced by the S01 and S02 deployment samples. The tools, Terraform providers, Python distributions, and container base images listed below are obtained from their respective publishers when needed. Their executable or image contents are not bundled with the sample repository. They remain subject to their respective license and use terms. See [LICENSE](LICENSE) and [NOTICE](NOTICE) for the project license text and copyright notice.

## Python dependencies

| Component | Version | Publisher license reference |
|---|---|---|
| `volcenginesdk-core`, `volcenginesdk-sts`, `volcenginesdk-iam`, `volcenginesdk-cr`, `volcenginesdk-quota`, `volcenginesdk-apmplusserver` | `5.0.59` | Apache License 2.0, as declared by the distributions. See the [Volcengine Python SDK](https://github.com/volcengine/volcengine-python-sdk) and the license files included in each distribution. |
| `tos` | `2.9.3` | Apache License 2.0 text in the [TOS Python distribution](https://pypi.org/project/tos/2.9.3/). |
| `PyYAML` | `6.0.3` | MIT, as declared by the [PyYAML distribution](https://pypi.org/project/PyYAML/6.0.3/). |
| `volcengine` | `1.0.229` | MIT License, as declared by the [Volcengine distribution](https://pypi.org/project/volcengine/1.0.229/). |

The table identifies the distributions pinned by the sample requirements. Refer to the notices packaged with downloaded distributions for their transitive dependencies.

## Deployment tools and container images

| Component | Version or pin | Publisher source |
|---|---|---|
| Terraform | `1.11.4` | [Terraform release](https://releases.hashicorp.com/terraform/1.11.4/) |
| Terraform Provider for Volcengine Cloud Control | `0.0.84` | [Terraform Registry](https://registry.terraform.io/providers/volcengine/volcenginecc/0.0.84) |
| Terraform External Provider | `2.3.5` | [Terraform Registry](https://registry.terraform.io/providers/hashicorp/external/2.3.5) |
| AgentKit CLI | `0.57.4` | [Publisher checksums](https://agentkit-cli.tos-cn-beijing.volces.com/0.57.4/SHA256SUMS) |
| AgentKit `hello_world` base image | `sha256:fe855ab96d094b37f9b09fbc701fd3d00066dd12825c18e85f65555f16babe70` | Image reference in the S01 and S02 Runtime Dockerfiles |
| Python base image for the additional S02 app Dockerfile | `python:3.12-slim` | [Official Python image](https://hub.docker.com/_/python) |

See the Dockerfiles, Terraform lock files, and tool installation code for the exact build inputs. These references do not change the license or use terms of the upstream components.
