'use client';

import React from 'react';
import dynamic from 'next/dynamic';

interface LoadingIndicatorProps {
  message?: string;
  className?: string;
}

export function LoadingIndicator({
  message,
  className = '',
}: LoadingIndicatorProps) {
  // Ensure there's no trailing space when className is empty
  const combinedClassName = className
    ? `flex flex-col h-full items-center justify-center ${className}`
    : 'flex flex-col h-full items-center justify-center';

  return (
    <div className={combinedClassName}>
      <div className="animate-spin rounded-full h-12 w-12 border-4 border-t-transparent border-primary mb-4" />
      {message && (
        <div className="text-sm text-muted-foreground">{message}</div>
      )}
    </div>
  );
}

/**
 * Client-side only: next/dynamic with ssr: false instead of useEffect-based
 * mount detection.
 */
export const ClientLoadingIndicator = dynamic(
  () => Promise.resolve(LoadingIndicator),
  { ssr: false },
);

interface AuthErrorProps {
  error: Error | string;
  onRetry?: () => void;
}

export function AuthError({ error, onRetry }: AuthErrorProps) {
  const errorMessage = typeof error === 'string' ? error : error.message;

  return (
    <div className="flex flex-col items-center justify-center p-4 rounded-md bg-error-subtle text-error-text">
      <h3 className="font-medium mb-2">Authentication Error</h3>
      <p className="text-sm text-error-text mb-4">{errorMessage}</p>
      {onRetry && (
        <button
          onClick={onRetry}
          className="px-4 py-2 bg-error-subtle hover:bg-error-subtle/80 text-error-text rounded-md text-sm"
        >
          Retry
        </button>
      )}
    </div>
  );
}
