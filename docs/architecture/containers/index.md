# Deep dives

The platform's containers — what deploys, how they communicate, and who owns which
store — are described once, in the [Architecture overview](../c4-model.md). This
section holds the deeper cuts that don't belong in that map.

| Page | What it covers |
|---|---|
| [Infrastructure](infrastructure.md) | CDK stacks, Helm charts, deploy scripts, cluster configs, container images |
| [Data Services](services.md) | Iceberg table maintenance (Spark compaction, manifest rewrite) |
| [Web UI](ui.md) | Next.js app, core SDK, plugin system, viewport registry |
| [Testing](testing.md) | Test layers, what each gates, and where they run |

For what's *inside* a single service, see [Components](../components/index.md).
For what a service promises an integrator, see
[Component Guarantees](../c4-guarantees.md).
