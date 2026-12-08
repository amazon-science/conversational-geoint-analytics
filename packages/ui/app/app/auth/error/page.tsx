'use client';

import Link from 'next/link';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';

export default function AuthError() {
  return (
    <div className="flex h-full flex-col items-center justify-center bg-gradient-to-b from-background to-muted/30">
      <div className="max-w-md px-4 w-full">
        <Card>
          <CardHeader className="text-center">
            <CardTitle className="text-xl">Authentication Error</CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            <p className="text-center text-muted-foreground">
              There was a problem signing you in. Please try again.
            </p>
            <div className="flex gap-3">
              <Button asChild className="flex-1">
                <Link href="/">Retry Login</Link>
              </Button>
              <Button asChild variant="outline" className="flex-1">
                <Link href="/">Home</Link>
              </Button>
            </div>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
