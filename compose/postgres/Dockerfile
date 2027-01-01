# The one home of the database image's pin. compose.yaml builds this directory; CI runs the amd64 image,
# whose reference and cache key .github/actions/postgres-image/action.yml reads from here.
# v0.4-beta-fork.54. Dependabot cannot order pgrust's version tags, but it follows the digest of `latest`.
FROM ghcr.io/nitjsefnie/pgrust:latest@sha256:10e2701c0bbde96a49068d10a071be6cd95ebc9fee8904f7fb61c472bb2a755c AS amd64

# pgrust is published for amd64 alone; other machines keep PostgreSQL.
FROM mirror.gcr.io/library/postgres:16.16@sha256:8c56a5f8982cf54400049fdfa1887ac6c3894f9a3c2e1c96646a69a7b9751084 AS arm64

FROM ${TARGETARCH}
