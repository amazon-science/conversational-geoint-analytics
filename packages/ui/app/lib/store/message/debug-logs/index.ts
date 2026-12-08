/**
 * This file allows easy importing of debug utilities and automatically
 * initializes the debug logging system when imported.
 */

export * from './debug-utils';

import {
  monitorForDuplicateEvents,
  printDiagnostics,
} from '@/lib/store/message/debug-logs/debug-utils';
import logger from '@/lib/utils/logger';

logger.debug('MessageStoreDebug', 'Initial Message Store Diagnostics');
printDiagnostics();

// Set up a monitor that can be enabled via console if needed
let duplicateEventMonitor: any = null;

export const toggleDuplicateEventMonitoring = (enable: boolean = true) => {
  if (enable && !duplicateEventMonitor) {
    logger.debug('MessageStoreDebug', 'Starting duplicate event monitoring');
    duplicateEventMonitor = monitorForDuplicateEvents();
    return true;
  } else if (!enable && duplicateEventMonitor) {
    logger.debug('MessageStoreDebug', 'Stopping duplicate event monitoring');
    duplicateEventMonitor.unsubscribe();
    const stats = duplicateEventMonitor.getStats();
    duplicateEventMonitor = null;
    console.log('Final monitoring stats:', stats);
    return false;
  }
  return !!duplicateEventMonitor;
};

// Add to window object for easy console access
if (typeof window !== 'undefined') {
  (window as any).toggleDuplicateEventMonitoring =
    toggleDuplicateEventMonitoring;
}

console.log(`
📢 Message Store Debug Utilities Ready
-------------------------------------
Available in console:
- window.messageStoreDebug.printDiagnostics()
- window.toggleDuplicateEventMonitoring(true/false)
`);
