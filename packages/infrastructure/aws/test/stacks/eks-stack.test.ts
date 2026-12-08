/**
 * Tests for EksStack with cdk-nag security compliance.
 *
 * Tests the L1-only EKS stack with Auto Mode configuration.
 */

import * as cdk from "aws-cdk-lib";
import * as cognito from "aws-cdk-lib/aws-cognito";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as kms from "aws-cdk-lib/aws-kms";
import * as rds from "aws-cdk-lib/aws-rds";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as secretsmanager from "aws-cdk-lib/aws-secretsmanager";
import { Annotations, Match, Template } from "aws-cdk-lib/assertions";
import {
  AwsSolutionsChecks,
  NagSuppressions,
  NIST80053R5Checks,
} from "cdk-nag";
import { IamConventions } from "../../lib/aspects/iam-conventions";
import { EksStack } from "../../lib/stacks/eks-stack";
import { EnvironmentConfig } from "../../lib/config/environments";
import {
  DB_PROXY_SERVICE_USERS,
  K8S_NAMESPACE,
  K8S_OBSERVABILITY_NAMESPACE,
  SERVICE_ACCOUNTS,
  SSM_PATHS,
} from "../../lib/config/constants";
import { makeEnvConfig } from "../support/env-config";

/**
 * Return the JSON of the BedrockInvokeModel statement's `Resource` array.
 *
 * The Bedrock ARNs are Fn::Join expressions around the AWS::Partition (and, for
 * single-region, AWS::Region) pseudo-params, so the region field survives as a
 * literal fragment in the join array — which is what the region-scope tests
 * assert on.
 */
function bedrockResourceJson(template: Template): string {
  return statementResourceJson(template, "BedrockInvokeModel");
}

/** Return the JSON of the `Resource` of the IAM statement with the given Sid. */
function statementResourceJson(template: Template, sid: string): string {
  const policies = template.findResources("AWS::IAM::Policy");
  for (const policy of Object.values(policies)) {
    const statements = (
      policy.Properties as { PolicyDocument: { Statement: { Sid?: string; Resource?: unknown }[] } }
    ).PolicyDocument.Statement;
    const statement = statements.find((s) => s.Sid === sid);
    if (statement) return JSON.stringify(statement.Resource);
  }
  throw new Error(`No ${sid} statement found in any IAM policy`);
}

describe("EksStack", () => {
  let app: cdk.App;
  let depsStack: cdk.Stack;
  let stack: EksStack;
  let vpc: ec2.Vpc;
  let dbSecurityGroup: ec2.SecurityGroup;
  let dbCluster: rds.IDatabaseCluster;
  let dataBucket: s3.Bucket;
  let envConfig: EnvironmentConfig;

  beforeEach(() => {
    app = new cdk.App();
    envConfig = makeEnvConfig({ name: "test" });

    // Create all dependencies in the same stack to avoid cyclic references
    depsStack = new cdk.Stack(app, "DepsStack", {
      env: { account: envConfig.account, region: envConfig.region },
    });

    vpc = new ec2.Vpc(depsStack, "TestVpc", {
      maxAzs: 3,
      subnetConfiguration: [
        { name: "public", subnetType: ec2.SubnetType.PUBLIC, cidrMask: 24 },
        {
          name: "private",
          subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS,
          cidrMask: 20,
        },
      ],
    });

    dbSecurityGroup = new ec2.SecurityGroup(depsStack, "DbSg", {
      vpc,
      description: "Test DB security group",
    });

    // Imported, not created: the stack only ever reads the cluster's resource
    // id to scope a grant, and a real cluster here would add resources (and
    // cdk-nag findings) that belong to DatabaseStack's own suite. A literal
    // resource id also makes the granted dbuser ARN assertable exactly.
    dbCluster = rds.DatabaseCluster.fromDatabaseClusterAttributes(
      depsStack,
      "DbCluster",
      {
        clusterIdentifier: "fangorn-test-db",
        clusterResourceIdentifier: "cluster-TESTRESOURCEID",
      }
    );

    dataBucket = new s3.Bucket(depsStack, "DataBucket", {
      bucketName: "test-data-bucket",
    });

    const tokenEncryptionKey = new kms.Key(depsStack, "TokenKey", {
      description: "Test token encryption key",
      enableKeyRotation: true,
    });

    const userPool = cognito.UserPool.fromUserPoolId(
      depsStack, "UserPool", "us-east-1_TESTPOOL"
    );

    stack = new EksStack(depsStack, "TestEksStack", {
      env: { account: envConfig.account, region: envConfig.region },
      envConfig,
      vpc,
      dbSecurityGroup,
      dbCluster,
      dataBucket,
      tokenEncryptionKey,
      userPool,
    });
  });

  describe("EKS cluster configuration", () => {
    test("creates EKS cluster with correct name", () => {
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::EKS::Cluster", {
        Name: "fangorn-test",
      });
    });

    test("uses Kubernetes 1.36", () => {
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::EKS::Cluster", {
        Version: "1.36",
      });
    });

    test("enables all cluster logging", () => {
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::EKS::Cluster", {
        Logging: {
          ClusterLogging: {
            EnabledTypes: Match.arrayWith([
              { Type: "api" },
              { Type: "audit" },
              { Type: "authenticator" },
              { Type: "controllerManager" },
              { Type: "scheduler" },
            ]),
          },
        },
      });
    });

    test("configures endpoint access", () => {
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::EKS::Cluster", {
        ResourcesVpcConfig: {
          EndpointPrivateAccess: true,
          EndpointPublicAccess: true,
        },
      });
    });

    test("keeps the API endpoint PRIVATE when publicApiEndpoint is false", () => {
      // The constrained/locked-down posture: no public control-plane endpoint.
      // Self-contained so it doesn't depend on beforeEach-scoped fixtures.
      const cfg = makeEnvConfig({ name: "test", publicApiEndpoint: false });
      const a = new cdk.App();
      const deps = new cdk.Stack(a, "Deps", {
        env: { account: cfg.account, region: cfg.region },
      });
      const v = new ec2.Vpc(deps, "V");
      const sg = new ec2.SecurityGroup(deps, "Sg", { vpc: v });
      const bucket = new s3.Bucket(deps, "Bkt");
      const key = new kms.Key(deps, "Key");
      const s = new EksStack(deps, "PrivateApiEks", {
        env: { account: cfg.account, region: cfg.region },
        envConfig: cfg,
        vpc: v,
        dbSecurityGroup: sg,
        dbCluster: rds.DatabaseCluster.fromDatabaseClusterAttributes(deps, "Cluster", {
          clusterIdentifier: "fangorn-test-db",
        }),
        dataBucket: bucket,
        tokenEncryptionKey: key,
      });
      Template.fromStack(s).hasResourceProperties("AWS::EKS::Cluster", {
        ResourcesVpcConfig: {
          EndpointPrivateAccess: true,
          EndpointPublicAccess: false,
        },
      });
    });

    test("enables Auto Mode compute config", () => {
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::EKS::Cluster", {
        ComputeConfig: {
          Enabled: true,
          NodePools: ["general-purpose", "system"],
        },
      });
    });

    test("enables block storage in Auto Mode", () => {
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::EKS::Cluster", {
        StorageConfig: {
          BlockStorage: { Enabled: true },
        },
      });
    });

    test("enables elastic load balancing in Auto Mode", () => {
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::EKS::Cluster", {
        KubernetesNetworkConfig: {
          ElasticLoadBalancing: { Enabled: true },
        },
      });
    });

    test("uses API authentication mode", () => {
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::EKS::Cluster", {
        AccessConfig: {
          AuthenticationMode: "API",
        },
      });
    });
  });

  describe("access entries", () => {
    test("creates Admin access entry with cluster admin policy", () => {
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::EKS::AccessEntry", {
        PrincipalArn: Match.anyValue(),
        AccessPolicies: [
          {
            AccessScope: { Type: "cluster" },
            PolicyArn: Match.anyValue(),
          },
        ],
      });

      // Verify the ARN references are correct by checking the synthesized JSON
      const accessEntries = template.findResources("AWS::EKS::AccessEntry");
      const entry = Object.values(accessEntries)[0];
      const principalArn = JSON.stringify(entry.Properties.PrincipalArn);
      const policyArn = JSON.stringify(entry.Properties.AccessPolicies[0].PolicyArn);
      expect(principalArn).toContain("role/Admin");
      expect(policyArn).toContain("AmazonEKSClusterAdminPolicy");
    });

    test("defaults to exactly one admin entry (role/Admin)", () => {
      // Pins today's behavior: making the role configurable must not silently
      // add or drop entries for an environment that never sets it.
      const entries = Template.fromStack(stack).findResources(
        "AWS::EKS::AccessEntry"
      );
      const adminEntries = Object.entries(entries).filter(([id]) =>
        id.startsWith("AdminAccessEntry")
      );
      expect(adminEntries).toHaveLength(1);
      expect(JSON.stringify(adminEntries[0][1].Properties.PrincipalArn)).toContain(
        "role/Admin"
      );
    });

    /** Re-synth the EKS stack with a different clusterAdminRoles list. */
    const adminArnsFor = (roles: readonly string[]): string[] => {
      const localApp = new cdk.App();
      const localEnv = makeEnvConfig({ name: "test", clusterAdminRoles: roles });
      const deps = new cdk.Stack(localApp, "Deps", {
        env: { account: localEnv.account, region: localEnv.region },
      });
      const localVpc = new ec2.Vpc(deps, "Vpc", { maxAzs: 2 });
      const localStack = new EksStack(deps, "Eks", {
        env: { account: localEnv.account, region: localEnv.region },
        envConfig: localEnv,
        vpc: localVpc,
        dbSecurityGroup: new ec2.SecurityGroup(deps, "Sg", { vpc: localVpc }),
        dbCluster: rds.DatabaseCluster.fromDatabaseClusterAttributes(
          deps,
          "Cluster",
          { clusterIdentifier: "fangorn-test-db" }
        ),
        dataBucket: new s3.Bucket(deps, "Bucket"),
        tokenEncryptionKey: new kms.Key(deps, "Key"),
      });
      const entries = Template.fromStack(localStack).findResources(
        "AWS::EKS::AccessEntry"
      );
      return Object.entries(entries)
        .filter(([id]) => id.startsWith("AdminAccessEntry"))
        .map(([, r]) => JSON.stringify(r.Properties.PrincipalArn));
    };

    test("grants cluster-admin to every configured role", () => {
      // The admin principal is not called `Admin` in every account — an
      // EC2 builder assumes e.g. `Admin_EC2`, and while the name
      // was hardcoded that host could not reach the cluster it had deployed.
      const arns = adminArnsFor(["Admin", "Admin_EC2"]);
      expect(arns).toHaveLength(2);
      expect(arns.some((a) => a.includes("role/Admin_EC2"))).toBe(true);
      expect(arns.some((a) => /role\/Admin[^_]/.test(a))).toBe(true);
    });

    test("accepts a full ARN verbatim (cross-account principal)", () => {
      const arns = adminArnsFor(["arn:aws:iam::999988887777:role/Elsewhere"]);
      expect(arns).toHaveLength(1);
      expect(arns[0]).toContain("arn:aws:iam::999988887777:role/Elsewhere");
    });
  });

  describe("Pod Identity roles", () => {
    test("creates platform Pod Identity role", () => {
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::IAM::Role", {
        RoleName: Match.stringLikeRegexp(".*platform.*"),
        AssumeRolePolicyDocument: {
          Statement: Match.arrayWith([
            Match.objectLike({
              Action: "sts:AssumeRole",
              Principal: { Service: "pods.eks.amazonaws.com" },
            }),
            Match.objectLike({
              Action: "sts:TagSession",
              Principal: { Service: "pods.eks.amazonaws.com" },
            }),
          ]),
        },
      });
    });

    test("creates Pod Identity associations for all roles", () => {
      const template = Template.fromStack(stack);
      const associations = template.findResources(
        "AWS::EKS::PodIdentityAssociation"
      );
      // 9 associations: platform (2 namespaces), the dedicated entmoot-worker
      // and script-scheduler accounts, predictor, eso, dns, observability and
      // fluent-bit. No
      // Flux association — Flux is not deployed (mainline removed the dead
      // GitOps config; deploys are imperative helm). db-init is associated only
      // under IAM database auth, and with its own role (see below).
      expect(Object.keys(associations)).toHaveLength(9);

      // Verify security-sensitive mappings: predictor (scoped role) and platform (dual-namespace)
      template.hasResourceProperties("AWS::EKS::PodIdentityAssociation", {
        Namespace: "fangorn-mlops",
        ServiceAccount: "fangorn-predictor",
      });
      template.hasResourceProperties("AWS::EKS::PodIdentityAssociation", {
        Namespace: "fangorn-platform",
        ServiceAccount: "fangorn-platform",
      });
      template.hasResourceProperties("AWS::EKS::PodIdentityAssociation", {
        Namespace: "fangorn-mlops",
        ServiceAccount: "fangorn-platform",
      });

      // The worker and scheduler run on DEDICATED accounts (Warden scopes on the
      // TokenReview subject), and an association is per (namespace, service
      // account) — so without their own entries those pods get NO credentials.
      // The scheduler reads Postgres for scheduled-script discovery, and under
      // IAM database auth every tick then dies on NoCredentialsError while
      // schedule creation and manual execution keep passing.
      for (const account of [
        SERVICE_ACCOUNTS.entmootWorker,
        SERVICE_ACCOUNTS.scriptScheduler,
      ]) {
        template.hasResourceProperties("AWS::EKS::PodIdentityAssociation", {
          Namespace: K8S_NAMESPACE,
          ServiceAccount: account,
        });
      }
    });

    test("Fluent Bit's own service account gets the observability role", () => {
      // The Fluent Operator runs the FluentBit CR's DaemonSet under a service
      // account named after the CR and owns it (deleting the CR deletes it), so
      // the CR cannot run under the shared fangorn-observability account the
      // ADOT collector uses: it gets one of its own, with its own association
      // to the same role (CloudWatch Logs).
      const template = Template.fromStack(stack);
      const associations = Object.values(
        template.findResources("AWS::EKS::PodIdentityAssociation")
      ).map((a) => a.Properties);
      const roleOf = (account: string) =>
        associations.filter(
          (p) =>
            p.Namespace === K8S_OBSERVABILITY_NAMESPACE &&
            p.ServiceAccount === account
        );
      expect(SERVICE_ACCOUNTS.fluentBit).toBe("fangorn-fluent-bit");
      expect(SERVICE_ACCOUNTS.fluentBit).not.toBe(SERVICE_ACCOUNTS.observability);
      const fluentBit = roleOf(SERVICE_ACCOUNTS.fluentBit);
      const observability = roleOf(SERVICE_ACCOUNTS.observability);
      expect(fluentBit).toHaveLength(1);
      expect(observability).toHaveLength(1);
      expect(fluentBit[0].RoleArn).toEqual(observability[0].RoleArn);
    });

    test("platform role administers only this environment's user pool", () => {
      // Two review slots share each account-region; a userpool/* grant would let
      // one slot's pods manage the other's users.
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::IAM::Policy", {
        PolicyDocument: {
          Statement: Match.arrayWith([
            Match.objectLike({
              Sid: "CognitoAdminAccess",
              Effect: "Allow",
              Action: Match.arrayWith([
                "cognito-idp:AdminCreateUser",
                "cognito-idp:AdminDeleteUser",
                "cognito-idp:AdminGetUser",
              ]),
            }),
          ]),
        },
      });
      const resource = statementResourceJson(template, "CognitoAdminAccess");
      expect(resource).toContain(":userpool/us-east-1_TESTPOOL");
      expect(resource).not.toContain("userpool/*");
    });

    test("observability role writes metrics only to this environment's namespace", () => {
      // The collector writes Fangorn/<env> (helm/tests/test_observability_env_scope.py);
      // if the two sides drift, PutMetricData is denied and metrics vanish silently.
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::IAM::Policy", {
        PolicyDocument: {
          Statement: Match.arrayWith([
            Match.objectLike({
              Sid: "CloudWatchMetrics",
              Condition: {
                StringEquals: { "cloudwatch:namespace": `Fangorn/${envConfig.name}` },
              },
            }),
          ]),
        },
      });
    });

    test("platform role gets no Cognito access without a user pool", () => {
      const deps = new cdk.Stack(new cdk.App(), "Deps", {
        env: { account: envConfig.account, region: envConfig.region },
      });
      const v = new ec2.Vpc(deps, "Vpc");
      const keycloakStack = new EksStack(deps, "KeycloakEks", {
        env: { account: envConfig.account, region: envConfig.region },
        envConfig,
        vpc: v,
        dbSecurityGroup: new ec2.SecurityGroup(deps, "Sg", { vpc: v }),
        dbCluster: rds.DatabaseCluster.fromDatabaseClusterAttributes(deps, "Cluster", {
          clusterIdentifier: "fangorn-test-db",
        }),
        dataBucket: new s3.Bucket(deps, "Bucket"),
        tokenEncryptionKey: new kms.Key(deps, "Key"),
      });
      const policies = Template.fromStack(keycloakStack).findResources("AWS::IAM::Policy");
      expect(JSON.stringify(policies)).not.toContain("cognito-idp:");
    });

    test("Entmoot has Bedrock invoke permissions", () => {
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::IAM::Policy", {
        PolicyDocument: {
          Statement: Match.arrayWith([
            Match.objectLike({
              Sid: "BedrockInvokeModel",
              Effect: "Allow",
              Action: Match.arrayWith([
                "bedrock:InvokeModel",
                "bedrock:InvokeModelWithResponseStream",
              ]),
            }),
          ]),
        },
      });
    });

    test("Entmoot has Bedrock model-discovery permissions", () => {
      // Discovery's list/describe calls populate the catalog that policy
      // routing gates on; without them a fresh environment invokes Bedrock but
      // never promotes a selectable model. The list/get control-plane actions
      // are not resource-scopable, so this statement is on `*`.
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::IAM::Policy", {
        PolicyDocument: {
          Statement: Match.arrayWith([
            Match.objectLike({
              Sid: "BedrockModelDiscovery",
              Effect: "Allow",
              Action: Match.arrayWith([
                "bedrock:ListFoundationModels",
                "bedrock:GetFoundationModelAvailability",
                "bedrock:ListInferenceProfiles",
              ]),
              Resource: "*",
            }),
          ]),
        },
      });
    });

    test("Entmoot has Bedrock Mantle permissions", () => {
      // Mantle is a distinct IAM service (bedrock-mantle) with project-scoped
      // actions; discovery + probe/runtime both need it. Service-scoped grant.
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::IAM::Policy", {
        PolicyDocument: {
          Statement: Match.arrayWith([
            Match.objectLike({
              Sid: "BedrockMantleAccess",
              Effect: "Allow",
              Action: "bedrock-mantle:*",
            }),
          ]),
        },
      });
    });

    test("Roots Location has Amazon Location Service permissions", () => {
      // The platform role enumerates one statement per AWS service the roots
      // fleet reaches, with no catch-all — so a connector whose statement is
      // missing fails only at tool-call time, as an access-denied the tool
      // layer reports as an unavailable capability. Pin each grant.
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::IAM::Policy", {
        PolicyDocument: {
          Statement: Match.arrayWith([
            Match.objectLike({
              Sid: "LocationServiceAccess",
              Effect: "Allow",
              Action: Match.arrayWith(["geo-places:*", "geo-routes:*"]),
            }),
          ]),
        },
      });
    });

    test("Roots Text Analysis has Textract permissions", () => {
      // roots-text-documents ships enabled (components.yaml gives it no
      // `enabled` key, which componentEnabled reads as on), so it renders in
      // every environment. Without this grant the pod comes up healthy, /mcp
      // answers, canary and discovery pass, and every tool call returns
      // AccessDeniedException — the connector is dead on arrival while every
      // gate stays green. Textract has no resource-level permissions for
      // these actions, hence `*`.
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::IAM::Policy", {
        PolicyDocument: {
          Statement: Match.arrayWith([
            Match.objectLike({
              Sid: "TextractDocumentAnalysis",
              Effect: "Allow",
              Action: Match.arrayWith([
                "textract:AnalyzeDocument",
                "textract:StartDocumentAnalysis",
                "textract:GetDocumentAnalysis",
              ]),
              Resource: "*",
            }),
          ]),
        },
      });
    });

    test("Bedrock grant spans all regions by default (cross-region profiles)", () => {
      // all-regions (the default) bakes a literal `*` into the region field of
      // the resource ARNs so cross-region inference profiles resolve. The ARN is
      // an Fn::Join around the AWS::Partition pseudo-param, so the `*` region
      // survives as a literal fragment and no AWS::Region Ref appears.
      const arns = bedrockResourceJson(Template.fromStack(stack));
      expect(arns).toContain(":bedrock:*::foundation-model/*");
      expect(arns).toContain(":bedrock:*:*:inference-profile/*");
      expect(arns).not.toContain("AWS::Region");
    });

    test("bedrockRegionScope single-region scopes the grant to this region", () => {
      // Locked-down posture: the region field of the Bedrock resource ARNs is
      // the AWS::Region pseudo-param (this environment's region at deploy time),
      // so the grant cannot reach Bedrock elsewhere. cdk.Aws.REGION resolves to
      // a {Ref: AWS::Region}, splitting the Fn::Join around it — so the literal
      // `*`-region fragment is gone and an AWS::Region Ref is present.
      const singleRegionDeps = new cdk.Stack(app, "SingleRegionDeps", {
        env: { account: envConfig.account, region: envConfig.region },
      });
      const srKey = new kms.Key(singleRegionDeps, "SrKey", {
        enableKeyRotation: true,
      });
      const singleRegionStack = new EksStack(singleRegionDeps, "SrEks", {
        env: { account: envConfig.account, region: envConfig.region },
        envConfig: { ...envConfig, bedrockRegionScope: "single-region" },
        vpc,
        dbSecurityGroup,
        dbCluster,
        dataBucket,
        tokenEncryptionKey: srKey,
      });

      const arns = bedrockResourceJson(Template.fromStack(singleRegionStack));
      expect(arns).toContain("AWS::Region");
      expect(arns).not.toContain(":bedrock:*::foundation-model/*");
    });

    test("platform role has NO rds-db:connect when IAM auth is off", () => {
      // Base stack: dbIamAuth false and no dbProxy → no connect grant at all.
      const template = Template.fromStack(stack);
      const policies = template.findResources("AWS::IAM::Policy");
      const hasRdsConnect = JSON.stringify(policies).includes("rds-db:connect");
      expect(hasRdsConnect).toBe(false);
    });

    /**
     * Synthesize an IAM-database-auth EksStack with a real proxy and an
     * imported cluster, so grantConnect resolves to concrete dbuser ARNs on
     * both (the proxy's prx-* id, the cluster's resource id).
     */
    const buildIamAuthStack = (id: string) => {
      const iamApp = new cdk.App();
      const iamDeps = new cdk.Stack(iamApp, `${id}Deps`, {
        env: { account: envConfig.account, region: envConfig.region },
      });
      const iamVpc = new ec2.Vpc(iamDeps, "V", { maxAzs: 2 });
      const iamSecret = new secretsmanager.Secret(iamDeps, "S", {
        secretName: "iam-db-secret",
      });
      const iamDbSg = new ec2.SecurityGroup(iamDeps, "Sg", { vpc: iamVpc });
      const iamCluster = rds.DatabaseCluster.fromDatabaseClusterAttributes(
        iamDeps,
        "Cluster",
        {
          clusterIdentifier: "fangorn-integ-db",
          clusterResourceIdentifier: "cluster-TESTRESOURCEID",
          // An import carries no engine, port or security group, and binding a
          // proxy to it needs all three.
          engine: rds.DatabaseClusterEngine.auroraPostgres({
            version: rds.AuroraPostgresEngineVersion.VER_17_7,
          }),
          port: 5432,
          securityGroups: [iamDbSg],
        }
      );
      const iamProxy = new rds.DatabaseProxy(iamDeps, "Proxy", {
        proxyTarget: rds.ProxyTarget.fromCluster(iamCluster),
        secrets: [iamSecret],
        vpc: iamVpc,
      });
      const iamStack = new EksStack(iamDeps, id, {
        env: { account: envConfig.account, region: envConfig.region },
        envConfig: { ...envConfig, name: "integ", tier: "integ", dbIamAuth: true },
        vpc: iamVpc,
        dbSecurityGroup: iamDbSg,
        dbCluster: iamCluster,
        dbProxy: iamProxy,
        dataBucket: new s3.Bucket(iamDeps, "B"),
        tokenEncryptionKey: new kms.Key(iamDeps, "K", { enableKeyRotation: true }),
      });
      return {
        template: Template.fromStack(iamStack),
        depsTemplate: Template.fromStack(iamDeps),
      };
    };

    test("platform role gets rds-db:connect on the proxy when IAM auth is on", () => {
      const { template } = buildIamAuthStack("IamEks");
      // grantConnect emits one statement per user, each scoped to a
      // dbuser resource ARN derived from the proxy ARN (Fn::Join with the
      // "/<user>" suffix). Assert the warden_user grant is present.
      template.hasResourceProperties("AWS::IAM::Policy", {
        PolicyDocument: {
          Statement: Match.arrayWith([
            Match.objectLike({
              Action: "rds-db:connect",
              Effect: "Allow",
              Resource: {
                "Fn::Join": [
                  "",
                  Match.arrayWith(["/warden_user"]),
                ],
              },
            }),
          ]),
        },
      });

      // One rds-db:connect statement per proxy service user, proving every
      // service was granted — not just one. Derived from the constant so this
      // never drifts when a user is added or removed. mlflow_user is in the
      // list now: under IAM auth MLflow goes through the proxy as well.
      const policies = template.findResources("AWS::IAM::Policy");
      const platformPolicy = Object.values(policies).find((p) =>
        JSON.stringify(p).includes("BedrockInvokeModel")
      );
      expect(platformPolicy).toBeDefined();
      const platformStatements = (
        platformPolicy!.Properties as {
          PolicyDocument: { Statement: { Action?: unknown; Resource?: unknown }[] };
        }
      ).PolicyDocument.Statement;
      const grantedUsers = platformStatements
        .filter((s) => JSON.stringify(s.Action).includes("rds-db:connect"))
        .map((s) => {
          const parts = (s.Resource as { "Fn::Join": [string, string[]] })["Fn::Join"][1];
          return parts[parts.length - 1];
        });
      expect(new Set(grantedUsers)).toEqual(
        new Set(DB_PROXY_SERVICE_USERS.map((user) => `/${user}`))
      );
      expect(grantedUsers).toContain("/mlflow_user");

      // The platform role must NOT be able to read the Aurora master secret
      // under IAM auth: it is shared by every platform pod, and the master
      // credential is db-init's alone.
      expect(JSON.stringify(platformStatements)).not.toContain("secretsmanager");
    });

    test("db-init gets its own role, not the platform one, under IAM auth", () => {
      const { template } = buildIamAuthStack("DbInitEks");
      // The association names the dedicated role...
      const roles = template.findResources("AWS::IAM::Role");
      const dbInitRoleId = Object.entries(roles).find(
        ([, r]) => r.Properties.RoleName === "fangorn-integ-db-init"
      )?.[0];
      expect(dbInitRoleId).toBeDefined();
      template.hasResourceProperties("AWS::EKS::PodIdentityAssociation", {
        Namespace: K8S_NAMESPACE,
        ServiceAccount: SERVICE_ACCOUNTS.dbInit,
        RoleArn: { "Fn::GetAtt": [dbInitRoleId, "Arn"] },
      });

      // ...and that role may do exactly one thing: log in to the CLUSTER as
      // the master user. It has no Secrets Manager access at all; the deploy
      // converts a new cluster's master user before db-init runs.
      const policy = Object.values(template.findResources("AWS::IAM::Policy")).find(
        (p) =>
          p.Properties.Roles?.some((r: { Ref: string }) => r.Ref === dbInitRoleId)
      );
      expect(policy).toBeDefined();
      const statements = policy!.Properties.PolicyDocument.Statement;
      const connect = statements.find((s: { Action: unknown }) =>
        JSON.stringify(s.Action).includes("rds-db:connect")
      );
      // The partition is a Ref, so the literal fragments are what carry the
      // scope: this cluster's resource id and this one user.
      expect(
        connect.Resource["Fn::Join"][1]
          .filter((part: unknown) => typeof part === "string")
          .join("")
      ).toBe(
        "arn::rds-db:us-east-1:123456789012:dbuser:cluster-TESTRESOURCEID/fangorn_admin"
      );
      expect(JSON.stringify(statements)).not.toContain("secretsmanager");
      expect(statements).toHaveLength(1);
    });

    test("no role is granted a wildcard read over the db secrets", () => {
      // The grant db-init used to depend on lived on the shared platform role
      // and covered every `fangorn-<env>-db-*` secret. Nothing needs it now.
      const { template } = buildIamAuthStack("NoWildcardEks");
      const json = JSON.stringify(template.findResources("AWS::IAM::Policy"));
      expect(json).not.toContain("DbInitSecretsManagerRead");
      expect(json).not.toContain("secret:fangorn-integ-db-*");
    });

    test("password auth keeps the platform role's master-secret read", () => {
      // There, db-init's superuser DSN and the Iceberg catalog both come from
      // the ESO-projected master credential, so the platform role reads it —
      // by name, so this stack imports nothing from the Database stack's
      // secret.
      const template = Template.fromStack(stack);
      const statement = Object.values(template.findResources("AWS::IAM::Policy"))
        .flatMap((p) => p.Properties.PolicyDocument.Statement)
        .find((s: { Sid?: string }) => s.Sid === "DbMasterSecretRead");
      expect(statement).toBeDefined();
      expect(statement.Action).toEqual([
        "secretsmanager:DescribeSecret",
        "secretsmanager:GetSecretValue",
      ]);
      expect(
        statement.Resource["Fn::Join"][1]
          .filter((part: unknown) => typeof part === "string")
          .join("")
      ).toContain(":secret:fangorn-test-db-credentials-??????");
    });

    test("no topology imports the master secret from the Database stack", () => {
      for (const template of [
        Template.fromStack(stack),
        buildIamAuthStack("NoSecretImportEks").template,
      ]) {
        const json = JSON.stringify(template.toJSON());
        expect(json).not.toMatch(/ExportsOutputRef[A-Za-z0-9]*Secret/);
      }
    });

    test("password auth associates no db-init service account", () => {
      // db-init runs with no AWS credentials there: everything it needs is a
      // k8s Secret. An association would hand it the platform role for nothing.
      const template = Template.fromStack(stack);
      const associations = Object.values(
        template.findResources("AWS::EKS::PodIdentityAssociation")
      ).map((a) => a.Properties.ServiceAccount);
      expect(associations).not.toContain(SERVICE_ACCOUNTS.dbInit);
    });
  });

  describe("workspace reader role", () => {
    type Statement = {
      Sid?: string;
      Effect: string;
      Action: string | string[];
      Principal?: unknown;
      Resource?: unknown;
      Condition?: Record<string, Record<string, unknown>>;
    };

    // Logical ids are hashed per construct path, so find the role by name.
    function readerRole(template: Template): { id: string; props: Record<string, unknown> } {
      const roles = template.findResources("AWS::IAM::Role", {
        Properties: { RoleName: "fangorn-test-workspace-reader" },
      });
      const [id] = Object.keys(roles);
      expect(id).toBeDefined();
      return { id, props: roles[id].Properties };
    }

    function policyStatementsFor(template: Template, roleId: string): Statement[] {
      return Object.values(template.findResources("AWS::IAM::Policy"))
        .filter((p) => JSON.stringify(p.Properties.Roles).includes(`"${roleId}"`))
        .flatMap((p) => p.Properties.PolicyDocument.Statement as Statement[]);
    }

    function platformRoleId(template: Template): string {
      const roles = template.findResources("AWS::IAM::Role", {
        Properties: { RoleName: "fangorn-test-platform" },
      });
      return Object.keys(roles)[0];
    }

    // S3 resources are Fn::Join([bucketArn, suffix]); the literal suffix is the
    // part that carries the workspace scope.
    function joinedSuffixes(resource: unknown): string[] {
      return [resource]
        .flat()
        .map((r) => {
          const parts = (r as { "Fn::Join": [string, unknown[]] })["Fn::Join"][1];
          return parts.filter((p): p is string => typeof p === "string").join("");
        });
    }

    test("grants read-only S3 actions and nothing else", () => {
      const template = Template.fromStack(stack);
      const statements = policyStatementsFor(template, readerRole(template).id);
      const actions = statements.flatMap((st) => [st.Action].flat()).sort();
      expect(actions).toEqual(["s3:GetObject", "s3:ListBucket"]);
      expect(statements.every((st) => st.Effect === "Allow")).toBe(true);
    });

    test("GetObject is limited to the three tag-scoped workspace layouts", () => {
      const template = Template.fromStack(stack);
      const read = policyStatementsFor(template, readerRole(template).id).find(
        (st) => st.Sid === "WorkspaceObjectRead"
      );
      expect(joinedSuffixes(read!.Resource).sort()).toEqual(
        [
          "/xylem/${aws:PrincipalTag/workspace_id}/*",
          "/xylem/iceberg/${aws:PrincipalTag/workspace_ns}/*",
          "/${aws:PrincipalTag/workspace_id}/*",
        ].sort()
      );
    });

    test("ListBucket is limited to the same three prefixes", () => {
      const template = Template.fromStack(stack);
      const list = policyStatementsFor(template, readerRole(template).id).find(
        (st) => st.Sid === "WorkspacePrefixList"
      );
      // The bucket's own ARN, never an object pattern or `*`.
      expect(JSON.stringify(list!.Resource)).toMatch(/^\{"Fn::ImportValue":"[^"]*DataBucket[^"]*Arn[^"]*"\}$/);
      expect(list!.Condition).toEqual({
        StringLike: {
          "s3:prefix": [
            "xylem/${aws:PrincipalTag/workspace_id}/*",
            "xylem/iceberg/${aws:PrincipalTag/workspace_ns}/*",
            "${aws:PrincipalTag/workspace_id}/*",
          ],
        },
      });
    });

    test("trust admits only the platform role, with both tags and no others", () => {
      const template = Template.fromStack(stack);
      const { props } = readerRole(template);
      const trust = (props.AssumeRolePolicyDocument as { Statement: Statement[] })
        .Statement;
      expect(trust).toHaveLength(1);
      const [statement] = trust;
      expect(statement.Effect).toBe("Allow");
      expect([statement.Action].flat().sort()).toEqual([
        "sts:AssumeRole",
        "sts:TagSession",
      ]);
      expect(statement.Principal).toEqual({
        AWS: { "Fn::GetAtt": [platformRoleId(template), "Arn"] },
      });
      expect(statement.Condition).toEqual({
        "ForAllValues:StringEquals": {
          // Both workspace tags plus the transitive tags EKS Pod Identity
          // carries into a chained session; nothing else.
          "aws:TagKeys": [
            "workspace_id",
            "workspace_ns",
            "eks-cluster-arn",
            "eks-cluster-name",
            "kubernetes-namespace",
            "kubernetes-service-account",
            "kubernetes-pod-name",
            "kubernetes-pod-uid",
          ],
        },
        Null: {
          "aws:RequestTag/workspace_id": "false",
          "aws:RequestTag/workspace_ns": "false",
        },
        StringLike: {
          "aws:RequestTag/workspace_id": "ws-?*",
          "aws:RequestTag/workspace_ns": "ws_?*",
        },
        StringNotLike: {
          "aws:RequestTag/workspace_id": "*/*",
          "aws:RequestTag/workspace_ns": "*/*",
        },
      });
    });

    describe("trust tag values", () => {
      // IAM StringLike: `*` is any run of characters, `?` exactly one.
      function iamLike(pattern: string, value: string): boolean {
        const body = pattern
          .split("")
          .map((c) => (c === "*" ? ".*" : c === "?" ? "." : c.replace(/[.+^${}()|[\]\\]/g, "\\$&")))
          .join("");
        return new RegExp(`^${body}$`, "s").test(value);
      }

      function admits(key: string, value: string): boolean {
        const condition = (
          readerRole(Template.fromStack(stack)).props.AssumeRolePolicyDocument as {
            Statement: Statement[];
          }
        ).Statement[0].Condition!;
        const tag = `aws:RequestTag/${key}`;
        return (
          iamLike(condition.StringLike[tag] as string, value) &&
          !iamLike(condition.StringNotLike[tag] as string, value)
        );
      }

      // Warden's generated shape, the eval default, and seeded/demo ids.
      const legitimate = ["ws-a91f5bcefe5c", "ws-test-1", "ws-demo-fangorn", "ws-1"];

      test.each(legitimate)("admits workspace %s and its namespace", (id) => {
        expect(admits("workspace_id", id)).toBe(true);
        expect(admits("workspace_ns", id.replace(/-/g, "_"))).toBe(true);
      });

      test.each(["xylem", "iceberg", "ws-", "ws_a", "ws-a/b", "ws-a/", "/ws-a", "", "WS-a"])(
        "refuses workspace_id %p",
        (value) => {
          expect(admits("workspace_id", value)).toBe(false);
        }
      );

      test.each(["iceberg", "ws_", "ws-a", "ws_a/b", "ws_a/", ""])(
        "refuses workspace_ns %p",
        (value) => {
          expect(admits("workspace_ns", value)).toBe(false);
        }
      );
    });

    test("sessions last at most one hour", () => {
      expect(readerRole(Template.fromStack(stack)).props.MaxSessionDuration).toBe(3600);
    });

    test("platform role may assume and tag only the reader role", () => {
      const template = Template.fromStack(stack);
      const reader = readerRole(template).id;
      const sts = policyStatementsFor(template, platformRoleId(template)).filter((st) =>
        [st.Action].flat().some((a) => a.startsWith("sts:"))
      );
      expect(sts).toHaveLength(1);
      expect([sts[0].Action].flat().sort()).toEqual(["sts:AssumeRole", "sts:TagSession"]);
      expect(sts[0].Resource).toEqual({ "Fn::GetAtt": [reader, "Arn"] });
    });

    test("publishes the role ARN to SSM", () => {
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::SSM::Parameter", {
        Name: SSM_PATHS.workspaceReaderRoleArn("test"),
        Value: { "Fn::GetAtt": [readerRole(template).id, "Arn"] },
      });
      expect(SSM_PATHS.workspaceReaderRoleArn("test")).toBe(
        "/fangorn/test/iam/workspace-reader-role-arn"
      );
    });

    test("keeps working under the IamConventions name prefix and boundary", () => {
      // The aspect renames roles after construction. The trust and the
      // platform grant must reference the roles by GetAtt, never by a name
      // built from resourceName(), or the prefix would break both.
      const boundary = "arn:aws:iam::123456789012:policy/Boundary";
      cdk.Aspects.of(app).add(
        new IamConventions({ namePrefix: "acme-", permissionsBoundaryArn: boundary })
      );
      const template = Template.fromStack(stack);
      const roles = template.findResources("AWS::IAM::Role", {
        Properties: { RoleName: "acme-fangorn-test-workspace-reader" },
      });
      const [id] = Object.keys(roles);
      expect(id).toBeDefined();
      expect(roles[id].Properties.PermissionsBoundary).toBe(boundary);
      const trust = JSON.stringify(roles[id].Properties.AssumeRolePolicyDocument);
      expect(trust).toContain("Fn::GetAtt");
      expect(trust).not.toContain("fangorn-test-platform");
    });

    test("is not bound to any service account", () => {
      // Assumed per workspace, never associated: an association would hand a
      // pod one fixed scope for its lifetime.
      const template = Template.fromStack(stack);
      const reader = readerRole(template).id;
      const associations = template.findResources("AWS::EKS::PodIdentityAssociation");
      expect(JSON.stringify(associations)).not.toContain(reader);
    });
  });

  describe("security configuration", () => {
    test("creates Auto Mode node role with minimal permissions", () => {
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::IAM::Role", {
        RoleName: "eks-node-test",
        ManagedPolicyArns: Match.arrayWith([
          Match.objectLike({
            "Fn::Join": Match.arrayWith([
              Match.arrayWith([
                Match.stringLikeRegexp(".*AmazonEKSWorkerNodeMinimalPolicy.*"),
              ]),
            ]),
          }),
        ]),
      });
    });

    test("creates cluster role with EKS and Auto Mode policies", () => {
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::IAM::Role", {
        RoleName: "fangorn-test-eks-cluster-role",
        ManagedPolicyArns: Match.arrayWith([
          Match.objectLike({
            "Fn::Join": Match.arrayWith([
              Match.arrayWith([
                Match.stringLikeRegexp(".*AmazonEKSClusterPolicy.*"),
              ]),
            ]),
          }),
        ]),
      });
    });

    test("cluster role trust policy includes sts:TagSession for Auto Mode", () => {
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::IAM::Role", {
        RoleName: "fangorn-test-eks-cluster-role",
        AssumeRolePolicyDocument: {
          Statement: Match.arrayWith([
            Match.objectLike({
              Action: "sts:TagSession",
              Effect: "Allow",
              Principal: { Service: "eks.amazonaws.com" },
            }),
          ]),
        },
      });
    });

    test("allows EKS nodes to connect to RDS", () => {
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::EC2::SecurityGroupIngress", {
        IpProtocol: "tcp",
        FromPort: 5432,
        ToPort: 5432,
        Description: "Allow EKS custom SG to connect to RDS",
      });
    });
  });

  describe("cdk-nag compliance", () => {
    test("passes AWS Solutions checks with suppressions", () => {
      cdk.Aspects.of(depsStack).add(new AwsSolutionsChecks({ verbose: true }));

      NagSuppressions.addStackSuppressions(depsStack, [
        {
          id: "AwsSolutions-EKS1",
          reason: "Public endpoint needed for demo/test environments",
        },
        {
          id: "AwsSolutions-IAM4",
          reason: "AWS managed policies used for EKS node role per best practices",
        },
        {
          id: "AwsSolutions-IAM5",
          reason: "Wildcard permissions scoped to specific services",
        },
        {
          id: "AwsSolutions-S1",
          reason: "Test buckets do not require access logging",
        },
        {
          id: "AwsSolutions-S10",
          reason: "Test buckets - SSL enforcement tested in storage-stack",
        },
        {
          id: "AwsSolutions-VPC7",
          reason: "Test VPC - flow logs tested in network-stack",
        },
        {
          id: "AwsSolutions-SMG4",
          reason: "Test secret - rotation tested in database-stack",
        },
      ]);

      const errors = Annotations.fromStack(depsStack).findError(
        "*",
        Match.stringLikeRegexp("AwsSolutions-.*")
      );

      expect(errors).toHaveLength(0);
    });

    test("passes NIST 800-53 Rev 5 checks with suppressions", () => {
      cdk.Aspects.of(depsStack).add(new NIST80053R5Checks({ verbose: true }));

      NagSuppressions.addStackSuppressions(depsStack, [
        {
          id: "NIST.800.53.R5-EKSClusterControlPlaneLogs",
          reason: "All cluster logging types are enabled",
        },
        {
          id: "NIST.800.53.R5-IAMNoManagedPolicies",
          reason: "AWS managed policies used for EKS node role per best practices",
        },
        {
          id: "NIST.800.53.R5-IAMNoWildcardPermissions",
          reason: "Wildcard permissions scoped to specific services and resources",
        },
        {
          id: "NIST.800.53.R5-IAMNoInlinePolicy",
          reason: "Inline policies for Pod Identity roles are CDK-generated",
        },
        {
          id: "NIST.800.53.R5-S3BucketLoggingEnabled",
          reason: "Test buckets - logging tested in storage-stack",
        },
        {
          id: "NIST.800.53.R5-S3BucketReplicationEnabled",
          reason: "Test buckets - replication tested in storage-stack",
        },
        {
          id: "NIST.800.53.R5-S3BucketVersioningEnabled",
          reason: "Test buckets - versioning tested in storage-stack",
        },
        {
          id: "NIST.800.53.R5-S3DefaultEncryptionKMS",
          reason: "Test buckets - encryption tested in storage-stack",
        },
        {
          id: "NIST.800.53.R5-S3BucketSSLRequestsOnly",
          reason: "Test buckets - SSL tested in storage-stack",
        },
        {
          id: "NIST.800.53.R5-SecretsManagerUsingKMSKey",
          reason: "Test secret - encryption tested in database-stack",
        },
        {
          id: "NIST.800.53.R5-SecretsManagerRotationEnabled",
          reason: "Test secret - rotation tested in database-stack",
        },
        {
          id: "NIST.800.53.R5-VPCFlowLogsEnabled",
          reason: "Test VPC - flow logs tested in network-stack",
        },
        {
          id: "NIST.800.53.R5-VPCNoUnrestrictedRouteToIGW",
          reason: "Test VPC - public subnets require IGW routes",
        },
        {
          id: "NIST.800.53.R5-VPCSubnetAutoAssignPublicIpDisabled",
          reason: "Test VPC - public subnets need public IPs for NAT",
        },
        {
          id: "NIST.800.53.R5-S3BucketPublicReadProhibited",
          reason: "Test buckets - public access tested in storage-stack",
        },
        {
          id: "NIST.800.53.R5-S3BucketPublicWriteProhibited",
          reason: "Test buckets - public access tested in storage-stack",
        },
      ]);

      const errors = Annotations.fromStack(depsStack).findError(
        "*",
        Match.stringLikeRegexp("NIST.800.53.R5-.*")
      );

      expect(errors).toHaveLength(0);
    });
  });

  describe("eval history grant", () => {
    type Statement = { Sid?: string; Action: string | string[]; Resource: unknown };

    // Self-contained: the grant depends on the environment name (tier), so each
    // case builds its own stack rather than reusing the "test" fixture.
    function platformStatements(name: string): Statement[] {
      const cfg = makeEnvConfig({ name });
      const a = new cdk.App();
      const deps = new cdk.Stack(a, "Deps", {
        env: { account: cfg.account, region: cfg.region },
      });
      const v = new ec2.Vpc(deps, "V");
      const s = new EksStack(deps, "EvalEks", {
        env: { account: cfg.account, region: cfg.region },
        envConfig: cfg,
        vpc: v,
        dbSecurityGroup: new ec2.SecurityGroup(deps, "Sg", { vpc: v }),
        dbCluster: rds.DatabaseCluster.fromDatabaseClusterAttributes(deps, "Cluster", {
          clusterIdentifier: `fangorn-${name}-db`,
        }),
        dataBucket: new s3.Bucket(deps, "Bkt"),
        tokenEncryptionKey: new kms.Key(deps, "Key"),
      });
      return Object.values(Template.fromStack(s).findResources("AWS::IAM::Policy"))
        .flatMap((p) => p.Properties.PolicyDocument.Statement as Statement[]);
    }

    test("integ platform role may only PutObject under runs/ and summaries/", () => {
      const all = platformStatements("integ");
      const write = all.find((st) => st.Sid === "EvalHistoryWrite");
      expect(write!.Action).toBe("s3:PutObject");
      const resources = JSON.stringify(write!.Resource);
      expect(resources).toContain(":s3:::fangorn-integ-eval-history/runs/*");
      expect(resources).toContain(":s3:::fangorn-integ-eval-history/summaries/*");

      const evalActions = all
        .filter((st) => JSON.stringify(st.Resource).includes("eval-history"))
        .flatMap((st) => [st.Action].flat());
      expect(evalActions).toEqual(["s3:PutObject"]);
    });

    test("dev environments get no eval history grant", () => {
      expect(JSON.stringify(platformStatements("test"))).not.toContain(
        "eval-history"
      );
    });
  });
});
