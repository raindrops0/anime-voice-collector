import { useEffect, useRef, useState } from "react";
import { call, type Adding, type Summary } from "./api";
import { tr } from "./language";

export function useAddingStatus(
  workspace: string | undefined,
  acceptState: (next: Summary) => void,
  showToast: (message: string, isError?: boolean) => void,
) {
  const [adding, setAdding] = useState<Adding | null>(null);

  /* Follow an episode being added. When it ends, the overview is fetched again, since the server has reloaded the
     workspace with the new episode. */
  useEffect(() => {
    let active = true;
    setAdding(null);
    call<Adding>("/api/add")
      .then((next) => {
        if (active) setAdding(next);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [workspace]);

  const addingState = adding?.state;
  /* Between two episodes of a queue the job is briefly not running; it is still followed while some wait. */
  const following =
    addingState === "running" || !!adding?.queue?.some((q) => q.state === "waiting");

  useEffect(() => {
    if (!following) return;
    let inFlight = false;
    let active = true;
    const timer = setInterval(() => {
      if (inFlight) return;
      inFlight = true;
      call<Adding>("/api/add")
        .then((next) => {
          if (active) setAdding(next);
        })
        .catch(() => {})
        .finally(() => {
          inFlight = false;
        });
    }, 1500);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [following]);

  /* However it ended (done, failed, or stopped from the dialog), fetch the overview again: a new episode, or one
     left unfinished, shows up only then. */
  const addingBefore = useRef(addingState);
  /* In a queue the next episode starts as soon as one ends, so the job may never be seen stopped: a new episode
     means the one before it ended. */
  const addingEpisode = adding?.episode;
  const episodeBefore = useRef(addingEpisode);

  useEffect(() => {
    const before = addingBefore.current;
    const previous = episodeBefore.current;
    addingBefore.current = addingState;
    episodeBefore.current = addingEpisode;
    if (before === "running" && addingState === "running" && previous !== addingEpisode) {
      call<Summary>("/api/state")
        .then(acceptState)
        .catch(() => {});
      const ended = adding?.queue?.find((q) => q.episode === previous)?.state;
      if (ended === "done") showToast(tr(`${previous} 导入完成`, `${previous} is added`));
      else if (ended === "failed")
        showToast(
          tr(
            `${previous} 导入失败，继续处理下一集`,
            `${previous} failed; going on with the next episode`,
          ),
          true,
        );
      return;
    }
    if (before !== "running" || addingState === "running" || !adding) return;
    call<Summary>("/api/state")
      .then(acceptState)
      .catch(() => {});
    if (addingState === "done")
      showToast(tr(`${adding.episode} 导入完成`, `${adding.episode} is added`));
    else if (addingState === "failed")
      showToast(
        tr(
          `${adding.episode} 导入失败，请点击「导入剧集」查看详情`,
          `${adding.episode} failed; open "Add an episode" to see why`,
        ),
        true,
      );
    // oxlint-disable-next-line react-hooks/exhaustive-deps -- only when the job's state or episode changes
  }, [addingState, addingEpisode]);

  return { adding, setAdding };
}
