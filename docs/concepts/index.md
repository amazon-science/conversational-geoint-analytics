# Concepts

Architecture diagrams show what the boxes are. Concepts explain how the system behaves when a request flows through them — the runtime dynamics that span multiple services.

| Concept | Question it answers |
|---------|---------------------|
| [Workspaces](workspaces.md) | What is a workspace? How does isolation work across the platform? |
| [Execution Flow](execution-flow.md) | What happens when a user sends a message? |
| [Tool Discovery](tool-discovery.md) | How does an agent find a data source and pull data from it? |
| [Connector Ingest](connector-ingest.md) | How much does one query bring in, and how does the agent get the rest? |
| [Skills and Context](skills-and-context.md) | How do platform admins give every agent new playbooks, standing instructions, or a different base prompt without a deploy? |
| [Trust Boundaries](trust-boundaries.md) | Who holds what credentials? How does auth flow between services? |
| [Observability](observability.md) | How do you trace a request across services? How do logs correlate with traces? |
