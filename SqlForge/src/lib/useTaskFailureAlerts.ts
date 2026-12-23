import { useEffect } from 'react';
import { toast } from 'sonner';
import { api } from '../api';

/** Toasts scheduled tasks that fail while the app is open. */
export function useTaskFailureAlerts(intervalMs = 30000) {
  useEffect(() => {
    let newestSeen: number | null = null;
    let stopped = false;
    const check = async () => {
      try {
        const history = await api.getTaskHistory();
        if (stopped || !Array.isArray(history)) return;
        const newest = history.reduce((max, h) => Math.max(max, h.id), 0);
        if (newestSeen !== null) {
          const failed = history.filter(h => h.id > newestSeen! && h.status === 'error');
          if (failed.length) toast.error(`${failed.length} scheduled task run(s) failed. See Automation for details.`);
        }
        newestSeen = Math.max(newestSeen ?? 0, newest);
      } catch {
        // Backend unavailable: try again on the next tick.
      }
    };
    check();
    const timer = setInterval(check, intervalMs);
    return () => {
      stopped = true;
      clearInterval(timer);
    };
  }, [intervalMs]);
}
