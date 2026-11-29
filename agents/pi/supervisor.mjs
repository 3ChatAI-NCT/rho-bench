/** Stop orphan work when its explicitly registered Python supervisor disappears. */
export function watchSupervisor(parentPid, onLoss, intervalMs = 1000) {
  if (!Number.isSafeInteger(parentPid) || parentPid <= 1) return () => {};
  let lost = false;
  const timer = setInterval(() => {
    if (lost || process.ppid === parentPid) return;
    lost = true;
    clearInterval(timer);
    Promise.resolve(onLoss()).catch(error => {
      console.error('Supervisor-loss cleanup failed:', error.message);
      process.exit(1);
    });
  }, intervalMs);
  timer.unref();
  return () => clearInterval(timer);
}
