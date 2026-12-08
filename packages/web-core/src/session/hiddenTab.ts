// A transcript being read away from its end is trimmed only once its tab has been hidden this long.
export const HIDDEN_LONG_MS = 10 * 60_000;

type VisibleDocument = Pick<Document, "visibilityState" | "addEventListener" | "removeEventListener">;

// Reports whether the page has stayed hidden for `HIDDEN_LONG_MS`; a page shown again has
// not. Returns the way to stop watching.
export function watchHiddenLong(report: (hiddenLong: boolean) => void, page: VisibleDocument = document): () => void {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const update = () => {
    clearTimeout(timer);
    if (page.visibilityState === "hidden") timer = setTimeout(() => report(true), HIDDEN_LONG_MS);
    else report(false);
  };
  update();
  page.addEventListener("visibilitychange", update);
  return () => {
    clearTimeout(timer);
    page.removeEventListener("visibilitychange", update);
  };
}
