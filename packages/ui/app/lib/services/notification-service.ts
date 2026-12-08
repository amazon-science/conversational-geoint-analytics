// Notification service to handle toast notifications outside of React components
import { toast } from '@/components/ui/use-toast';
import { routerService } from '@/lib/services/router-service';

/**
 * Shows a toast notification for a completed response
 */
export function showResponseCompletedToast(
  chatId: string,
  chatTitle: string,
): void {
  try {
    const handleNavigation = () => {
      const url = `/chat/${chatId}`;
      routerService.navigate(url);
    };

    toast({
      title: 'Response completed',
      description: `"${chatTitle}" has finished generating a response. Click to view.`,
      variant: 'default',
      duration: 5000,
      // Instead of action, add onClick to the toast itself
      onClick: handleNavigation,
    });
  } catch (err) {
    console.error('Failed to show completion toast', err);
  }
}

/**
 * Shows a toast notification for an error
 */
export function showErrorToast(message: string): void {
  try {
    toast({
      title: 'Error',
      description: message,
      variant: 'destructive',
      duration: 5000,
    });
  } catch (err) {
    console.error('Failed to show error toast', err);
  }
}
