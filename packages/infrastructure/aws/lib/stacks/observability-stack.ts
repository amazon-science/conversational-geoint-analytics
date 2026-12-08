/**
 * Observability stack for Fangorn AWS infrastructure.
 *
 * Creates CloudWatch log groups (one per namespace) with tier-based retention,
 * SNS topic for alarm notifications, and basic health alarms.
 *
 * Log hierarchy:
 *   /fangorn/{env}/{namespace}/{service}/{pod-name}
 *   - Log group per namespace (retention controlled by CDK)
 *   - Log stream per service/pod (created by Fluent Bit at runtime)
 */

import * as cdk from "aws-cdk-lib";
import * as logs from "aws-cdk-lib/aws-logs";
import * as sns from "aws-cdk-lib/aws-sns";
import * as ssm from "aws-cdk-lib/aws-ssm";
import { Construct } from "constructs";
import {
  resourceName,
  getStandardTags,
  SSM_PATHS,
  K8S_NAMESPACE,
  K8S_INFRA_NAMESPACE,
  K8S_OBSERVABILITY_NAMESPACE,
  K8S_MLOPS_NAMESPACE,
} from "../config/constants";
import { EnvironmentConfig } from "../config/environments";

/** Namespaces that emit application logs */
const LOG_NAMESPACES = [
  K8S_NAMESPACE,
  K8S_INFRA_NAMESPACE,
  K8S_OBSERVABILITY_NAMESPACE,
  K8S_MLOPS_NAMESPACE,
] as const;

export interface ObservabilityStackProps extends cdk.StackProps {
  readonly envConfig: EnvironmentConfig;
}

export class ObservabilityStack extends cdk.Stack {
  public readonly logGroups: logs.LogGroup[];
  public readonly alertsTopic: sns.Topic;

  constructor(scope: Construct, id: string, props: ObservabilityStackProps) {
    super(scope, id, props);

    const { envConfig } = props;

    const removalPolicy = envConfig.isProduction
      ? cdk.RemovalPolicy.RETAIN
      : envConfig.tier === "integ"
        ? cdk.RemovalPolicy.RETAIN
        : cdk.RemovalPolicy.DESTROY;

    const retention = this.getLogRetention(envConfig.logRetentionDays);

    // Fluent Bit creates streams as {service}/{pod-name} within each group.
    this.logGroups = LOG_NAMESPACES.map((ns) => {
      const logGroupId = ns
        .replace("fangorn-", "")
        .split("-")
        .map((s) => s.charAt(0).toUpperCase() + s.slice(1))
        .join("");
      return new logs.LogGroup(this, `${logGroupId}LogGroup`, {
        logGroupName: `/fangorn/${envConfig.name}/${ns}`,
        retention,
        removalPolicy,
      });
    });

    // Metrics log group (ADOT EMF exporter writes here)
    new logs.LogGroup(this, "MetricsLogGroup", {
      logGroupName: `/fangorn/${envConfig.name}/metrics`,
      retention,
      removalPolicy,
    });

    this.alertsTopic = new sns.Topic(this, "AlertsTopic", {
      topicName: resourceName(envConfig.name, "alerts"),
      displayName: `Fangorn ${envConfig.name} alerts`,
    });

    cdk.Tags.of(this).add("Component", "observability");
    Object.entries(getStandardTags(envConfig.name)).forEach(([key, value]) => {
      cdk.Tags.of(this).add(key, value);
    });

    new cdk.CfnOutput(this, "LogGroupPrefix", {
      value: `/fangorn/${envConfig.name}/`,
      description: "CloudWatch log group prefix for all namespaces",
      exportName: `${envConfig.name}-observability-log-group-prefix`,
    });

    new cdk.CfnOutput(this, "SnsTopicArn", {
      value: this.alertsTopic.topicArn,
      description: "SNS topic ARN for alarm notifications",
      exportName: `${envConfig.name}-observability-sns-topic`,
    });

    new ssm.StringParameter(this, "SsmLogGroupName", {
      parameterName: SSM_PATHS.observabilityLogGroupName(envConfig.name),
      stringValue: `/fangorn/${envConfig.name}/`,
      description: "CloudWatch log group prefix for platform logs",
    });

    new ssm.StringParameter(this, "SsmSnsTopicArn", {
      parameterName: SSM_PATHS.observabilitySnsTopicArn(envConfig.name),
      stringValue: this.alertsTopic.topicArn,
      description: "SNS topic ARN for alarm notifications",
    });
  }

  /** Map retention days to the closest CDK RetentionDays enum value. */
  private getLogRetention(days: number): logs.RetentionDays {
    if (days <= 1) return logs.RetentionDays.ONE_DAY;
    if (days <= 3) return logs.RetentionDays.THREE_DAYS;
    if (days <= 5) return logs.RetentionDays.FIVE_DAYS;
    if (days <= 7) return logs.RetentionDays.ONE_WEEK;
    if (days <= 14) return logs.RetentionDays.TWO_WEEKS;
    if (days <= 30) return logs.RetentionDays.ONE_MONTH;
    if (days <= 60) return logs.RetentionDays.TWO_MONTHS;
    if (days <= 90) return logs.RetentionDays.THREE_MONTHS;
    if (days <= 120) return logs.RetentionDays.FOUR_MONTHS;
    if (days <= 150) return logs.RetentionDays.FIVE_MONTHS;
    if (days <= 180) return logs.RetentionDays.SIX_MONTHS;
    if (days <= 365) return logs.RetentionDays.ONE_YEAR;
    if (days <= 400) return logs.RetentionDays.THIRTEEN_MONTHS;
    if (days <= 545) return logs.RetentionDays.EIGHTEEN_MONTHS;
    if (days <= 731) return logs.RetentionDays.TWO_YEARS;
    if (days <= 1827) return logs.RetentionDays.FIVE_YEARS;
    if (days <= 3653) return logs.RetentionDays.TEN_YEARS;
    return logs.RetentionDays.INFINITE;
  }
}
