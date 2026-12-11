import { useLayoutEffect, useRef } from "react";

function fit(scroller: HTMLElement) {
  // A block in a hidden subtree measures 0 wide; the observer fires once it shows.
  if (scroller.clientWidth === 0) return;
  // WebKit can round the two widths 1px apart for content that fills a fractional box.
  scroller.toggleAttribute("data-fit", scroller.scrollWidth - scroller.clientWidth <= 1);
}

// Sets `data-fit` on the returned ref's element while its content fits across, so only a block
// that scrolls has a scrollbar track. It writes the DOM directly, so the block's height is
// settled before the transcript's layout effect restores its scroll position. `content` is
// whatever changes the content's width.
export function useScrollFit<T extends HTMLElement>(content: unknown) {
  const ref = useRef<T>(null);

  useLayoutEffect(() => {
    if (ref.current) fit(ref.current);
  }, [content]);

  useLayoutEffect(() => {
    const scroller = ref.current;
    if (!scroller) return;
    const run = () => fit(scroller);
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(run);
    observer?.observe(scroller);
    // A table can widen, as an image in it loads, without resizing the box around it.
    if (scroller.firstElementChild) observer?.observe(scroller.firstElementChild);
    // The text is wider once its web font is in.
    const { fonts } = document;
    fonts.addEventListener("loadingdone", run);
    return () => {
      observer?.disconnect();
      fonts.removeEventListener("loadingdone", run);
    };
  }, []);

  return ref;
}
