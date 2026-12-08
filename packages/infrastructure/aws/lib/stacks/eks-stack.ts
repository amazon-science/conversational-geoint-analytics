/**
 * EKS stack for Fangorn AWS infrastructure.
 *
 * Creates an EKS cluster with Auto Mode using L1 constructs only.
 * This approach ensures compatibility with airgapped environments
 * where L2 construct support may be limited.
 *
 * Auto Mode handles:
 * - Node provisioning and scaling
 * - EBS CSI driver (block storage)
 * - AWS Load Balancer Controller
 * - Pod Identity Agent
 *
 * Workload identity uses EKS Pod Identity (CfnPodIdentityAssociation)
 * instead of IRSA (OIDC federation). The Pod Identity Agent vends
 * credentials via AWS_CONTAINER_CREDENTIALS_FULL_URI.
 */

import * as cdk from "aws-cdk-lib";
import * as cognito from "aws-cdk-lib/aws-cognito";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as eks from "aws-cdk-lib/aws-eks";
import * as iam from "aws-cdk-lib/aws-iam";
import * as kms from "aws-cdk-lib/aws-kms";
import * as rds from "aws-cdk-lib/aws-rds";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as ssm from "aws-cdk-lib/aws-ssm";
import { Construct } from "constructs";
import {
  K8S_NAMESPACE,
  K8S_INFRA_NAMESPACE,
  K8S_MLOPS_NAMESPACE,
  K8S_OBSERVABILITY_NAMESPACE,
  DATABASE_CONFIG,
  DB_PROXY_SERVICE_USERS,
  PROJECT_PREFIX,
  SERVICE_ACCOUNTS,
  SSM_PATHS,
  resourceName,
  getStandardTags,
  EKS_CONFIG,
} from "../config/constants";
import { EnvironmentConfig } from "../config/environments";
import { WorkspaceReaderRole } from "../constructs/workspace-reader-role";
import {
  evalHistoryBucketArn,
  hasEvalHistoryBucket,
} from "../config/eval-history";

export interface EksStackProps extends cdk.StackProps {
  readonly envConfig: EnvironmentConfig;
  readonly vpc: ec2.IVpc;
  readonly dbSecurityGroup: ec2.ISecurityGroup;
  /**
   * Aurora cluster behind the proxy. Used under IAM database auth to grant
   * db-init `rds-db:connect` as the master user at the cluster endpoint, which
   * is where the bootstrap hook connects (the master user never goes through
   * the proxy).
   */
  readonly dbCluster: rds.IDatabaseCluster;
  /**
   * RDS Proxy fronting Aurora. Used to grant rds-db:connect to the platform
   * role when IAM database auth is enabled (review/integ). Undefined when the
   * proxy is not created.
   */
  readonly dbProxy?: rds.IDatabaseProxy;
  readonly dataBucket: s3.IBucket;
  readonly tokenEncryptionKey: kms.IKey;
  /**
   * This environment's Cognito user pool — the only pool Warden may administer.
   * Undefined under Keycloak, where the platform role gets no Cognito access.
   */
  readonly userPool?: cognito.IUserPool;
}

export class EksStack extends cdk.Stack {
  public readonly clusterName: string;
  public readonly clusterSecurityGroup: ec2.ISecurityGroup;


  constructor(scope: Construct, id: string, props: EksStackProps) {
    super(scope, id, props);

    const {
      envConfig, vpc, dbSecurityGroup, dbCluster, dbProxy, dataBucket,
      tokenEncryptionKey, userPool,
    } = props;

    this.clusterName = `${PROJECT_PREFIX}-${envConfig.name}`;

    const clusterRole = this.createClusterRole(envConfig);
    const nodeRole = this.createAutoModeNodeRole(envConfig);

    const clusterSg = new ec2.SecurityGroup(this, "ClusterSecurityGroup", {
      vpc,
      description: "EKS cluster security group",
      allowAllOutbound: true,
    });
    this.clusterSecurityGroup = clusterSg;

    const privateSubnets = vpc.selectSubnets({
      subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS,
    });

    const cluster = new eks.CfnCluster(this, "Cluster", {
      name: this.clusterName,
      version: EKS_CONFIG.version,
      roleArn: clusterRole.roleArn,
      resourcesVpcConfig: {
        subnetIds: privateSubnets.subnetIds,
        securityGroupIds: [clusterSg.securityGroupId],
        endpointPrivateAccess: true,
        endpointPublicAccess: envConfig.publicApiEndpoint,
      },
      logging: {
        clusterLogging: {
          enabledTypes: [
            { type: "api" },
            { type: "audit" },
            { type: "authenticator" },
            { type: "controllerManager" },
            { type: "scheduler" },
          ],
        },
      },
      computeConfig: {
        enabled: true,
        nodePools: ["general-purpose", "system"],
        nodeRoleArn: nodeRole.roleArn,
      },
      storageConfig: {
        blockStorage: { enabled: true },
      },
      kubernetesNetworkConfig: {
        elasticLoadBalancing: { enabled: true },
      },
      accessConfig: {
        authenticationMode: "API",
      },
    });

    // Cluster-admin access for human operators. The role name is configurable
    // (identity.clusterAdminRoles, default ["Admin"]) because it is not `Admin`
    // in every account: an EC2 builder assumes something like
    // `Admin_EC2`, and with the name hardcoded that host could not reach the
    // cluster it had just deployed. Construct IDs keep the original for the
    // first entry so the existing resource is not replaced.
    envConfig.clusterAdminRoles.forEach((role, index) => {
      const principalArn = role.startsWith("arn:")
        ? role
        : `arn:${cdk.Aws.PARTITION}:iam::${this.account}:role/${role}`;
      const entry = new eks.CfnAccessEntry(
        this,
        index === 0 ? "AdminAccessEntry" : `AdminAccessEntry${index}`,
        {
          clusterName: cluster.ref,
          principalArn,
          accessPolicies: [
            {
              accessScope: { type: "cluster" },
              policyArn:
                `arn:${cdk.Aws.PARTITION}:eks::aws:cluster-access-policy/AmazonEKSClusterAdminPolicy`,
            },
          ],
        }
      );
      entry.addDependency(cluster);
    });

    // Add CI role as cluster admin for kubectl/helm in pipelines.
    if (envConfig.ciRoleArn) {
      const ciAccessEntry = new eks.CfnAccessEntry(this, "CiAccessEntry", {
        clusterName: cluster.ref,
        principalArn: envConfig.ciRoleArn,
        accessPolicies: [
          {
            accessScope: { type: "cluster" },
            policyArn:
              `arn:${cdk.Aws.PARTITION}:eks::aws:cluster-access-policy/AmazonEKSClusterAdminPolicy`,
          },
        ],
      });
      ciAccessEntry.addDependency(cluster);
    }

    // Allow EKS nodes to connect to RDS
    // Note: EKS Auto Mode uses the cluster's managed security group, not custom SGs
    // We need to allow both the custom SG and the EKS-managed cluster SG
    new ec2.CfnSecurityGroupIngress(this, "DbIngressFromEks", {
      groupId: dbSecurityGroup.securityGroupId,
      ipProtocol: "tcp",
      fromPort: 5432,
      toPort: 5432,
      sourceSecurityGroupId: clusterSg.securityGroupId,
      description: "Allow EKS custom SG to connect to RDS",
    });

    const eksClusterSgIngress = new ec2.CfnSecurityGroupIngress(
      this,
      "DbIngressFromEksClusterSg",
      {
        groupId: dbSecurityGroup.securityGroupId,
        ipProtocol: "tcp",
        fromPort: 5432,
        toPort: 5432,
        sourceSecurityGroupId: cluster.attrClusterSecurityGroupId,
        description: "Allow EKS cluster SG to connect to RDS",
      }
    );
    eksClusterSgIngress.addDependency(cluster);

    // Create Pod Identity roles (Pod Identity Agent is bundled with Auto Mode)
    const platformRole = this.createPlatformRole(
      dataBucket, tokenEncryptionKey, envConfig, dbProxy, userPool
    );
    const externalSecretsRole = this.createExternalSecretsRole(envConfig);
    const externalDnsRole = this.createExternalDnsRole(envConfig);
    const observabilityRole = this.createObservabilityRole(envConfig);
    const predictorRole = this.createPredictorRole(dataBucket, envConfig);
    const workspaceReaderRole = this.createWorkspaceReaderRole(
      dataBucket, platformRole, envConfig
    );

    this.createPodIdentityAssociation(
      "PlatformPodIdentityPlatformNs", cluster,
      K8S_NAMESPACE, SERVICE_ACCOUNTS.platform, platformRole
    );
    this.createPodIdentityAssociation(
      "PlatformPodIdentityMlopsNs", cluster,
      K8S_MLOPS_NAMESPACE, SERVICE_ACCOUNTS.platform, platformRole
    );
    // The worker and the scheduler run on DEDICATED service accounts, because
    // Warden authorizes them by TokenReview subject and scopes on that name
    // (worker:execute vs scheduler:read). An association is per (namespace,
    // service account), so without their own entries those pods get no
    // credentials at all — the shared `fangorn-platform` association does not
    // cover them.
    //
    // This is not theoretical for the scheduler: scheduled-script discovery reads
    // Postgres, and under IAM database auth the pod must mint an RDS token. With
    // no association every tick dies on
    // `NoCredentialsError: Unable to locate credentials` inside
    // generate_db_auth_token, so nothing scheduled ever fires — while schedule
    // creation, grant rotation, and manual execution all keep working, because
    // none of them touch the CronJob.
    this.createPodIdentityAssociation(
      "EntmootWorkerPodIdentity", cluster,
      K8S_NAMESPACE, SERVICE_ACCOUNTS.entmootWorker, platformRole
    );
    this.createPodIdentityAssociation(
      "ScriptSchedulerPodIdentity", cluster,
      K8S_NAMESPACE, SERVICE_ACCOUNTS.scriptScheduler, platformRole
    );
    // db-init runs on its own service account (a Helm hook Job). Under IAM
    // database auth it gets a role of its own rather than the shared platform
    // one: it is the only workload that logs in as the master user.
    if (envConfig.dbIamAuth && dbProxy) {
      const dbInitRole = this.createDbInitRole(dbCluster, envConfig);
      this.createPodIdentityAssociation(
        "DbInitPodIdentity", cluster,
        K8S_NAMESPACE, SERVICE_ACCOUNTS.dbInit, dbInitRole
      );
    }
    this.createPodIdentityAssociation(
      "PredictorPodIdentity", cluster,
      K8S_MLOPS_NAMESPACE, SERVICE_ACCOUNTS.predictor, predictorRole
    );
    this.createPodIdentityAssociation(
      "EsoPodIdentity", cluster,
      K8S_INFRA_NAMESPACE, SERVICE_ACCOUNTS.externalSecrets, externalSecretsRole
    );
    this.createPodIdentityAssociation(
      "DnsPodIdentity", cluster,
      K8S_INFRA_NAMESPACE, SERVICE_ACCOUNTS.externalDns, externalDnsRole
    );
    this.createPodIdentityAssociation(
      "ObservabilityPodIdentity", cluster,
      K8S_OBSERVABILITY_NAMESPACE, SERVICE_ACCOUNTS.observability, observabilityRole
    );
    // Fluent Bit runs under the account the Fluent Operator creates and owns for
    // its FluentBit CR, not the shared one above (which the CR's deletion would
    // garbage-collect): the same role (CloudWatch Logs), its own association.
    this.createPodIdentityAssociation(
      "FluentBitPodIdentity", cluster,
      K8S_OBSERVABILITY_NAMESPACE, SERVICE_ACCOUNTS.fluentBit, observabilityRole
    );

    cdk.Tags.of(this).add("Component", "eks");
    Object.entries(getStandardTags(envConfig.name)).forEach(([key, value]) => {
      cdk.Tags.of(this).add(key, value);
    });

    new cdk.CfnOutput(this, "ClusterName", {
      value: this.clusterName,
      description: "EKS cluster name",
      exportName: `${envConfig.name}-eks-cluster-name`,
    });

    new cdk.CfnOutput(this, "ClusterEndpoint", {
      value: cluster.attrEndpoint,
      description: "EKS cluster endpoint",
      exportName: `${envConfig.name}-eks-endpoint`,
    });

    new cdk.CfnOutput(this, "ClusterSecurityGroupId", {
      value: clusterSg.securityGroupId,
      description: "EKS cluster security group ID",
      exportName: `${envConfig.name}-eks-sg-id`,
    });

new cdk.CfnOutput(this, "ExternalSecretsRoleArn", {
      value: externalSecretsRole.roleArn,
      description: "IAM role ARN for External Secrets Operator",
      exportName: `${envConfig.name}-external-secrets-role-arn`,
    });

    new cdk.CfnOutput(this, "ExternalDnsRoleArn", {
      value: externalDnsRole.roleArn,
      description: "IAM role ARN for ExternalDNS Route53 access",
      exportName: `${envConfig.name}-external-dns-role-arn`,
    });

    new cdk.CfnOutput(this, "PlatformRoleArn", {
      value: platformRole.roleArn,
      description: "IAM role ARN for all platform services",
      exportName: `${envConfig.name}-platform-role-arn`,
    });

    new cdk.CfnOutput(this, "ObservabilityRoleArn", {
      value: observabilityRole.roleArn,
      description: "IAM role ARN for observability (OTEL Collector)",
      exportName: `${envConfig.name}-observability-role-arn`,
    });

    new cdk.CfnOutput(this, "PredictorRoleArn", {
      value: predictorRole.roleArn,
      description: "IAM role ARN for predictor pods (scoped S3 read)",
      exportName: `${envConfig.name}-predictor-role-arn`,
    });

    new cdk.CfnOutput(this, "WorkspaceReaderRoleArn", {
      value: workspaceReaderRole.roleArn,
      description:
        "IAM role ARN the platform role assumes for workspace-scoped S3 reads",
    });

    // SSM Parameters for ExternalSecrets consumption
    new ssm.StringParameter(this, "SsmEksClusterName", {
      parameterName: SSM_PATHS.eksClusterName(envConfig.name),
      stringValue: this.clusterName,
      description: "EKS cluster name",
    });

    // ECR repository URLs. The registry DNS suffix is partition-specific
    // (amazonaws.com / amazonaws.com.cn / c2s.ic.gov / …), so use the
    // AWS::URLSuffix pseudo-param rather than a hardcoded amazonaws.com — the
    // same suffix the shell side derives in _deploy-common.sh.
    const ecrHost = `${this.account}.dkr.ecr.${envConfig.region}.${cdk.Aws.URL_SUFFIX}`;
    new ssm.StringParameter(this, "SsmEcrPythonRepo", {
      parameterName: SSM_PATHS.ecrPythonRepo(envConfig.name),
      stringValue: `${ecrHost}/fangorn-${envConfig.name}-python`,
      description: "ECR Python repository URL",
    });

    new ssm.StringParameter(this, "SsmEcrUiRepo", {
      parameterName: SSM_PATHS.ecrUiRepo(envConfig.name),
      stringValue: `${ecrHost}/fangorn-${envConfig.name}-ui`,
      description: "ECR UI repository URL",
    });

    new ssm.StringParameter(this, "SsmEcrHelmRepo", {
      parameterName: SSM_PATHS.ecrHelmRepo(envConfig.name),
      stringValue: `${ecrHost}/fangorn-${envConfig.name}-helm`,
      description: "ECR Helm repository URL",
    });

    // Pod Identity Roles (SSM paths kept as /irsa/ for backward compatibility)
    new ssm.StringParameter(this, "SsmIrsaExternalSecretsRoleArn", {
      parameterName: SSM_PATHS.irsaExternalSecretsRoleArn(envConfig.name),
      stringValue: externalSecretsRole.roleArn,
      description: "Pod Identity role ARN for External Secrets Operator",
    });

    new ssm.StringParameter(this, "SsmIrsaExternalDnsRoleArn", {
      parameterName: SSM_PATHS.irsaExternalDnsRoleArn(envConfig.name),
      stringValue: externalDnsRole.roleArn,
      description: "Pod Identity role ARN for ExternalDNS",
    });

    new ssm.StringParameter(this, "SsmIrsaPlatformRoleArn", {
      parameterName: SSM_PATHS.irsaPlatformRoleArn(envConfig.name),
      stringValue: platformRole.roleArn,
      description: "Pod Identity role ARN for all platform services",
    });

    new ssm.StringParameter(this, "SsmIrsaObservabilityRoleArn", {
      parameterName: SSM_PATHS.irsaObservabilityRoleArn(envConfig.name),
      stringValue: observabilityRole.roleArn,
      description: "Pod Identity role ARN for observability (OTEL Collector)",
    });

    new ssm.StringParameter(this, "SsmIrsaPredictorRoleArn", {
      parameterName: `/fangorn/${envConfig.name}/irsa/predictor-role-arn`,
      stringValue: predictorRole.roleArn,
      description: "Pod Identity role ARN for predictor pods (scoped S3 read)",
    });

    new ssm.StringParameter(this, "SsmWorkspaceReaderRoleArn", {
      parameterName: SSM_PATHS.workspaceReaderRoleArn(envConfig.name),
      stringValue: workspaceReaderRole.roleArn,
      description:
        "Role the platform role assumes for workspace-scoped S3 reads",
    });

    // Note: ClusterCertificateAuthorityData is not exported as it exceeds
    // CloudFormation's 1024 character limit. Retrieve via:
    // aws eks describe-cluster --name <cluster> --query 'cluster.certificateAuthority.data'
  }

  private createClusterRole(envConfig: EnvironmentConfig): iam.Role {
    // EKS Auto Mode requires sts:TagSession in addition to sts:AssumeRole
    // See: https://docs.aws.amazon.com/eks/latest/userguide/auto-cluster-iam-role.html
    const clusterRole = new iam.Role(this, "ClusterRole", {
      roleName: resourceName(envConfig.name, "eks", "cluster-role"),
      assumedBy: new iam.ServicePrincipal("eks.amazonaws.com"),
      managedPolicies: [
        iam.ManagedPolicy.fromAwsManagedPolicyName("AmazonEKSClusterPolicy"),
        // Required for EKS Auto Mode - all 4 capability policies
        iam.ManagedPolicy.fromAwsManagedPolicyName("AmazonEKSComputePolicy"),
        iam.ManagedPolicy.fromAwsManagedPolicyName(
          "AmazonEKSBlockStoragePolicy"
        ),
        iam.ManagedPolicy.fromAwsManagedPolicyName("AmazonEKSNetworkingPolicy"),
        iam.ManagedPolicy.fromAwsManagedPolicyName(
          "AmazonEKSLoadBalancingPolicy"
        ),
      ],
    });

    // Add sts:TagSession to trust policy (required for Auto Mode)
    clusterRole.assumeRolePolicy?.addStatements(
      new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,
        principals: [new iam.ServicePrincipal("eks.amazonaws.com")],
        actions: ["sts:TagSession"],
      })
    );

    return clusterRole;
  }

  private createAutoModeNodeRole(envConfig: EnvironmentConfig): iam.Role {
    // Node role name must start with 'eks-' to match AmazonEKSComputePolicy permissions
    const nodeRoleName = `eks-node-${envConfig.name}`;

    return new iam.Role(this, "AutoModeNodeRole", {
      roleName: nodeRoleName,
      assumedBy: new iam.ServicePrincipal("ec2.amazonaws.com"),
      managedPolicies: [
        iam.ManagedPolicy.fromAwsManagedPolicyName(
          "AmazonEKSWorkerNodeMinimalPolicy"
        ),
        iam.ManagedPolicy.fromAwsManagedPolicyName(
          "AmazonEC2ContainerRegistryPullOnly"
        ),
      ],
    });
  }

  private createPodIdentityRole(
    roleSuffix: string,
    envConfig: EnvironmentConfig
  ): iam.Role {
    const role = new iam.Role(this, `${roleSuffix}Role`, {
      roleName: resourceName(envConfig.name, roleSuffix),
      assumedBy: new iam.ServicePrincipal("pods.eks.amazonaws.com"),
    });

    role.assumeRolePolicy?.addStatements(
      new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,
        principals: [new iam.ServicePrincipal("pods.eks.amazonaws.com")],
        actions: ["sts:TagSession"],
      })
    );

    return role;
  }

  private createPodIdentityAssociation(
    id: string,
    cluster: eks.CfnCluster,
    namespace: string,
    serviceAccount: string,
    role: iam.Role
  ): eks.CfnPodIdentityAssociation {
    return new eks.CfnPodIdentityAssociation(this, id, {
      clusterName: cluster.ref,
      namespace,
      serviceAccount,
      roleArn: role.roleArn,
    });
  }

  /**
   * Create consolidated platform role for all platform services.
   * Combines permissions for: Warden, Xylem, Entmoot, Roots
   */
  private createPlatformRole(
    dataBucket: s3.IBucket,
    tokenEncryptionKey: kms.IKey,
    envConfig: EnvironmentConfig,
    dbProxy?: rds.IDatabaseProxy,
    userPool?: cognito.IUserPool
  ): iam.Role {
    const role = this.createPodIdentityRole("platform", envConfig);

    // IAM database auth (review/integ): grant rds-db:connect on the RDS Proxy
    // for each service DB user. grantConnect scopes the action to
    // arn:...:dbuser:prx-<id>/<user>, so pods can mint IAM tokens for these
    // users only. Off elsewhere → services keep using password auth, and read
    // the master secret (the Iceberg catalog DSN and db-init's superuser DSN
    // both come from it through ExternalSecrets). That grant is by name, not
    // by a reference to the Database stack's secret, so this stack never
    // imports the secret's ARN.
    if (envConfig.dbIamAuth && dbProxy) {
      for (const dbUser of DB_PROXY_SERVICE_USERS) {
        dbProxy.grantConnect(role, dbUser);
      }
    } else {
      role.addToPrincipalPolicy(
        new iam.PolicyStatement({
          sid: "DbMasterSecretRead",
          effect: iam.Effect.ALLOW,
          actions: [
            "secretsmanager:DescribeSecret",
            "secretsmanager:GetSecretValue",
          ],
          resources: [this.masterSecretArnPattern(envConfig)],
        })
      );
    }

    dataBucket.grantReadWrite(role);

    // Eval history: the scheduled eval sweep Job runs as this role and writes
    // its run + summary objects. PutObject only — no read, list or delete, so
    // the platform pods can append to the record but not alter or erase it
    // (versioning keeps any overwrite). Granted by name so this stack does not
    // import the bucket from the Storage stack.
    if (hasEvalHistoryBucket(envConfig)) {
      const evalHistoryArn = evalHistoryBucketArn(envConfig, cdk.Aws.PARTITION);
      role.addToPrincipalPolicy(
        new iam.PolicyStatement({
          sid: "EvalHistoryWrite",
          effect: iam.Effect.ALLOW,
          actions: ["s3:PutObject"],
          resources: [`${evalHistoryArn}/runs/*`, `${evalHistoryArn}/summaries/*`],
        })
      );
    }

    // KMS access (for OAuth token encryption)
    tokenEncryptionKey.grantEncryptDecrypt(role);

    // Cognito admin access (for Warden user management), on this environment's
    // own pool: slots sharing an account-region must not administer each other's.
    if (userPool) {
      role.addToPrincipalPolicy(
        new iam.PolicyStatement({
          sid: "CognitoAdminAccess",
          effect: iam.Effect.ALLOW,
          actions: [
            "cognito-idp:AdminCreateUser",
            "cognito-idp:AdminDeleteUser",
            "cognito-idp:AdminGetUser",
            "cognito-idp:AdminUpdateUserAttributes",
            "cognito-idp:AdminSetUserPassword",
            "cognito-idp:AdminListGroupsForUser",
            "cognito-idp:AdminAddUserToGroup",
            "cognito-idp:AdminRemoveUserFromGroup",
            "cognito-idp:ListUsers",
            "cognito-idp:ListGroups",
          ],
          resources: [
            userPool.userPoolArn,
          ],
        })
      );
    }

    // Bedrock access (for Entmoot LLM calls). The region field of the resource
    // ARNs is a config choice (ai.bedrockRegionScope):
    //   all-regions   — `*` region, so cross-region inference profiles work
    //                   (today's default).
    //   single-region — this environment's region only, for a locked-down
    //                   deployment that must not reach Bedrock elsewhere.
    const bedrockRegion =
      envConfig.bedrockRegionScope === "single-region" ? cdk.Aws.REGION : "*";
    role.addToPrincipalPolicy(
      new iam.PolicyStatement({
        sid: "BedrockInvokeModel",
        effect: iam.Effect.ALLOW,
        actions: [
          "bedrock:InvokeModel",
          "bedrock:InvokeModelWithResponseStream",
        ],
        resources: [
          `arn:${cdk.Aws.PARTITION}:bedrock:${bedrockRegion}::foundation-model/*`,
          `arn:${cdk.Aws.PARTITION}:bedrock:${bedrockRegion}:*:inference-profile/*`,
        ],
      })
    );

    // Bedrock model discovery (Entmoot's model catalog). Distinct from invoke:
    // the control-plane list/describe calls have NO resource-level permissions,
    // so they require `*`. Without these, discovery returns 0 models and, since
    // policy routing gates on the discovered catalog, no model is ever
    // selectable — a fresh environment can invoke Bedrock but cannot promote a
    // routable model. (IAM5 wildcard suppressed at the stack level.)
    role.addToPrincipalPolicy(
      new iam.PolicyStatement({
        sid: "BedrockModelDiscovery",
        effect: iam.Effect.ALLOW,
        actions: [
          "bedrock:ListFoundationModels",
          "bedrock:GetFoundationModelAvailability",
          "bedrock:ListInferenceProfiles",
          "bedrock:GetInferenceProfile",
        ],
        resources: ["*"],
      })
    );

    // Bedrock Mantle (the OpenAI-compatible surface, service `bedrock-mantle`,
    // endpoint bedrock-mantle.<region>.api.aws) is a distinct IAM service from
    // `bedrock` with its own project-scoped actions — discovery needs
    // `bedrock-mantle:ListModels`, and the probe/runtime path (OpenAI Responses
    // API) needs the invoke action. Granted service-scoped rather than
    // enumerated: the invoke action can't be confirmed here because listing —
    // the way to discover a model to invoke — is itself the denied call, and
    // Mantle is a first-class provider we want working end to end. Region field
    // follows bedrockRegionScope like the invoke grant. (IAM5 wildcard
    // suppressed at the stack level.)
    role.addToPrincipalPolicy(
      new iam.PolicyStatement({
        sid: "BedrockMantleAccess",
        effect: iam.Effect.ALLOW,
        actions: ["bedrock-mantle:*"],
        resources: [
          `arn:${cdk.Aws.PARTITION}:bedrock-mantle:${bedrockRegion}:*:*`,
        ],
      })
    );

    // Amazon Location Service access (for Roots Location MCP server)
    role.addToPrincipalPolicy(
      new iam.PolicyStatement({
        sid: "LocationServiceAccess",
        effect: iam.Effect.ALLOW,
        actions: ["geo-places:*", "geo-routes:*"],
        resources: ["*"],
      })
    );

    // Amazon Textract access (for Roots Text Analysis MCP server).
    //
    // components.yaml ships roots-text-documents with no `enabled` key, which
    // fangorn.componentEnabled reads as enabled, so this server renders in
    // every environment — not just local k3s. Without this statement the pod
    // still comes up healthy (the Textract client is constructed lazily) and
    // every tool call returns AccessDeniedException, which the tool layer
    // renders as a tidy CAPABILITY_UNAVAILABLE. Silent end to end.
    //
    // Textract has no resource-level permissions for these three actions, so
    // the grant is on `*`. (IAM5 wildcard suppressed at the stack level.)
    role.addToPrincipalPolicy(
      new iam.PolicyStatement({
        sid: "TextractDocumentAnalysis",
        effect: iam.Effect.ALLOW,
        actions: [
          "textract:AnalyzeDocument",
          "textract:StartDocumentAnalysis",
          "textract:GetDocumentAnalysis",
        ],
        resources: ["*"],
      })
    );

    return role;
  }

  /**
   * Create the db-init role — IAM database auth only.
   *
   * db-init is the one workload that acts as the master user. It logs in to the
   * CLUSTER endpoint (never the proxy) with an IAM token and nothing else: it
   * has no Secrets Manager access. The master user is IAM-only from creation
   * (MasterUserAuthenticationType=iam-db-auth in database-stack.ts).
   *
   * Separate from the platform role because that role is shared by every
   * platform pod: the master user's `rds-db:connect` belongs to db-init alone.
   */
  private createDbInitRole(
    dbCluster: rds.IDatabaseCluster,
    envConfig: EnvironmentConfig
  ): iam.Role {
    const role = this.createPodIdentityRole("db-init", envConfig);
    dbCluster.grantConnect(role, DATABASE_CONFIG.username);
    return role;
  }

  /**
   * ARN pattern of the CDK-generated master secret,
   * `fangorn-<env>-db-credentials` plus the random suffix Secrets Manager adds.
   */
  private masterSecretArnPattern(envConfig: EnvironmentConfig): string {
    const name = resourceName(envConfig.name, "db", "credentials");
    return `arn:${cdk.Aws.PARTITION}:secretsmanager:${envConfig.region}:${this.account}:secret:${name}-??????`;
  }

  /**
   * Create scoped predictor role for KServe compute endpoints.
   * Only has S3 read access to the predictor artifacts prefix — user-supplied
   * code runs in these pods so blast radius must be minimal.
   */
  private createPredictorRole(
    dataBucket: s3.IBucket,
    envConfig: EnvironmentConfig
  ): iam.Role {
    const role = this.createPodIdentityRole("predictor", envConfig);

    role.addToPrincipalPolicy(
      new iam.PolicyStatement({
        sid: "PredictorS3ReadArtifacts",
        effect: iam.Effect.ALLOW,
        actions: ["s3:GetObject", "s3:ListBucket"],
        resources: [
          dataBucket.bucketArn,
          dataBucket.arnForObjects("predictors/*"),
        ],
      })
    );

    return role;
  }

  /**
   * Create the workspace reader role and let the platform role assume it. The
   * role and its policy live in {@link WorkspaceReaderRole}.
   */
  private createWorkspaceReaderRole(
    dataBucket: s3.IBucket,
    platformRole: iam.Role,
    envConfig: EnvironmentConfig
  ): iam.Role {
    const { role } = new WorkspaceReaderRole(this, "WorkspaceReaderRole", {
      roleName: resourceName(envConfig.name, "workspace-reader"),
      bucket: dataBucket,
      trustedPrincipalArn: platformRole.roleArn,
      assumedByDescription: "the platform role",
    });

    platformRole.addToPrincipalPolicy(
      new iam.PolicyStatement({
        sid: "AssumeWorkspaceReader",
        effect: iam.Effect.ALLOW,
        actions: ["sts:AssumeRole", "sts:TagSession"],
        resources: [role.roleArn],
      })
    );

    return role;
  }

  private createExternalSecretsRole(envConfig: EnvironmentConfig): iam.Role {
    const role = this.createPodIdentityRole("eso", envConfig);

    // Wildcard so any fangorn-{env}-* secret is accessible without CDK changes.
    role.addToPrincipalPolicy(
      new iam.PolicyStatement({
        sid: "SecretsManagerRead",
        effect: iam.Effect.ALLOW,
        actions: [
          "secretsmanager:DescribeSecret",
          "secretsmanager:GetSecretValue",
        ],
        resources: [
          `arn:${cdk.Aws.PARTITION}:secretsmanager:${envConfig.region}:${this.account}:secret:fangorn-${envConfig.name}-*`,
        ],
      })
    );

    role.addToPrincipalPolicy(
      new iam.PolicyStatement({
        sid: "SSMParameterStoreRead",
        effect: iam.Effect.ALLOW,
        actions: [
          "ssm:GetParameter",
          "ssm:GetParameters",
          "ssm:GetParametersByPath",
        ],
        resources: [
          `arn:${cdk.Aws.PARTITION}:ssm:${envConfig.region}:${this.account}:parameter/fangorn/${envConfig.name}/*`,
        ],
      })
    );

    return role;
  }

  private createExternalDnsRole(
    envConfig: EnvironmentConfig
  ): iam.Role {
    const role = this.createPodIdentityRole("dns", envConfig);

    role.addToPrincipalPolicy(
      new iam.PolicyStatement({
        sid: "Route53ChangeRecords",
        effect: iam.Effect.ALLOW,
        actions: ["route53:ChangeResourceRecordSets"],
        resources: [`arn:${cdk.Aws.PARTITION}:route53:::hostedzone/*`],
      })
    );

    role.addToPrincipalPolicy(
      new iam.PolicyStatement({
        sid: "Route53ListZones",
        effect: iam.Effect.ALLOW,
        actions: [
          "route53:ListHostedZones",
          "route53:ListResourceRecordSets",
          "route53:ListTagsForResource",
        ],
        resources: ["*"],
      })
    );

    return role;
  }

  /** Create observability role for OTEL Collector. */
  private createObservabilityRole(
    envConfig: EnvironmentConfig
  ): iam.Role {
    const role = this.createPodIdentityRole("observability", envConfig);

    // Log groups are pre-created by the ObservabilityStack (one per namespace + metrics).
    // Fluent Bit creates log streams within those groups at runtime.
    // The :* suffix on the ARN covers both log group and log stream resources.
    role.addToPrincipalPolicy(
      new iam.PolicyStatement({
        sid: "CloudWatchLogs",
        effect: iam.Effect.ALLOW,
        actions: [
          "logs:CreateLogGroup",
          "logs:CreateLogStream",
          "logs:PutLogEvents",
          "logs:DescribeLogGroups",
          "logs:DescribeLogStreams",
        ],
        resources: [
          `arn:${cdk.Aws.PARTITION}:logs:${envConfig.region}:${this.account}:log-group:/fangorn/${envConfig.name}/*`,
          `arn:${cdk.Aws.PARTITION}:logs:${envConfig.region}:${this.account}:log-group:/fangorn/${envConfig.name}/*:*`,
        ],
      })
    );

    role.addToPrincipalPolicy(
      new iam.PolicyStatement({
        sid: "XRayAccess",
        effect: iam.Effect.ALLOW,
        actions: [
          "xray:PutTraceSegments",
          "xray:PutTelemetryRecords",
          "xray:GetSamplingRules",
          "xray:GetSamplingTargets",
        ],
        resources: ["*"],
      })
    );

    role.addToPrincipalPolicy(
      new iam.PolicyStatement({
        sid: "CloudWatchMetrics",
        effect: iam.Effect.ALLOW,
        actions: ["cloudwatch:PutMetricData"],
        resources: ["*"],
        conditions: {
          StringEquals: {
            "cloudwatch:namespace": `Fangorn/${envConfig.name}`,
          },
        },
      })
    );

    return role;
  }
}
