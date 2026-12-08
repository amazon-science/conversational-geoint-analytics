/**
 * Workspace reader role: S3 read on ONE workspace's data, for a session tagged
 * with that workspace's `workspace_id` / `workspace_ns`, which the grant
 * substitutes into its ARNs.
 *
 * A construct rather than a stack method so the same policy can be built for a
 * different trusted principal and bucket (the platform role on AWS; a
 * developer's own identity and dev bucket locally) without a second copy that
 * could drift. Invariants: both tags required and their values pinned, every
 * prefix ends in `/`, read only (SSE-S3, so no KMS). Rationale:
 * packages/infrastructure/AGENTS.md, Pod Identity section.
 */

import * as cdk from "aws-cdk-lib";
import * as iam from "aws-cdk-lib/aws-iam";
import * as s3 from "aws-cdk-lib/aws-s3";
import { Construct } from "constructs";
import {
  EKS_POD_IDENTITY_SESSION_TAGS,
  WORKSPACE_LAYOUT_PREFIXES,
  WORKSPACE_READER_SESSION_TAGS,
  WORKSPACE_READER_TAG_VALUE_PREFIXES,
} from "../config/constants";

export interface WorkspaceReaderRoleProps {
  /** IAM role name. */
  readonly roleName: string;
  /** The bucket whose workspace layouts the role may read. */
  readonly bucket: s3.IBucket;
  /** ARN of the only principal allowed to assume the role. */
  readonly trustedPrincipalArn: string;
  /** Who assumes the role, for the role description. */
  readonly assumedByDescription: string;
}

export class WorkspaceReaderRole extends Construct {
  public readonly role: iam.Role;

  constructor(scope: Construct, id: string, props: WorkspaceReaderRoleProps) {
    super(scope, id);

    const { workspaceId, workspaceNamespace } = WORKSPACE_READER_SESSION_TAGS;
    const tagKeys = [workspaceId, workspaceNamespace];
    const valuePrefixes = {
      [workspaceId]: WORKSPACE_READER_TAG_VALUE_PREFIXES.workspaceId,
      [workspaceNamespace]: WORKSPACE_READER_TAG_VALUE_PREFIXES.workspaceNamespace,
    };
    const requestTag = (key: string) => `aws:RequestTag/${key}`;
    // IAM policy variables, resolved per session from the tags above.
    const ws = `\${aws:PrincipalTag/${workspaceId}}`;
    const wsNs = `\${aws:PrincipalTag/${workspaceNamespace}}`;
    // The three per-workspace layouts, each ending in "/" so `ws-a` cannot
    // match `ws-ab`.
    const prefixes = [
      `${WORKSPACE_LAYOUT_PREFIXES.data}/${ws}/`,
      `${WORKSPACE_LAYOUT_PREFIXES.iceberg}/${wsNs}/`,
      `${ws}/`,
    ];

    this.role = new iam.Role(this, "Role", {
      roleName: props.roleName,
      description: `Workspace-scoped S3 read, assumed by ${props.assumedByDescription}`,
      maxSessionDuration: cdk.Duration.hours(1),
      assumedBy: new iam.ArnPrincipal(props.trustedPrincipalArn)
        .withConditions({
          // Inherited Pod Identity tags are transitive and may count in
          // aws:TagKeys; the Null checks below still demand both workspace tags.
          "ForAllValues:StringEquals": {
            "aws:TagKeys": [...tagKeys, ...EKS_POD_IDENTITY_SESSION_TAGS],
          },
          Null: Object.fromEntries(tagKeys.map((key) => [requestTag(key), "false"])),
          // The grant substitutes the values into its ARNs, so pin their shape:
          // `xylem` or `iceberg` as a workspace_id would cover every workspace.
          StringLike: Object.fromEntries(
            Object.entries(valuePrefixes).map(([key, prefix]) => [
              requestTag(key),
              `${prefix}?*`,
            ])
          ),
          // No `/`, the one tag-value character that can reach past a prefix.
          StringNotLike: Object.fromEntries(tagKeys.map((key) => [requestTag(key), "*/*"])),
        })
        .withSessionTags(),
    });

    this.role.addToPrincipalPolicy(
      new iam.PolicyStatement({
        sid: "WorkspaceObjectRead",
        effect: iam.Effect.ALLOW,
        actions: ["s3:GetObject"],
        resources: prefixes.map((prefix) => props.bucket.arnForObjects(`${prefix}*`)),
      })
    );
    this.role.addToPrincipalPolicy(
      new iam.PolicyStatement({
        sid: "WorkspacePrefixList",
        effect: iam.Effect.ALLOW,
        actions: ["s3:ListBucket"],
        resources: [props.bucket.bucketArn],
        conditions: {
          StringLike: { "s3:prefix": prefixes.map((prefix) => `${prefix}*`) },
        },
      })
    );
  }
}
