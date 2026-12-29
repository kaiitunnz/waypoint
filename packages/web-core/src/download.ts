// Saving a file the page shows: to the share sheet, where an iPhone offers "Save Image", else as a
// download.

export async function fetchFile(url: string, name: string, signal?: AbortSignal): Promise<File> {
  const response = await fetch(url, { signal });
  if (!response.ok) throw new Error(`failed to read the file (${response.status})`);
  const blob = await response.blob();
  return new File([blob], name, { type: blob.type });
}

export function canShareFiles(): boolean {
  return typeof navigator.share === "function" && typeof navigator.canShare === "function";
}

interface SaveOptions {
  url: string;
  name: string;
  // The bytes, where the page holds them: a share needs them inside the tap.
  file?: File;
  // Offer the share sheet first.
  share: boolean;
}

export async function saveFile({ url, name, file, share }: SaveOptions): Promise<void> {
  const local = url.startsWith("blob:") || url.startsWith("data:");
  const data = file ?? (!local || share ? await fetchFile(url, name) : undefined);
  if (share && data && canShareFiles() && navigator.canShare({ files: [data] })) {
    try {
      await navigator.share({ files: [data] });
      return;
    } catch (error) {
      // The person closed the sheet.
      if (error instanceof Error && error.name === "AbortError") return;
      // The tap had gone by, or the sheet refused the file: the link still saves it.
    }
  }
  // Cross-origin `download` is ignored, so a link to the server's file would open it instead.
  const href = data ? URL.createObjectURL(data) : url;
  const link = document.createElement("a");
  link.href = href;
  link.download = name;
  link.rel = "noopener";
  document.body.append(link);
  link.click();
  link.remove();
  // Revoking at once can cancel the download the click started.
  if (data) window.setTimeout(() => URL.revokeObjectURL(href), 60_000);
}
