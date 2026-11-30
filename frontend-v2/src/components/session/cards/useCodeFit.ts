import { useLayoutEffect, useRef, type RefObject } from "react";

// Marks a code block's `pre` with `data-fit` while all its code fits, so the stylesheet
// shows a scrollbar track only on a block that scrolls. It writes the DOM directly, so the
// block's height is settled before the transcript's layout effect restores its scroll
// position, and it never leaves the scrollbar to `overflow: auto`: see `.pre` in
// Markdown.module.css. `content` is whatever changes the code's width.
export function useCodeFit(ref: RefObject<HTMLPreElement | null>, content: unknown) {
  const measure = useRef<(() => void) | null>(null);

  useLayoutEffect(() => {
    const pre = ref.current;
    if (!pre) return;
    const run = () => {
      // A block in a hidden subtree measures 0 wide; the observer fires once it shows.
      if (pre.clientWidth === 0) return;
      pre.toggleAttribute("data-fit", pre.scrollWidth <= pre.clientWidth);
    };
    measure.current = run;
    run();
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(run);
    observer?.observe(pre);
    // The code is wider once its web font is in.
    const fonts = typeof document === "undefined" ? undefined : document.fonts;
    fonts?.addEventListener("loadingdone", run);
    void fonts?.ready.then(run);
    return () => {
      measure.current = null;
      observer?.disconnect();
      fonts?.removeEventListener("loadingdone", run);
    };
  }, [ref]);

  useLayoutEffect(() => measure.current?.(), [content]);
}
