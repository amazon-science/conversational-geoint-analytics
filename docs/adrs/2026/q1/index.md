# 2026 Q1 — Platform Foundations

| ADR | Claimed | Actual | Component | Summary |
|-----|---------|--------|-----------|---------|
| [Warden authorization enforcement](../q1/warden-authorization-enforcement.md) | Implemented | **Implemented; public and readable workspaces superseded** | Warden | Three-tier auth: role-action gating, resource permissions, grants and audit |
| [Zero-downtime rolling upgrades](zero-downtime-rolling-upgrades.md) | Draft | **Implemented** | Infrastructure | PDBs, preStop hooks, terminationGracePeriod, Envoy EDS coordination |
| [Xylem gateway refactor](../q1/xylem-gateway-refactor.md) | Draft | **Partial** | Xylem | xylem-workspace MCP + passthrough tool manager exist; deployment separation incomplete |
| [Platform PKI and signing](../q1/platform-pki-signing-infrastructure.md) | Draft | **Partial** | Platform | Execution token ES256 signing exists; no service certs or artifact signing |
