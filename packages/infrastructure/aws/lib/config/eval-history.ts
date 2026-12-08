/**
 * Eval-history bucket: which environments have it, and its name and ARN.
 *
 * The Storage stack creates the bucket; the EKS stack grants access to it by
 * name rather than importing it, so both share this rule.
 */

import { resourceName, S3_BUCKETS } from "./constants";
import type { EnvironmentConfig } from "./environments";

/**
 * Whether this environment gets the eval-history bucket.
 *
 * Only the long-lived tiers (integ, prod) run the scheduled eval sweep. Review
 * and dev environments are torn down and recreated, and the bucket is retained
 * on stack deletion, so creating one there would orphan a bucket per teardown.
 */
export function hasEvalHistoryBucket(envConfig: EnvironmentConfig): boolean {
  return envConfig.tier === "integ" || envConfig.tier === "prod";
}

/** The eval-history bucket's name, `fangorn-<env>-eval-history`. */
export function evalHistoryBucketName(envConfig: EnvironmentConfig): string {
  return resourceName(envConfig.name, S3_BUCKETS.evalHistory);
}

/** The eval-history bucket's ARN in the given partition. */
export function evalHistoryBucketArn(
  envConfig: EnvironmentConfig,
  partition: string
): string {
  return `arn:${partition}:s3:::${evalHistoryBucketName(envConfig)}`;
}
