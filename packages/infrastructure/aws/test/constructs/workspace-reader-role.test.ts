/**
 * WorkspaceReaderRole on its own: the construct a local developer stack reuses
 * with its own principal and bucket. The EKS stack tests pin the deployed
 * shape; these pin that nothing in the policy depends on the platform role.
 */

import * as cdk from "aws-cdk-lib";
import * as s3 from "aws-cdk-lib/aws-s3";
import { Template } from "aws-cdk-lib/assertions";
import { WorkspaceReaderRole } from "../../lib/constructs/workspace-reader-role";

const DEV_PRINCIPAL = "arn:aws:iam::123456789012:role/dev-admin";
const DEV_BUCKET = "fangorn-dev-local-someone";

function devTemplate(): Template {
  const stack = new cdk.Stack(new cdk.App(), "DevReader");
  new WorkspaceReaderRole(stack, "Reader", {
    roleName: "fangorn-dev-local-someone-workspace-reader",
    bucket: s3.Bucket.fromBucketName(stack, "Bucket", DEV_BUCKET),
    trustedPrincipalArn: DEV_PRINCIPAL,
    assumedByDescription: "a developer",
  });
  return Template.fromStack(stack);
}

describe("WorkspaceReaderRole", () => {
  test("trusts only the given principal, with the workspace tag conditions", () => {
    const [role] = Object.values(devTemplate().findResources("AWS::IAM::Role"));
    const [statement] = role.Properties.AssumeRolePolicyDocument.Statement;
    expect(statement.Principal).toEqual({ AWS: DEV_PRINCIPAL });
    expect([statement.Action].flat().sort()).toEqual(["sts:AssumeRole", "sts:TagSession"]);
    expect(statement.Condition.Null).toEqual({
      "aws:RequestTag/workspace_id": "false",
      "aws:RequestTag/workspace_ns": "false",
    });
    expect(statement.Condition.StringNotLike).toEqual({
      "aws:RequestTag/workspace_id": "*/*",
      "aws:RequestTag/workspace_ns": "*/*",
    });
    expect(role.Properties.MaxSessionDuration).toBe(3600);
  });

  test("grants read only, on the given bucket's three workspace layouts", () => {
    const policies = Object.values(devTemplate().findResources("AWS::IAM::Policy"));
    const statements = policies.flatMap((p) => p.Properties.PolicyDocument.Statement);
    const actions = statements.flatMap((s) => [s.Action].flat()).sort();
    expect(actions).toEqual(["s3:GetObject", "s3:ListBucket"]);
    const rendered = JSON.stringify(statements);
    expect(rendered).toContain(`${DEV_BUCKET}/xylem/\${aws:PrincipalTag/workspace_id}/*`);
    expect(rendered).toContain(
      `${DEV_BUCKET}/xylem/iceberg/\${aws:PrincipalTag/workspace_ns}/*`
    );
    expect(rendered).toContain(`${DEV_BUCKET}/\${aws:PrincipalTag/workspace_id}/*`);
  });
});
