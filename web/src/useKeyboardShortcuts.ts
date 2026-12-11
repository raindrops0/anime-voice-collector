import { useEffect, useRef } from "react";
import type { Clip } from "./api";
import { IGNORED, OTHER } from "./clips";
import type { View } from "./components/TopBar";
import { LOW_KEY, NEW_KEY, UNDO_KEY } from "./flash";

/* Shortcuts stay off while the keys go into a text box or an open menu. A tick box is not typed into, so they still
   work after ticking a line. */
const typing = (el: EventTarget | null) => {
  if (!(el instanceof HTMLElement)) return false;
  return (
    el.isContentEditable ||
    el.tagName === "SELECT" ||
    el.tagName === "TEXTAREA" ||
    !!el.closest("[role=menu], [role=dialog], [data-slot=popover-content]") ||
    (el instanceof HTMLInputElement && !["checkbox", "radio", "button", "range"].includes(el.type))
  );
};

export interface ShortcutHandlers {
  enabled: boolean;
  blocked: boolean;
  help: boolean;
  addOpen: boolean;
  guide: boolean;
  view: View;
  dock: string[];
  current: Clip | null;
  playing: boolean;
  now: () => Clip | null;
  keyTargets: () => string[] | undefined;
  setHelp: (open: boolean) => void;
  setAddOpen: (open: boolean) => void;
  closeGuide: () => void;
  setView: (view: View) => void;
  move: (step: number) => void;
  replay: () => void;
  confirmRest: () => void;
  accept: () => void;
  pulse: (key: string) => void;
  assign: (name: string, ids?: string[], low?: boolean) => void;
  newRole: (ids?: string[]) => void;
  undo: () => void;
  clear: () => void;
  playRef: (name: string) => void;
  nextContext: () => void;
  triggerTrim: () => void;
  toggleOnlyWork: () => void;
  setPlaying: (on: boolean) => void;
}

export function useKeyboardShortcuts(handlers: ShortcutHandlers) {
  const latest = useRef(handlers);
  latest.current = handlers;
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const h = latest.current;
      if (!h.enabled || h.blocked) return;
      if (h.help || h.addOpen) {
        if (e.key === "Escape") {
          h.setHelp(false);
          h.setAddOpen(false);
        } else if (h.help && e.key === "?") {
          e.preventDefault();
          h.setHelp(false);
        }
        return;
      }
      /* The walk-through leaves every other key to the page, as it has the person use them. */
      if (h.guide && e.key === "Escape") {
        h.closeGuide();
        return;
      }
      if (typing(e.target) || (e.ctrlKey && e.key !== "z") || e.metaKey || e.altKey) return;
      const onInteractive =
        e.target instanceof HTMLElement &&
        !!e.target.closest(
          "button, a, [role=button], [role=checkbox], [role=slider], input[type=checkbox]",
        );
      const k = e.key.toLowerCase();
      /* Holding a key down repeats only moving between lines; a held Enter, digit or Z would label or undo a
         whole run of lines. */
      if (e.repeat && !["j", "k", "arrowdown", "arrowup"].includes(k)) {
        e.preventDefault();
        return;
      }
      const handled = () => e.preventDefault();
      if (h.view === "export") {
        if (e.key === "?") {
          handled();
          h.setHelp(true);
        } else if (k === "g") {
          handled();
          h.setView("groups");
        } else if (k === "s") {
          handled();
          h.setView("scene");
        } else if (k === "o") {
          handled();
          h.setView("roles");
        }
        return;
      }
      const clip = h.now();
      if (k === "j" || e.key === "ArrowDown") {
        handled();
        h.move(1);
      } else if (k === "k" || e.key === "ArrowUp") {
        handled();
        h.move(-1);
      } else if (e.key === " " && !onInteractive) {
        handled();
        h.replay();
      } else if (e.key === "Enter" && e.shiftKey && h.view === "roles") {
        handled();
        h.confirmRest();
      } else if (e.key === "Enter" && !onInteractive) {
        handled();
        h.accept();
      } else if (/^(Digit|Numpad)[1-9]$/.test(e.code)) {
        /* Read the digit from e.code: with Shift held, e.key is "!", "@" and so on. Shift + number is the same
           character, low quality. */
        const name = h.dock[Number(e.code.at(-1)) - 1];
        if (name) {
          handled();
          h.pulse(e.shiftKey ? name + LOW_KEY : name);
          h.assign(name, h.keyTargets(), e.shiftKey);
        }
      } else if (k === "q") {
        handled();
        h.pulse(OTHER);
        h.assign(OTHER, h.keyTargets());
      } else if (k === "x") {
        handled();
        h.pulse(IGNORED);
        h.assign(IGNORED, h.keyTargets());
      } else if (k === "n" && clip) {
        handled();
        h.pulse(NEW_KEY);
        h.newRole(h.keyTargets());
      } else if (e.key === "?") {
        handled();
        h.setHelp(true);
      } else if (k === "z") {
        handled();
        h.pulse(UNDO_KEY);
        h.undo();
      } else if (e.key === "Backspace" || e.key === "Delete") {
        handled();
        h.clear();
      } else if (k === "r" && clip?.guess.length && clip.guess[0].name !== OTHER) {
        handled();
        h.playRef(clip.guess[0].name);
      } else if (k === "l" && h.current) {
        handled();
        h.nextContext();
      } else if (k === "t" && clip) {
        handled();
        h.triggerTrim();
      } else if (k === "f" && h.view === "scene") {
        handled();
        h.toggleOnlyWork();
      } else if (k === "p" && h.view === "roles") {
        handled();
        h.setPlaying(!h.playing);
      } else if (k === "g") {
        handled();
        h.setView("groups");
      } else if (k === "s") {
        handled();
        h.setView("scene");
      } else if (k === "o") {
        handled();
        h.setView("roles");
      } else if (k === "e") {
        handled();
        h.setView("export");
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
}
