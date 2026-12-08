/**
 * IAM-conventions aspect — enforce a name prefix and a permissions boundary on
 * every IAM role, managed policy, and instance profile in a stack tree.
 *
 * Restricted environments commonly require that:
 *   - every IAM principal a workload creates carries an account-standard name
 *     prefix, so a human (or an SCP) can tell platform-created roles apart from
 *     everything else; and
 *   - every role is created with a permissions boundary attached, capping what
 *     the role can ever be granted regardless of its own policies.
 *
 * Both are deploy-time account policy, not application logic, so they belong in
 * an aspect that sweeps the synthesized tree rather than in each stack. The
 * aspect is applied from `bin/app.ts` only when the deployment config asks for
 * it — an environment that sets neither is untouched, so existing environments
 * synthesize byte-for-byte as before.
 *
 * ## Why L1 (Cfn*) and not the L2 grant API
 *
 * We mutate the `Cfn*` resources directly (`roleName`, `permissionsBoundary`)
 * because an aspect visits every construct in the tree — including roles created
 * inside third-party constructs we do not own — and the L1 is the one surface
 * they all share. Setting `roleName` on an L2 we constructed and on a CfnRole an
 * upstream construct created would otherwise need two code paths.
 */

import { CfnResource, IAspect, Token } from "aws-cdk-lib";
import * as iam from "aws-cdk-lib/aws-iam";
import { IConstruct } from "constructs";

export interface IamConventionsProps {
  /**
   * Prefix prepended to the name of every IAM role / managed policy / instance
   * profile that has an explicit name. A resource whose name is a CDK token
   * (i.e. CloudFormation will auto-generate it) is left alone — there is no
   * literal to prefix, and forcing a name on an auto-named resource risks
   * collisions. Omit to skip name prefixing entirely.
   */
  readonly namePrefix?: string;
  /**
   * ARN of the permissions boundary policy to attach to every IAM role. Omit to
   * skip boundary attachment. An explicit ARN is required rather than a derived
   * one because the boundary policy is created and governed outside this
   * deployment (that is the point of a boundary).
   */
  readonly permissionsBoundaryArn?: string;
}

export class IamConventions implements IAspect {
  constructor(private readonly props: IamConventionsProps) {}

  visit(node: IConstruct): void {
    if (node instanceof iam.CfnRole) {
      this.prefixName(node, "roleName");
      this.attachBoundary(node);
      return;
    }
    if (node instanceof iam.CfnManagedPolicy) {
      this.prefixName(node, "managedPolicyName");
      return;
    }
    if (node instanceof iam.CfnInstanceProfile) {
      this.prefixName(node, "instanceProfileName");
    }
  }

  /**
   * Prefix an explicit resource name, once. A token-valued or already-prefixed
   * name is left as-is: there is nothing to prefix in the former, and the aspect
   * must be idempotent (CDK may visit a node more than once) in the latter.
   */
  private prefixName(
    resource: CfnResource,
    property: "roleName" | "managedPolicyName" | "instanceProfileName"
  ): void {
    const prefix = this.props.namePrefix;
    if (!prefix) return;

    const current = (resource as unknown as Record<string, unknown>)[property];
    if (typeof current !== "string") return; // unset or token → nothing to prefix
    if (Token.isUnresolved(current)) return;
    if (current.startsWith(prefix)) return;

    (resource as unknown as Record<string, unknown>)[property] =
      `${prefix}${current}`;
  }

  /**
   * Attach the permissions boundary to a role, unless one is already set (never
   * override an intentional per-role boundary).
   */
  private attachBoundary(role: iam.CfnRole): void {
    const arn = this.props.permissionsBoundaryArn;
    if (!arn) return;
    if (role.permissionsBoundary) return;
    role.permissionsBoundary = arn;
  }
}
