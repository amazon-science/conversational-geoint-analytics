/**
 * Database stack for Fangorn AWS infrastructure.
 *
 * Creates an Aurora PostgreSQL Serverless v2 cluster with:
 * - Private subnet placement
 * - Secrets Manager for credentials
 * - Security group for EKS access
 * - Auto-scaling capacity (1-8 ACU dev, 4-24 ACU prod)
 */

import * as cdk from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as iam from "aws-cdk-lib/aws-iam";
import * as rds from "aws-cdk-lib/aws-rds";
import * as secretsmanager from "aws-cdk-lib/aws-secretsmanager";
import * as ssm from "aws-cdk-lib/aws-ssm";
import { Construct } from "constructs";
import {
  DATABASE_CONFIG,
  DB_PASSWORD_AUTH_PROXY_USERS,
  DB_PROXY_SERVICE_USERS,
  resourceName,
  getStandardTags,
  SSM_PATHS,
} from "../config/constants";
import { EnvironmentConfig } from "../config/environments";

/**
 * Turn a `db.<family>.<size>` instance class string into an `ec2.InstanceType`.
 *
 * RDS instance classes carry a `db.` prefix that `ec2.InstanceType` does not
 * use; everything after it (`r6g.large`) is a standard EC2 instance type. This
 * keeps the config surface expressed in the RDS vocabulary an operator expects
 * (`db.r6g.large`) while handing CDK the shape it wants.
 */
function dbInstanceTypeFromClass(instanceClass: string): ec2.InstanceType {
  const withoutPrefix = instanceClass.replace(/^db\./, "");
  return new ec2.InstanceType(withoutPrefix);
}

export interface DatabaseStackProps extends cdk.StackProps {
  readonly envConfig: EnvironmentConfig;
  readonly vpc: ec2.IVpc;
}

export class DatabaseStack extends cdk.Stack {
  public readonly cluster: rds.IDatabaseCluster;
  public readonly securityGroup: ec2.ISecurityGroup;
  public readonly connectionEndpoint: string;
  public readonly proxyEndpoint?: string;
  public readonly proxy?: rds.DatabaseProxy;

  constructor(scope: Construct, id: string, props: DatabaseStackProps) {
    super(scope, id, props);

    const { envConfig, vpc } = props;

    // Serverless v2 capacity is resolved in the config layer (deployment-config
    // override → tier default), so the stack just reads it.
    const minCapacity = envConfig.dbMinCapacity;
    const maxCapacity = envConfig.dbMaxCapacity;

    // Database capacity is a config choice. Provisioned Aurora instances are the
    // portable alternative where Serverless v2 is unavailable; the writer (and
    // prod reader) become fixed-size instances of the configured class instead
    // of auto-scaling ACUs. Everything else about the cluster is identical.
    const provisioned = envConfig.databaseMode === "aurora-provisioned";
    const instanceClass = envConfig.dbProvisionedInstanceClass;
    const makeWriter = () =>
      provisioned
        ? rds.ClusterInstance.provisioned("writer", {
            instanceType: dbInstanceTypeFromClass(instanceClass),
            enablePerformanceInsights: true,
            performanceInsightRetention: envConfig.isProduction
              ? rds.PerformanceInsightRetention.MONTHS_1
              : rds.PerformanceInsightRetention.DEFAULT,
          })
        : rds.ClusterInstance.serverlessV2("writer", {
            enablePerformanceInsights: true,
            performanceInsightRetention: envConfig.isProduction
              ? rds.PerformanceInsightRetention.MONTHS_1
              : rds.PerformanceInsightRetention.DEFAULT,
          });
    const makeReader = () =>
      provisioned
        ? rds.ClusterInstance.provisioned("reader", {
            instanceType: dbInstanceTypeFromClass(instanceClass),
            enablePerformanceInsights: true,
            performanceInsightRetention: rds.PerformanceInsightRetention.MONTHS_1,
          })
        : rds.ClusterInstance.serverlessV2("reader", {
            scaleWithWriter: true,
            enablePerformanceInsights: true,
            performanceInsightRetention: rds.PerformanceInsightRetention.MONTHS_1,
          });

    const dbSecurityGroup = new ec2.SecurityGroup(this, "DbSecurityGroup", {
      vpc,
      securityGroupName: resourceName(envConfig.name, "db", "sg"),
      description: "Security group for Fangorn Aurora cluster",
      allowAllOutbound: false,
    });

    // IAM database auth needs the proxy: with it off there is nothing to
    // IAM-authenticate to. Everything below that depends on the auth mode keys
    // off this one value, which is also what the SSM toggle publishes.
    const effectiveIamAuth = envConfig.dbProxyEnabled && envConfig.dbIamAuth;

    // Master credentials.
    //
    // Password auth: CDK generates the master password into this secret, and
    // the platform reads it (db-init's superuser DSN, the Iceberg catalog).
    //
    // IAM auth: the master user has no password at all. The cluster sets
    // MasterUserAuthenticationType=iam-db-auth (below), so Aurora makes the
    // master user an `rds_iam` member itself and stores no credential
    // anywhere: no CDK secret, no Aurora-managed one.
    const dbSecret = effectiveIamAuth
      ? undefined
      : new secretsmanager.Secret(this, "DbSecret", {
          secretName: resourceName(envConfig.name, "db", "credentials"),
          description: "Fangorn database credentials",
          generateSecretString: {
            secretStringTemplate: JSON.stringify({
              username: DATABASE_CONFIG.username,
            }),
            generateStringKey: "password",
            excludePunctuation: true,
            passwordLength: 32,
          },
        });

    // `rds.force_ssl` enforces TLS at the engine for every connection. With the
    // RDS Proxy disabled (dbProxyEnabled=false) nothing else requires TLS, so
    // without this services would connect in plaintext. On in both topologies.
    const parameterGroup = new rds.ParameterGroup(this, "DbParameterGroup", {
      engine: rds.DatabaseClusterEngine.auroraPostgres({
        version: rds.AuroraPostgresEngineVersion.VER_17_7,
      }),
      description: "Fangorn Aurora PostgreSQL parameter group",
      parameters: {
        "log_statement": "ddl",
        "log_min_duration_statement": "1000",
        "shared_preload_libraries": "pg_stat_statements",
        "rds.force_ssl": "1",
      },
    });

    const dbCluster = new rds.DatabaseCluster(this, "Database", {
      clusterIdentifier: resourceName(envConfig.name, "db"),
      engine: rds.DatabaseClusterEngine.auroraPostgres({
        version: rds.AuroraPostgresEngineVersion.VER_17_7,
      }),
      // Serverless capacity bounds are inert for a provisioned cluster, but
      // harmless to leave set — CDK ignores them when the instances are
      // provisioned.
      serverlessV2MinCapacity: minCapacity,
      serverlessV2MaxCapacity: maxCapacity,
      writer: makeWriter(),
      readers: envConfig.isProduction ? [makeReader()] : undefined,
      vpc,
      vpcSubnets: { subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS },
      securityGroups: [dbSecurityGroup],
      ...(dbSecret
        ? { credentials: rds.Credentials.fromSecret(dbSecret) }
        : {
            // manageMasterUserPassword is only how the construct is told not
            // to generate a secret; the override below removes it from the
            // template in favour of IAM master-user authentication.
            credentials: rds.Credentials.fromUsername(DATABASE_CONFIG.username),
            manageMasterUserPassword: true,
          }),
      defaultDatabaseName: DATABASE_CONFIG.databaseName,
      port: DATABASE_CONFIG.port,
      storageEncrypted: true,
      iamAuthentication: true,
      removalPolicy: envConfig.isProduction
        ? cdk.RemovalPolicy.RETAIN
        : envConfig.tier === "integ"
          ? cdk.RemovalPolicy.SNAPSHOT
          : cdk.RemovalPolicy.DESTROY,
      backup: {
        retention: cdk.Duration.days(envConfig.dbBackupRetentionDays),
      },
      parameterGroup,
      cloudwatchLogsExports: ["postgresql"],
    });

    if (!dbSecret) {
      // The construct has no property for this yet (aws-cdk-lib 2.270), so set
      // it on the L1 resource. It is an in-place update on an existing cluster.
      const cfnCluster = dbCluster.node.defaultChild as rds.CfnDBCluster;
      cfnCluster.addPropertyDeletionOverride("ManageMasterUserPassword");
      cfnCluster.addPropertyOverride("MasterUserAuthenticationType", "iam-db-auth");
    }

    // RDS Proxy — connection multiplexing. Optional (dbProxyEnabled): where the
    // proxy is unavailable or unwanted, services connect to the cluster
    // endpoint directly. TLS is then enforced at the engine (rds.force_ssl=1
    // above) rather than by the proxy, and DSNs use sslmode=require — see
    // ssm-helpers.sh, which keys off the proxy-endpoint parameter this block
    // publishes only when the proxy exists.
    if (envConfig.dbProxyEnabled) {
      const proxySecurityGroup = new ec2.SecurityGroup(this, "ProxySecurityGroup", {
        vpc,
        securityGroupName: resourceName(envConfig.name, "db-proxy", "sg"),
        description: "Security group for Fangorn RDS Proxy",
        allowAllOutbound: false,
      });

      proxySecurityGroup.addIngressRule(
        ec2.Peer.ipv4(vpc.vpcCidrBlock),
        ec2.Port.tcp(DATABASE_CONFIG.port),
        "Allow PostgreSQL access from VPC (EKS pods)"
      );

      proxySecurityGroup.addEgressRule(
        dbSecurityGroup,
        ec2.Port.tcp(DATABASE_CONFIG.port),
        "Allow proxy to connect to Aurora"
      );
      dbSecurityGroup.addIngressRule(
        proxySecurityGroup,
        ec2.Port.tcp(DATABASE_CONFIG.port),
        "Allow RDS Proxy connections"
      );

      // Client-to-proxy and proxy-to-Aurora authentication are ONE choice.
      //
      // IAM auth (review/integ): end-to-end IAM. Clients present an IAM token
      // to the proxy, and the proxy presents one to Aurora, so there is no
      // Secrets Manager secret in the auth list and no password anywhere in
      // the path. The proxy gets an explicit role because that is what holds
      // the rds-db:connect grants — the role CDK creates by default exists
      // only to read the secrets an IAM-auth proxy does not have.
      //
      // Password auth (dev/prod): the proxy authenticates each user with a
      // Secrets Manager secret, and db-init keeps the Postgres passwords in
      // step with those secrets on every deploy.
      type ProxyAuthProps = Pick<
        rds.DatabaseProxyProps,
        "secrets" | "role" | "defaultAuthScheme" | "iamAuth"
      >;
      let proxyAuth: ProxyAuthProps;

      // `dbSecret` exists exactly when IAM auth is off (see effectiveIamAuth),
      // so branching on it keeps this choice and the secret's existence one
      // decision.
      if (!dbSecret) {
        const proxyRole = new iam.Role(this, "DbProxyRole", {
          roleName: resourceName(envConfig.name, "db-proxy", "role"),
          assumedBy: new iam.ServicePrincipal("rds.amazonaws.com"),
          description: "RDS Proxy role for IAM authentication to Aurora",
        });
        // The proxy authenticates to Aurora as each service user with an IAM
        // token of its own, so it needs rds-db:connect on the CLUSTER's dbuser
        // ARNs (the client-side grant on the proxy lives in eks-stack.ts).
        for (const username of DB_PROXY_SERVICE_USERS) {
          dbCluster.grantConnect(proxyRole, username);
        }
        proxyAuth = {
          role: proxyRole,
          defaultAuthScheme: rds.DefaultAuthScheme.IAM_AUTH,
        };
      } else {
        // Per-service credentials for RDS Proxy — the proxy needs Secrets
        // Manager secrets for each DB user it will authenticate. The db-init
        // job updates these passwords on each deploy to keep them in sync.
        const serviceSecrets = DB_PASSWORD_AUTH_PROXY_USERS.map((username) => {
          return new secretsmanager.Secret(this, `DbSecret-${username}`, {
            secretName: resourceName(envConfig.name, "db", username.replace("_", "-")),
            description: `Database credentials for ${username}`,
            generateSecretString: {
              secretStringTemplate: JSON.stringify({ username }),
              generateStringKey: "password",
              excludePunctuation: true,
              passwordLength: 32,
            },
          });
        });
        proxyAuth = { secrets: [dbSecret, ...serviceSecrets], iamAuth: false };
      }

      const proxy = new rds.DatabaseProxy(this, "DbProxy", {
        proxyTarget: rds.ProxyTarget.fromCluster(dbCluster),
        vpc,
        vpcSubnets: { subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS },
        securityGroups: [proxySecurityGroup],
        dbProxyName: resourceName(envConfig.name, "db-proxy"),
        requireTLS: true,
        idleClientTimeout: cdk.Duration.minutes(5),
        ...proxyAuth,
      });

      this.proxy = proxy;
      this.proxyEndpoint = proxy.endpoint;

      new ssm.StringParameter(this, "SsmDatabaseProxyEndpoint", {
        parameterName: SSM_PATHS.databaseProxyEndpoint(envConfig.name),
        stringValue: proxy.endpoint,
        description: "RDS Proxy endpoint",
      });

      new cdk.CfnOutput(this, "DbProxyEndpoint", {
        value: proxy.endpoint,
        description: "RDS Proxy endpoint",
        exportName: `${envConfig.name}-db-proxy-endpoint`,
      });
    }

    // Publish the IAM-auth toggle regardless of proxy topology so the deploy
    // chain (ssm-helpers.sh → envsubst → Helm values / ExternalSecrets) drives
    // pod auth mode from a single source of truth.
    new ssm.StringParameter(this, "SsmDatabaseIamAuth", {
      parameterName: SSM_PATHS.databaseIamAuth(envConfig.name),
      stringValue: String(effectiveIamAuth),
      description: "Whether platform services authenticate via IAM DB auth",
    });

    cdk.Tags.of(this).add("Component", "database");
    Object.entries(getStandardTags(envConfig.name)).forEach(([key, value]) => {
      cdk.Tags.of(this).add(key, value);
    });

    this.cluster = dbCluster;
    this.securityGroup = dbSecurityGroup;
    this.connectionEndpoint = dbCluster.clusterEndpoint.hostname;

    new cdk.CfnOutput(this, "DbEndpoint", {
      value: dbCluster.clusterEndpoint.hostname,
      description: "Database cluster endpoint (writer)",
      exportName: `${envConfig.name}-db-endpoint`,
    });

    new cdk.CfnOutput(this, "DbReaderEndpoint", {
      value: dbCluster.clusterReadEndpoint.hostname,
      description: "Database cluster reader endpoint",
      exportName: `${envConfig.name}-db-reader-endpoint`,
    });

    if (dbSecret) {
      new cdk.CfnOutput(this, "DbSecretArn", {
        value: dbSecret.secretArn,
        description: "Database credentials secret ARN",
        exportName: `${envConfig.name}-db-secret-arn`,
      });
    }

    new cdk.CfnOutput(this, "DbSecurityGroupId", {
      value: dbSecurityGroup.securityGroupId,
      description: "Database security group ID",
      exportName: `${envConfig.name}-db-sg-id`,
    });

    // SSM Parameters for ExternalSecrets consumption
    new ssm.StringParameter(this, "SsmDatabaseEndpoint", {
      parameterName: SSM_PATHS.databaseEndpoint(envConfig.name),
      stringValue: dbCluster.clusterEndpoint.hostname,
      description: "Database cluster endpoint (writer)",
    });

    new ssm.StringParameter(this, "SsmDatabaseReaderEndpoint", {
      parameterName: SSM_PATHS.databaseReaderEndpoint(envConfig.name),
      stringValue: dbCluster.clusterReadEndpoint.hostname,
      description: "Database cluster reader endpoint",
    });

    new ssm.StringParameter(this, "SsmDatabasePort", {
      parameterName: SSM_PATHS.databasePort(envConfig.name),
      stringValue: DATABASE_CONFIG.port.toString(),
      description: "Database port",
    });

    new ssm.StringParameter(this, "SsmDatabaseName", {
      parameterName: SSM_PATHS.databaseName(envConfig.name),
      stringValue: DATABASE_CONFIG.databaseName,
      description: "Database name",
    });

    // Under IAM auth nothing reads the master secret, so its ARN is not
    // published.
    if (dbSecret) {
      new ssm.StringParameter(this, "SsmDatabaseSecretArn", {
        parameterName: SSM_PATHS.databaseSecretArn(envConfig.name),
        stringValue: dbSecret.secretArn,
        description: "Database credentials secret ARN",
      });
    }

  }
}
