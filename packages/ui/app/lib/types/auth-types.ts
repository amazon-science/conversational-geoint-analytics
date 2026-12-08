// Re-export from @fangorn/core — this file is a migration shim.

export type { UserProfile, AuthState } from "@fangorn/core";

// AuthConfig, LoginRequest, AuthResponse are app-specific (Next.js auth)
// and don't belong in the SDK. Keep them here.

export interface AuthConfig {
  authEndpoint: string;
  clientId: string;
  redirectUri: string;
  logoutRedirectUri: string;
  scopes: string[];
}

export interface LoginRequest {
  email: string;
}

export interface AuthResponse {
  accessToken: string;
  refreshToken: string;
  expiresIn: number;
  tokenType: string;
  user: import("@fangorn/core").UserProfile;
}
