# Third-party components

| Component | Version | License | Where |
| --- | --- | --- | --- |
| github.com/lib/pq | v1.10.9 | MIT (see `libpq-MIT.txt`, vendored `LICENSE.md`) | `environment/settlement/vendor/github.com/lib/pq` |
| Go toolchain | 1.22.12 | BSD-3-Clause (see `BSD-3-Clause.txt`) | copied from `golang:1.22-bookworm` into the task image |
| PostgreSQL | 16.16 | PostgreSQL License (see `PostgreSQL.txt`) | installed in the `postgres:16-bookworm` image |
| golang:1.22-bookworm | official image | Go BSD-3-Clause + Debian package licenses | build stage only, not redistributed in this repository |
| postgres:16-bookworm | official image | PostgreSQL License + Debian package licenses | runtime base image, pulled at build time |

The repository itself redistributes the vendored `github.com/lib/pq` sources with their MIT license
notice. No other third-party source code, datasets, models or binary assets are redistributed.
All domain code, task text, tests and data generators are original work under the root MIT license.
