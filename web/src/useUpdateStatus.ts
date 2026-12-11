import { useEffect, useState } from "react";
import { call, type UpdateStatus } from "./api";

export function useUpdateStatus(hasState: boolean, isDemo: boolean) {
  const [updateStatus, setUpdateStatus] = useState<UpdateStatus | null>(null);

  useEffect(() => {
    if (!hasState || isDemo) return;
    let alive = true;
    const fetchUpdate = () => {
      call<UpdateStatus>("/api/update")
        .then((u) => {
          if (alive) setUpdateStatus(u);
        })
        .catch(() => {});
    };
    fetchUpdate();
    const timer = window.setTimeout(fetchUpdate, 3000);
    return () => {
      alive = false;
      window.clearTimeout(timer);
    };
  }, [hasState, isDemo]);

  const updatePhase = updateStatus?.phase;
  useEffect(() => {
    if (
      !updatePhase ||
      (updatePhase !== "checking" &&
        updatePhase !== "downloading" &&
        updatePhase !== "verifying" &&
        updatePhase !== "applying")
    ) {
      return;
    }
    let alive = true;
    const timer = window.setInterval(() => {
      call<UpdateStatus>("/api/update")
        .then((u) => {
          if (alive) setUpdateStatus(u);
        })
        .catch(() => {});
    }, 1000);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, [updatePhase]);

  return { updateStatus, setUpdateStatus };
}
