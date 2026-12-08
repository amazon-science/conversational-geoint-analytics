/**
 * useFangorn — access the FangornClient instance from context.
 */

import { useContext } from "react";
import type { FangornClient } from "@fangorn/core";
import { FangornContext } from "../context";

/**
 * Returns the FangornClient provided by FangornProvider.
 *
 * Throws if used outside of a FangornProvider.
 */
export function useFangorn(): FangornClient {
    const client = useContext(FangornContext);
    if (!client) {
        throw new Error(
            "useFangorn() must be used within a <FangornProvider>",
        );
    }
    return client;
}
