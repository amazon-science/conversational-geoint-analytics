/**
 * Storage stack for Fangorn AWS infrastructure.
 *
 * Creates S3 buckets for:
 * - Data storage (geospatial datasets, query results)
 * - Artifacts (build outputs, backups)
 * - Eval history (scheduled eval sweep results; integ/prod only)
 */

import * as cdk from "aws-cdk-lib";
import * as kms from "aws-cdk-lib/aws-kms";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as ssm from "aws-cdk-lib/aws-ssm";
import { Construct } from "constructs";
import {
  resourceName,
  getStandardTags,
  S3_BUCKETS,
  SSM_PATHS,
} from "../config/constants";
import { EnvironmentConfig } from "../config/environments";
import {
  evalHistoryBucketName,
  hasEvalHistoryBucket,
} from "../config/eval-history";

/**
 * Origins allowed to make browser requests (presigned upload PUTs and download
 * GETs) against the data bucket.
 *
 * Review environments allow any origin. Their UI is reached at the gateway
 * load balancer's own hostname (`http://<nlb-hostname>:3000`, see
 * `discover-endpoint.sh`), which Kubernetes assigns after this stack deploys,
 * and their `domainName` is a placeholder no browser ever loads — so a rule
 * naming it refused every upload. This is the bucket-side counterpart of
 * `cors.allowAll` in `clusters/review/values.yaml`. CORS is not the bucket's
 * access control: public access is blocked and each request must carry a
 * presigned signature, so `*` admits no request that lacks one.
 *
 * Every other environment is served at its domain over TLS.
 */
export function dataBucketCorsOrigins(envConfig: EnvironmentConfig): string[] {
  return envConfig.name.startsWith("review")
    ? ["*"]
    : [`https://${envConfig.domainName}`];
}

export interface StorageStackProps extends cdk.StackProps {
  readonly envConfig: EnvironmentConfig;
}

export class StorageStack extends cdk.Stack {
  public readonly dataBucket: s3.IBucket;
  public readonly artifactsBucket: s3.IBucket;
  public readonly evalHistoryBucket?: s3.IBucket;
  public readonly tokenEncryptionKey: kms.IKey;

  constructor(scope: Construct, id: string, props: StorageStackProps) {
    super(scope, id, props);

    const { envConfig } = props;

    const dataBucket = new s3.Bucket(this, "DataBucket", {
      bucketName: resourceName(envConfig.name, S3_BUCKETS.data),
      encryption: s3.BucketEncryption.S3_MANAGED,
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      enforceSSL: true,
      versioned: envConfig.isProduction,
      removalPolicy: envConfig.isProduction
        ? cdk.RemovalPolicy.RETAIN
        : cdk.RemovalPolicy.DESTROY,
      autoDeleteObjects: !envConfig.isProduction,
      lifecycleRules: [
        {
          id: "cleanup-incomplete-uploads",
          abortIncompleteMultipartUploadAfter: cdk.Duration.days(7),
        },
        {
          id: "transition-to-ia",
          transitions: [
            {
              storageClass: s3.StorageClass.INFREQUENT_ACCESS,
              transitionAfter: cdk.Duration.days(90),
            },
          ],
        },
      ],
      cors: [
        {
          allowedMethods: [
            s3.HttpMethods.GET,
            s3.HttpMethods.PUT,
            s3.HttpMethods.POST,
          ],
          allowedOrigins: dataBucketCorsOrigins(envConfig),
          allowedHeaders: ["*"],
          maxAge: 3000,
        },
      ],
      intelligentTieringConfigurations: [
        {
          name: "auto-tier",
          archiveAccessTierTime: cdk.Duration.days(90),
          deepArchiveAccessTierTime: cdk.Duration.days(180),
        },
      ],
    });

    const artifactsBucket = new s3.Bucket(this, "ArtifactsBucket", {
      bucketName: resourceName(envConfig.name, S3_BUCKETS.artifacts),
      encryption: s3.BucketEncryption.S3_MANAGED,
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      enforceSSL: true,
      versioned: false,
      removalPolicy: envConfig.isProduction
        ? cdk.RemovalPolicy.RETAIN
        : cdk.RemovalPolicy.DESTROY,
      autoDeleteObjects: !envConfig.isProduction,
      lifecycleRules: [
        {
          id: "cleanup-old-artifacts",
          expiration: cdk.Duration.days(envConfig.isProduction ? 365 : 30),
        },
        {
          id: "cleanup-incomplete-uploads",
          abortIncompleteMultipartUploadAfter: cdk.Duration.days(1),
        },
      ],
    });

    cdk.Tags.of(this).add("Component", "storage");
    Object.entries(getStandardTags(envConfig.name)).forEach(([key, value]) => {
      cdk.Tags.of(this).add(key, value);
    });

    // Eval history is the long-term record of scheduled eval sweeps — the trend
    // line that outlives MLflow schema resets and environment rebuilds. It is
    // RETAIN and versioned in every tier that has it (unlike the data and
    // artifacts buckets, which only retain in prod) because losing it loses the
    // drift baseline, not reproducible data.
    if (hasEvalHistoryBucket(envConfig)) {
      this.evalHistoryBucket = new s3.Bucket(this, "EvalHistoryBucket", {
        bucketName: evalHistoryBucketName(envConfig),
        // SSE-KMS with the AWS-managed aws/s3 key: satisfies NIST S3 KMS
        // encryption without a customer key policy to maintain, and the bucket
        // key keeps KMS request volume (and cost) negligible.
        encryption: s3.BucketEncryption.KMS_MANAGED,
        bucketKeyEnabled: true,
        blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
        enforceSSL: true,
        versioned: true,
        removalPolicy: cdk.RemovalPolicy.RETAIN,
        autoDeleteObjects: false,
        lifecycleRules: [
          {
            id: "cleanup-incomplete-uploads",
            abortIncompleteMultipartUploadAfter: cdk.Duration.days(1),
          },
          {
            id: "expire-noncurrent-versions",
            noncurrentVersionExpiration: cdk.Duration.days(90),
          },
          {
            id: "transition-to-ia",
            transitions: [
              {
                storageClass: s3.StorageClass.INFREQUENT_ACCESS,
                transitionAfter: cdk.Duration.days(90),
              },
            ],
          },
        ],
      });

      new cdk.CfnOutput(this, "EvalHistoryBucketName", {
        value: this.evalHistoryBucket.bucketName,
        description: "Eval history bucket name",
        exportName: `${envConfig.name}-eval-history-bucket`,
      });

      // The sweep and trend-check CI jobs read the name from here, so pointing
      // them at a tier without the bucket fails fast instead of at S3.
      new ssm.StringParameter(this, "SsmS3EvalHistoryBucket", {
        parameterName: SSM_PATHS.s3EvalHistoryBucket(envConfig.name),
        stringValue: this.evalHistoryBucket.bucketName,
        description: "S3 eval history bucket name",
      });
    }

    const tokenEncryptionKey = new kms.Key(this, "TokenEncryptionKey", {
      alias: resourceName(envConfig.name, "token-encryption"),
      description: "KMS key for encrypting OAuth tokens at rest",
      enableKeyRotation: true,
      removalPolicy: envConfig.isProduction
        ? cdk.RemovalPolicy.RETAIN
        : cdk.RemovalPolicy.DESTROY,
    });

    this.dataBucket = dataBucket;
    this.artifactsBucket = artifactsBucket;
    this.tokenEncryptionKey = tokenEncryptionKey;

    new cdk.CfnOutput(this, "DataBucketName", {
      value: dataBucket.bucketName,
      description: "Data bucket name",
      exportName: `${envConfig.name}-data-bucket`,
    });

    new cdk.CfnOutput(this, "DataBucketArn", {
      value: dataBucket.bucketArn,
      description: "Data bucket ARN",
      exportName: `${envConfig.name}-data-bucket-arn`,
    });

    new cdk.CfnOutput(this, "ArtifactsBucketName", {
      value: artifactsBucket.bucketName,
      description: "Artifacts bucket name",
      exportName: `${envConfig.name}-artifacts-bucket`,
    });

    // SSM Parameters for ExternalSecrets consumption
    new ssm.StringParameter(this, "SsmS3DataBucket", {
      parameterName: SSM_PATHS.s3DataBucket(envConfig.name),
      stringValue: dataBucket.bucketName,
      description: "S3 data bucket name",
    });

    new ssm.StringParameter(this, "SsmS3ArtifactsBucket", {
      parameterName: SSM_PATHS.s3ArtifactsBucket(envConfig.name),
      stringValue: artifactsBucket.bucketName,
      description: "S3 artifacts bucket name",
    });

    new ssm.StringParameter(this, "SsmS3Region", {
      parameterName: SSM_PATHS.s3Region(envConfig.name),
      stringValue: envConfig.region,
      description: "S3 region",
    });

    new ssm.StringParameter(this, "SsmTokenEncryptionKeyArn", {
      parameterName: SSM_PATHS.tokenEncryptionKeyArn(envConfig.name),
      stringValue: tokenEncryptionKey.keyArn,
      description: "KMS key ARN for token encryption",
    });

    new cdk.CfnOutput(this, "TokenEncryptionKeyArn", {
      value: tokenEncryptionKey.keyArn,
      description: "Token encryption KMS key ARN",
    });
  }
}
