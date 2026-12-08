# Fangorn

Fangorn is a conversational platform for geospatial intelligence analytics. Users describe objectives in natural language; agents decompose them into tool sequences, execute against a catalogue of MCP servers, and persist results as workspace objects. This repository accompanies the paper [Fangorn: A Conversational Platform for Geospatial Intelligence Analytics](https://www.amazon.science/publications/fangorn-a-conversational-platform-for-geospatial-intelligence-analytics-demo) (ACM SIGSPATIAL 2026, Demo Track).

The platform is not limited to geospatial analysis. It handles document generation, ML model lifecycle, spatial correlation, event monitoring, and any domain reachable through its tool catalogue. The unifying contract is MCP: every capability is a tool, every tool produces traceable workspace objects, and every object carries dimensional metadata that enables cross-dataset reasoning.

## Architecture

This documentation follows the [C4 model](https://c4model.com/) — zooming in one level at a time:

| Level | Question | Document |
|-------|----------|----------|
| **Context + Container** | What is Fangorn, who uses it, and what actually deploys? | [Architecture overview](architecture/c4-model.md) |
| **Component** | What's inside each service? | [Components](architecture/components/index.md) |
| **Behaviour** | How does it act at runtime? | [Concepts](concepts/index.md) |
| **Contract** | What does each service promise an integrator? | [Component Guarantees](architecture/c4-guarantees.md) |

Code-level detail lives in the source itself — docstrings, type signatures, and the per-package `AGENTS.md`.

## Design principles

1. **Uniform tool contract** (MCP) — every capability, from ESRI feature queries to ML model deployment, is an MCP tool behind a single gateway
2. **Dimensional metadata** — workspace objects carry spatial, temporal, tabular, model, and capability dimensions that enable correlation without integration code

## Quick links

| Topic | Where |
|-------|-------|
| Names and acronyms you don't recognise | [Glossary](glossary.md) |
| How a request actually flows | [Concepts](concepts/index.md) |
| Local development setup | [Local development](deployment/local-development.md) |
| Standing up an AWS environment | [Deployment](deployment/index.md) |
| Design decisions | [ADRs](adrs/index.md) |
| System boundaries and actors | [Architecture overview](architecture/c4-model.md) |
| Service internals | [Component diagrams](architecture/components/index.md) |
