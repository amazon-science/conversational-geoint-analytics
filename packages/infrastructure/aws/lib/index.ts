/**
 * AWS CDK infrastructure for Fangorn platform.
 *
 * This package provides CDK stacks for deploying Fangorn to AWS:
 * - NetworkStack: VPC with 2-tier architecture and VPC endpoints
 * - DatabaseStack: RDS PostgreSQL with Secrets Manager
 * - StorageStack: S3 buckets for data and artifacts
 * - AuthStack: Cognito User Pool for authentication
 * - EcrStack: Container registries for service images and Helm charts
 * - EksStack: EKS cluster with Auto Mode and Pod Identity
 */

export * from "./config/constants";
export * from "./config/environments";

export * from "./stacks/network-stack";
export * from "./stacks/database-stack";
export * from "./stacks/storage-stack";
export * from "./stacks/auth-stack";
export * from "./stacks/keycloak-stack";
export * from "./stacks/ecr-stack";
export * from "./stacks/eks-stack";
export * from "./stacks/ingress-stack";
export * from "./stacks/observability-stack";
