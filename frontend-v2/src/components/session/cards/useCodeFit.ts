import { useLayoutEffect, useRef } from "react";

function fit(pre: HTMLPreElement) {
  // A block in a hidden subtree measures 0 wide; the observer fires once it shows.
  if (pre.clientWidth === 0) return;
  pre.toggleAttribute("data-fit", pre.scrollWidth <= pre.clientWidth);
}

// Sets `data-fit` on the returned `pre` ref while its code fits, so only a block that scrolls
// has a scrollbar track. It writes the DOM directly, so the block's height is settled before
// the transcript's layout effect restores its scroll position. `content` is whatever changes
// the code's width.
export function useCodeFit(content: unknown) {
  const ref = useRef<HTMLPreElement>(null);

  useLayoutEffect(() => {
    if (ref.current) fit(ref.current);
  }, [content]);

  useLayoutEffect(() => {
    const pre = ref.current;
    if (!pre) return;
    const run = () => fit(pre);
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(run);
    observer?.observe(pre);
    // The code is wider once its web font is in.
    const { fonts } = document;
    fonts.addEventListener("loadingdone", run);
    return () => {
      observer?.disconnect();
      fonts.removeEventListener("loadingdone", run);
    };
  }, []);

  return ref;
}
