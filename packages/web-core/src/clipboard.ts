// The async Clipboard API is missing on plain-HTTP origins (Waypoint is reached
// over http on a tailnet), and iOS Safari rejects it once a gesture's activation
// has passed. `execCommand("copy")` is deprecated but synchronous, so it still
// works inside the tap that calls it.

export async function copyText(text: string): Promise<boolean> {
  if (!text) return false;
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      return copyTextSync(text);
    }
  }
  return copyTextSync(text);
}

// Copies `text` at a tap: inside the gesture where the browser allows it, since the async clipboard is
// refused outside one on iOS.
export async function copyAtTap(text: string): Promise<boolean> {
  return copyTextSync(text) || (await copyText(text));
}

// Copies inside the current gesture. The text sits in a contenteditable element:
// a range cannot select a textarea's value, and `white-space: pre` keeps newlines.
export function copyTextSync(text: string): boolean {
  if (typeof document === "undefined") return false;
  const host = document.createElement("div");
  host.textContent = text;
  host.setAttribute("contenteditable", "true");
  // Off-canvas rather than transparent, which can flash a focus ring on iOS; 16px
  // keeps iOS from zooming to it.
  host.style.cssText = [
    "position:fixed",
    "top:0",
    "left:-9999px",
    "width:1px",
    "height:1px",
    "white-space:pre",
    "font-size:16px",
    "user-select:text",
    "-webkit-user-select:text",
  ].join(";");
  // Selecting DOM text would also copy an HTML flavour with its computed styles.
  host.addEventListener("copy", (event) => {
    event.preventDefault();
    event.clipboardData?.setData("text/plain", text);
  });
  document.body.appendChild(host);
  const selection = window.getSelection();
  let ok = false;
  try {
    const range = document.createRange();
    range.selectNodeContents(host);
    selection?.removeAllRanges();
    selection?.addRange(range);
    ok = document.execCommand("copy");
  } catch {
    ok = false;
  } finally {
    selection?.removeAllRanges();
    document.body.removeChild(host);
  }
  return ok;
}

export type CopyOutcome = "copied" | "tap-again" | "failed";

// Copies text that has to be read first, at a tap. Call the returned function from the tap itself.
//
// Where the browser has the clipboard API, the clipboard takes the read's promise inside the tap and
// waits for it. A page served over plain HTTP has none, and iOS refuses a copy made after the read:
// the text is then kept and `tap-again` asks for another tap, which copies it at once. `failed` is a
// read that gave no text.
export function lateCopier(read: () => Promise<string>): () => Promise<CopyOutcome> {
  let kept: string | null = null;
  return async () => {
    if (kept !== null) return (await copyAtTap(kept)) ? "copied" : "failed";
    const text = read().then((value) => (kept = value));
    if (typeof ClipboardItem !== "undefined" && navigator.clipboard?.write) {
      try {
        const blob = text.then((value) => new Blob([value], { type: "text/plain" }));
        // A refused write leaves this unread.
        blob.catch(() => {});
        await navigator.clipboard.write([new ClipboardItem({ "text/plain": blob })]);
        return "copied";
      } catch {
        // The clipboard refused, or the read failed: the next line tells which.
      }
    }
    try {
      return copyTextSync(await text) ? "copied" : "tap-again";
    } catch {
      return "failed";
    }
  };
}
