"use client";

/**
 * Core Operators Plugin — registers all built-in scriptable actions.
 *
 * Every operator is discoverable via the command palette and invocable
 * from scripts, plugins, or macro recordings.
 */

import type { PluginManifest } from "@fangorn/plugins";
import { coreOperators } from "./core-operators";

export const coreOperatorsPlugin: PluginManifest = {
    id: "fangorn.core.operators",
    name: "Core Operators",
    version: "1.0.0",
    author: "Fangorn",
    description: "Built-in operators for viewports, selection, settings, chat, and datasets.",
    contributions: {
        operators: coreOperators,
    },
    activate() {},
};
