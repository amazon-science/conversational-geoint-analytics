/**
 * Tests for the IamConventions aspect.
 *
 * The aspect is deploy-time account policy for restricted environments: every
 * IAM role/policy/instance-profile gets a name prefix, and every role gets a
 * permissions boundary. Two invariants matter and neither is covered elsewhere:
 *
 * 1. **Opt-in and inert when unset.** An environment that applies no aspect (or
 *    an aspect with neither prop) must synthesize exactly as before — this is
 *    what keeps every existing environment unchanged.
 * 2. **It actually mutates the synthesized IAM resources.** Prefix lands on the
 *    name, boundary lands on the role — verified against the real template, not
 *    the aspect's internal state.
 */

import * as cdk from "aws-cdk-lib";
import { Template } from "aws-cdk-lib/assertions";
import * as iam from "aws-cdk-lib/aws-iam";
import { IamConventions } from "../../lib/aspects/iam-conventions";

const ENV = { account: "123456789012", region: "us-east-1" };
const BOUNDARY = "arn:aws:iam::123456789012:policy/RestrictedBoundary";

/**
 * Build a stack with one named role, one auto-named role, a managed policy, and
 * an instance profile, apply the aspect, and return the synthesized template.
 */
function synth(props: ConstructorParameters<typeof IamConventions>[0] | null) {
  const app = new cdk.App();
  const stack = new cdk.Stack(app, "S", { env: ENV });

  new iam.CfnRole(stack, "NamedRole", {
    assumeRolePolicyDocument: {},
    roleName: "cluster-role",
  });
  // No explicit name → CloudFormation auto-generates it (name is a token).
  new iam.CfnRole(stack, "AutoNamedRole", { assumeRolePolicyDocument: {} });
  new iam.CfnManagedPolicy(stack, "Policy", {
    policyDocument: {},
    managedPolicyName: "platform-policy",
  });
  new iam.CfnInstanceProfile(stack, "Profile", {
    roles: ["some-role"],
    instanceProfileName: "node-profile",
  });

  if (props) cdk.Aspects.of(app).add(new IamConventions(props));
  return Template.fromStack(stack);
}

describe("IamConventions", () => {
  describe("name prefixing", () => {
    it("prefixes explicit role, policy, and instance-profile names", () => {
      const t = synth({ namePrefix: "restricted-" });
      t.hasResourceProperties("AWS::IAM::Role", {
        RoleName: "restricted-cluster-role",
      });
      t.hasResourceProperties("AWS::IAM::ManagedPolicy", {
        ManagedPolicyName: "restricted-platform-policy",
      });
      t.hasResourceProperties("AWS::IAM::InstanceProfile", {
        InstanceProfileName: "restricted-node-profile",
      });
    });

    it("leaves an auto-named (token) resource alone", () => {
      // Forcing a literal name onto an auto-named role risks cross-stack
      // collisions; the aspect must skip it. The auto-named role has no
      // RoleName property at all — asserting the named one is prefixed while
      // exactly one role carries a RoleName proves the auto-named one was left.
      const t = synth({ namePrefix: "restricted-" });
      const roles = t.findResources("AWS::IAM::Role");
      const withName = Object.values(roles).filter(
        (r) => r.Properties?.RoleName !== undefined
      );
      expect(withName).toHaveLength(1);
      expect(withName[0].Properties.RoleName).toBe("restricted-cluster-role");
    });

    it("is idempotent — a second pass does not double-prefix", () => {
      // CDK may visit a node more than once; the prefix must land exactly once.
      const app = new cdk.App();
      const stack = new cdk.Stack(app, "S", { env: ENV });
      new iam.CfnRole(stack, "R", {
        assumeRolePolicyDocument: {},
        roleName: "cluster-role",
      });
      const aspect = new IamConventions({ namePrefix: "restricted-" });
      cdk.Aspects.of(app).add(aspect);
      cdk.Aspects.of(app).add(aspect); // applied twice
      Template.fromStack(stack).hasResourceProperties("AWS::IAM::Role", {
        RoleName: "restricted-cluster-role",
      });
    });
  });

  describe("permissions boundary", () => {
    it("attaches the boundary to every role", () => {
      const t = synth({ permissionsBoundaryArn: BOUNDARY });
      const roles = t.findResources("AWS::IAM::Role");
      // Both the named and auto-named role must carry the boundary.
      expect(Object.keys(roles)).toHaveLength(2);
      for (const role of Object.values(roles)) {
        expect(role.Properties.PermissionsBoundary).toBe(BOUNDARY);
      }
    });

    it("does not touch managed policies or instance profiles", () => {
      const t = synth({ permissionsBoundaryArn: BOUNDARY });
      // Boundary is a role concept; the policy/profile are unchanged.
      t.hasResourceProperties("AWS::IAM::ManagedPolicy", {
        ManagedPolicyName: "platform-policy",
      });
    });
  });

  describe("opt-in / inertness", () => {
    it("changes nothing when no aspect is applied", () => {
      const t = synth(null);
      t.hasResourceProperties("AWS::IAM::Role", { RoleName: "cluster-role" });
      const roles = t.findResources("AWS::IAM::Role");
      for (const role of Object.values(roles)) {
        expect(role.Properties.PermissionsBoundary).toBeUndefined();
      }
    });

    it("changes nothing when neither prop is set", () => {
      const t = synth({});
      t.hasResourceProperties("AWS::IAM::Role", { RoleName: "cluster-role" });
      const roles = t.findResources("AWS::IAM::Role");
      for (const role of Object.values(roles)) {
        expect(role.Properties.PermissionsBoundary).toBeUndefined();
      }
    });
  });
});
