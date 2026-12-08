/**
 * ECR stack for Fangorn AWS infrastructure.
 *
 * Creates container registries for Fangorn service images and
 * Helm chart repos for both first-party and mirrored operator charts.
 */

import * as cdk from "aws-cdk-lib";
import * as ecr from "aws-cdk-lib/aws-ecr";
import { Construct } from "constructs";
import {
  PROJECT_PREFIX,
  resourceName,
  getStandardTags,
} from "../config/constants";
import { EnvironmentConfig } from "../config/environments";
import {
  operatorChartRepos,
  operatorImageRepos,
} from "../config/operator-manifests";

export interface EcrStackProps extends cdk.StackProps {
  readonly envConfig: EnvironmentConfig;
}

/** Upstream operator charts mirrored to ECR (via mirror-charts.sh), then
 * installed by install-operators.sh. Each name becomes an ECR repo
 * `fangorn-<env>-helm/<chart>` — a chart cannot be mirrored until its repo
 * exists (ECR does not auto-create on push). Sourced from
 * operator-charts.manifest (shared with mirror-charts.sh and bundle.sh),
 * plus charts pushed by other paths that still need repos:
 * - fangorn-observability: first-party chart pushed by dev-push.sh
 * - kserve: KServe v0.17+ renamed the controller chart `kserve` →
 *   `kserve-resources` (now in the manifest). The old `kserve` repo is kept so
 *   an in-flight rollback to v0.16.0 still has its repo, and so `emptyOnDelete`
 *   doesn't wipe a repo a prior release may reference. */
const OPERATOR_CHARTS = [
  ...operatorChartRepos(),
  "fangorn-observability",
  "kserve",
];

/** First-party charts besides `fangorn` itself. bundle.sh packages every chart
 * under helm/ and install.sh pushes all of them, so each needs a repo here or
 * an air-gapped load fails mid-push on the first one CDK never created.
 * - fangorn-dev: renamed fangorn-data. Its repo (same logical ID) is kept, like
 *   `kserve` above: a bundle built before the rename still packages fangorn-dev,
 *   and install.sh refuses a load with any chart it cannot push, so dropping the
 *   repo would break rolling back to that bundle (and `emptyOnDelete` would
 *   wipe what a prior release pushed). */
const FIRST_PARTY_CHARTS = [
  { chart: "fangorn-gateway", id: "GatewayHelmRepo" },
  { chart: "fangorn-auth", id: "AuthHelmRepo" },
  { chart: "fangorn-data", id: "DataHelmRepo" },
  { chart: "fangorn-dev", id: "DevHelmRepo" },
];

/** Upstream operator container images mirrored to ECR via
 * mirror-base-images.sh (connected) or bundle.sh/install.sh (air-gapped).
 * Sourced from operator-images.manifest — the same file those scripts loop
 * over — so repo creation can't drift from what gets pushed — plus retired
 * images whose repos are kept, like `kserve` and `fangorn-dev` above:
 * - aws-observability/aws-for-fluent-bit: the image of the hand-written
 *   fluent-bit DaemonSet the Fluent Operator replaced. Its old pods keep
 *   pulling from this repo until the observability deploy (which runs after
 *   CDK) replaces them, and a rollback pulls from it again, so dropping it
 *   (same logical ID kept) would let `emptyOnDelete` wipe their image. */
const OPERATOR_IMAGES = [
  ...operatorImageRepos(),
  "aws-observability/aws-for-fluent-bit",
];

export class EcrStack extends cdk.Stack {
  public readonly pythonRepo: ecr.IRepository;
  public readonly uiRepo: ecr.IRepository;
  public readonly helmRepo: ecr.IRepository;

  constructor(scope: Construct, id: string, props: EcrStackProps) {
    super(scope, id, props);

    const { envConfig } = props;

    // Dev environments use mutable tags for 'latest' workflow
    // Production uses immutable tags for audit trail
    const tagMutability = envConfig.isProduction
      ? ecr.TagMutability.IMMUTABLE
      : ecr.TagMutability.MUTABLE;

    // Python services repository (warden, xylem, entmoot, roots)
    const pythonRepo = new ecr.Repository(this, "PythonRepo", {
      repositoryName: resourceName(envConfig.name, "python"),
      imageScanOnPush: true,
      imageTagMutability: tagMutability,
      encryption: ecr.RepositoryEncryption.AES_256,
      removalPolicy: envConfig.isProduction
        ? cdk.RemovalPolicy.RETAIN
        : cdk.RemovalPolicy.DESTROY,
      emptyOnDelete: !envConfig.isProduction,
      lifecycleRules: [
        {
          description: "Delete untagged images after 1 day",
          maxImageAge: cdk.Duration.days(1),
          rulePriority: 1,
          tagStatus: ecr.TagStatus.UNTAGGED,
        },
        {
          description: "Keep last 30 images",
          maxImageCount: 30,
          rulePriority: 2,
          tagStatus: ecr.TagStatus.ANY,
        },
      ],
    });

    // Flink streaming repository (streaming ingest)
    new ecr.Repository(this, "FlinkRepo", {
      repositoryName: resourceName(envConfig.name, "flink"),
      imageScanOnPush: true,
      imageTagMutability: tagMutability,
      encryption: ecr.RepositoryEncryption.AES_256,
      removalPolicy: envConfig.isProduction
        ? cdk.RemovalPolicy.RETAIN
        : cdk.RemovalPolicy.DESTROY,
      emptyOnDelete: !envConfig.isProduction,
      lifecycleRules: [
        {
          description: "Delete untagged images after 1 day",
          maxImageAge: cdk.Duration.days(1),
          rulePriority: 1,
          tagStatus: ecr.TagStatus.UNTAGGED,
        },
        {
          description: "Keep last 30 images",
          maxImageCount: 30,
          rulePriority: 2,
          tagStatus: ecr.TagStatus.ANY,
        },
      ],
    });

    // Spark repository (PySpark Iceberg compaction jobs)
    new ecr.Repository(this, "SparkRepo", {
      repositoryName: resourceName(envConfig.name, "spark"),
      imageScanOnPush: true,
      imageTagMutability: tagMutability,
      encryption: ecr.RepositoryEncryption.AES_256,
      removalPolicy: envConfig.isProduction
        ? cdk.RemovalPolicy.RETAIN
        : cdk.RemovalPolicy.DESTROY,
      emptyOnDelete: !envConfig.isProduction,
      lifecycleRules: [
        {
          description: "Delete untagged images after 1 day",
          maxImageAge: cdk.Duration.days(1),
          rulePriority: 1,
          tagStatus: ecr.TagStatus.UNTAGGED,
        },
        {
          description: "Keep last 30 images",
          maxImageCount: 30,
          rulePriority: 2,
          tagStatus: ecr.TagStatus.ANY,
        },
      ],
    });

    // Predictor repository (slim image for ml.deploy() compute endpoints)
    new ecr.Repository(this, "PredictorRepo", {
      repositoryName: resourceName(envConfig.name, "predictor"),
      imageScanOnPush: true,
      imageTagMutability: tagMutability,
      encryption: ecr.RepositoryEncryption.AES_256,
      removalPolicy: envConfig.isProduction
        ? cdk.RemovalPolicy.RETAIN
        : cdk.RemovalPolicy.DESTROY,
      emptyOnDelete: !envConfig.isProduction,
      lifecycleRules: [
        {
          description: "Delete untagged images after 1 day",
          maxImageAge: cdk.Duration.days(1),
          rulePriority: 1,
          tagStatus: ecr.TagStatus.UNTAGGED,
        },
        {
          description: "Keep last 30 images",
          maxImageCount: 30,
          rulePriority: 2,
          tagStatus: ecr.TagStatus.ANY,
        },
      ],
    });

    // Eval harness repository (python image + packages/tests/eval, run as the
    // scheduled eval sweep Job). Fewer images kept: one per sweep, not per merge.
    new ecr.Repository(this, "EvalRepo", {
      repositoryName: resourceName(envConfig.name, "eval"),
      imageScanOnPush: true,
      imageTagMutability: tagMutability,
      encryption: ecr.RepositoryEncryption.AES_256,
      removalPolicy: envConfig.isProduction
        ? cdk.RemovalPolicy.RETAIN
        : cdk.RemovalPolicy.DESTROY,
      emptyOnDelete: !envConfig.isProduction,
      lifecycleRules: [
        {
          description: "Delete untagged images after 1 day",
          maxImageAge: cdk.Duration.days(1),
          rulePriority: 1,
          tagStatus: ecr.TagStatus.UNTAGGED,
        },
        {
          description: "Keep last 10 images",
          maxImageCount: 10,
          rulePriority: 2,
          tagStatus: ecr.TagStatus.ANY,
        },
      ],
    });

    const uiRepo = new ecr.Repository(this, "UiRepo", {
      repositoryName: resourceName(envConfig.name, "ui"),
      imageScanOnPush: true,
      imageTagMutability: tagMutability,
      encryption: ecr.RepositoryEncryption.AES_256,
      removalPolicy: envConfig.isProduction
        ? cdk.RemovalPolicy.RETAIN
        : cdk.RemovalPolicy.DESTROY,
      emptyOnDelete: !envConfig.isProduction,
      lifecycleRules: [
        {
          description: "Delete untagged images after 1 day",
          maxImageAge: cdk.Duration.days(1),
          rulePriority: 1,
          tagStatus: ecr.TagStatus.UNTAGGED,
        },
        {
          description: "Keep last 30 images",
          maxImageCount: 30,
          rulePriority: 2,
          tagStatus: ecr.TagStatus.ANY,
        },
      ],
    });

    // First-party Helm chart repos — one per chart bundle.sh packages.
    const helmRepo = this.createHelmChartRepo(
      "HelmRepo",
      "fangorn",
      envConfig,
      tagMutability
    );

    for (const { id, chart } of FIRST_PARTY_CHARTS) {
      this.createHelmChartRepo(id, chart, envConfig, tagMutability);
    }

    // Operator chart repos — mirrored from upstream registries via mirror-charts.sh
    for (const chart of OPERATOR_CHARTS) {
      const id = chart
        .split("-")
        .map((s) => s.charAt(0).toUpperCase() + s.slice(1))
        .join("");
      this.createHelmChartRepo(
        `${id}HelmRepo`,
        chart,
        envConfig,
        tagMutability
      );
    }

    // Operator container image repos — mirrored from Docker Hub via mirror-base-images.sh
    for (const image of OPERATOR_IMAGES) {
      const id = image
        .split("/")
        .map((s) => s.charAt(0).toUpperCase() + s.slice(1))
        .join("");
      this.createOperatorImageRepo(
        `${id}ImageRepo`,
        image,
        envConfig,
        tagMutability
      );
    }

    cdk.Tags.of(this).add("Component", "ecr");
    Object.entries(getStandardTags(envConfig.name)).forEach(([key, value]) => {
      cdk.Tags.of(this).add(key, value);
    });

    this.pythonRepo = pythonRepo;
    this.uiRepo = uiRepo;
    this.helmRepo = helmRepo;

    new cdk.CfnOutput(this, "PythonRepoUri", {
      value: pythonRepo.repositoryUri,
      description: "Python services ECR repository URI",
      exportName: `${envConfig.name}-ecr-python-uri`,
    });

    new cdk.CfnOutput(this, "UiRepoUri", {
      value: uiRepo.repositoryUri,
      description: "UI ECR repository URI",
      exportName: `${envConfig.name}-ecr-ui-uri`,
    });

    new cdk.CfnOutput(this, "HelmRepoUri", {
      value: helmRepo.repositoryUri,
      description: "Helm charts ECR repository URI (OCI)",
      exportName: `${envConfig.name}-ecr-helm-uri`,
    });
  }

  private createHelmChartRepo(
    id: string,
    chartName: string,
    envConfig: EnvironmentConfig,
    tagMutability: ecr.TagMutability
  ): ecr.Repository {
    return new ecr.Repository(this, id, {
      repositoryName: `${resourceName(envConfig.name, "helm")}/${chartName}`,
      imageScanOnPush: false,
      imageTagMutability: tagMutability,
      encryption: ecr.RepositoryEncryption.AES_256,
      removalPolicy: envConfig.isProduction
        ? cdk.RemovalPolicy.RETAIN
        : cdk.RemovalPolicy.DESTROY,
      emptyOnDelete: !envConfig.isProduction,
      lifecycleRules: [
        {
          description: "Keep last 50 chart versions",
          maxImageCount: 50,
          rulePriority: 1,
          tagStatus: ecr.TagStatus.ANY,
        },
      ],
    });
  }

  private createOperatorImageRepo(
    id: string,
    imagePath: string,
    envConfig: EnvironmentConfig,
    tagMutability: ecr.TagMutability
  ): ecr.Repository {
    return new ecr.Repository(this, id, {
      repositoryName: `${PROJECT_PREFIX}-${envConfig.name}/${imagePath}`,
      imageScanOnPush: true,
      imageTagMutability: tagMutability,
      encryption: ecr.RepositoryEncryption.AES_256,
      removalPolicy: envConfig.isProduction
        ? cdk.RemovalPolicy.RETAIN
        : cdk.RemovalPolicy.DESTROY,
      emptyOnDelete: !envConfig.isProduction,
      lifecycleRules: [
        {
          // Untagged manifests are unreferenced by any deploy and only serve to
          // accumulate AWS Inspector "OS updates required" findings at rest.
          // Expire them promptly (mirrors the app-image repos above).
          description: "Delete untagged images after 1 day",
          maxImageAge: cdk.Duration.days(1),
          rulePriority: 1,
          tagStatus: ecr.TagStatus.UNTAGGED,
        },
        {
          description: "Keep last 10 image versions",
          maxImageCount: 10,
          rulePriority: 2,
          tagStatus: ecr.TagStatus.ANY,
        },
      ],
    });
  }
}
