/**
 * React context for the FangornClient instance.
 *
 * The FangornProvider sets this; hooks like useFangorn() consume it.
 */

import { createContext } from "react";
import type { FangornClient } from "@fangorn/core";

export const FangornContext = createContext<FangornClient | null>(null);
