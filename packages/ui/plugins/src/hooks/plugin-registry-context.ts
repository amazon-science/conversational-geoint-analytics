/**
 * React context for the PluginRegistry instance.
 */

import { createContext } from "react";
import type { PluginRegistry } from "../registry";

export const PluginRegistryContext =
    createContext<PluginRegistry | null>(null);
