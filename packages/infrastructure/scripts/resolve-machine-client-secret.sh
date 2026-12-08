#!/usr/bin/env bash
# Resolve the Cognito machine-client secret into COGNITO_CLIENT_SECRET.
#
# Source this file (do not execute it): the export must land in the calling
# job's shell. Shared by the deploy jobs that call a Fangorn admin API as the
# machine client (register-servers, register-datasets, configure-llm-policy).
# Requires TARGET set and the AWS CLI authenticated.
#   . packages/infrastructure/scripts/resolve-machine-client-secret.sh

. "$(dirname "${BASH_SOURCE[0]}")/ssm-helpers.sh"

SSM="/fangorn/${TARGET}"
COGNITO_USER_POOL_ID=$(get_ssm "${SSM}/cognito/user-pool-id")
COGNITO_MACHINE_CLIENT_ID=$(get_ssm "${SSM}/cognito/machine-client-id")
export COGNITO_CLIENT_SECRET=$(aws cognito-idp describe-user-pool-client \
  --user-pool-id "$COGNITO_USER_POOL_ID" \
  --client-id "$COGNITO_MACHINE_CLIENT_ID" \
  --query 'UserPoolClient.ClientSecret' --output text)
