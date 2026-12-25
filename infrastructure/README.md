# Infrastructure

This directory currently contains a local Redis Docker Compose definition and documentation for deployment requirements and the process-local metrics endpoint. It does not provision an application host, database, TLS proxy, or production Redis instance.

- [`docker/`](docker/README.md): local Redis service definition.
- [`deployment/`](deployment/README.md): production environment and reverse-proxy requirements.
- [`observability/`](observability/README.md): current `/metrics` behavior and its limits.

Configure production services in the hosting platform and keep credentials in its secret manager. See the root README for local application setup.
