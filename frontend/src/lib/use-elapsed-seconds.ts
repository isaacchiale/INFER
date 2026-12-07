import { useEffect, useState } from "react";

/** Whole seconds since `active` became true. Resets when it turns off. */
export function useElapsedSeconds(active: boolean): number {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    if (!active) {
      setSeconds(0);
      return;
    }
    const started = performance.now();
    setSeconds(0);
    const id = window.setInterval(() => {
      setSeconds(Math.max(0, Math.floor((performance.now() - started) / 1000)));
    }, 200);
    return () => window.clearInterval(id);
  }, [active]);
  return active ? seconds : 0;
}
