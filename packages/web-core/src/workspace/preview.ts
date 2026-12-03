import type { WorkspaceFile } from "../api";
import type { HighlightToken } from "../highlight";

const IMAGE_EXTS = new Set([".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".bmp", ".avif"]);

export function isImagePath(path: string): boolean {
  const dot = path.lastIndexOf(".");
  if (dot < 0) return false;
  return IMAGE_EXTS.has(path.slice(dot).toLowerCase());
}

export function isMarkdownPath(path: string): boolean {
  const lower = path.toLowerCase();
  return lower.endsWith(".md") || lower.endsWith(".markdown");
}

export type PreviewKind = "binary" | "too-large" | "image" | "image-error" | "markdown" | "code";

export interface PreviewKindOptions {
  // A binary file whose name says it is an image shows as the image. Off, it shows as a binary file,
  // which is how v1's explorer reads every PNG and JPEG.
  imageFirst?: boolean;
}

// What a workspace file previews as. The server sends no content for a binary file (NUL bytes) or
// one over its size limit; an image is shown from its raw URL, so `imageFailed` is the page's
// report that the URL did not load.
export function previewKind(file: WorkspaceFile, imageFailed: boolean, { imageFirst = true }: PreviewKindOptions = {}): PreviewKind {
  const image = isImagePath(file.path);
  if (image && imageFirst) return imageFailed ? "image-error" : "image";
  if (file.binary || file.content === null) return file.binary ? "binary" : "too-large";
  if (image) return imageFailed ? "image-error" : "image";
  if (isMarkdownPath(file.path) && file.content) return "markdown";
  return "code";
}

// A file's lines before highlighting arrives: one classless token each, an empty array for a blank line.
export function plainFileLines(content: string): HighlightToken[][] {
  return content.split("\n").map((line) => (line ? [{ text: line, className: "" }] : []));
}

// The width of the line-number gutter for `count` lines, in characters.
export function lineNumberWidth(count: number): string {
  return `${String(count).length}ch`;
}

// A file's modification time (seconds since the epoch) as the viewer's locale writes it.
export function mtimeLabel(mtimeSeconds: number): string {
  return new Date(mtimeSeconds * 1000).toLocaleString();
}

const MONTH_DAY = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric" });

// When a file was last edited, as the preview's facts line says it: "edited 2 min ago", then hours and
// days, then the date. `nowMs` is the server's clock, since the time is the server's.
export function editedAgo(mtimeSeconds: number, nowMs: number): string {
  const seconds = Math.round(nowMs / 1000 - mtimeSeconds);
  if (seconds < 45) return "edited just now";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `edited ${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `edited ${hours} h ago`;
  const days = Math.round(hours / 24);
  if (days < 7) return `edited ${days} d ago`;
  return `edited ${MONTH_DAY.format(new Date(mtimeSeconds * 1000))}`;
}

// Where an image a Markdown file embeds lives in the workspace: a relative source is read from the
// file's own folder and a leading slash from the workspace root. A source outside the workspace, or
// one that is not a path (a URL, a data URI), has none.
export function markdownAssetPath(filePath: string, src: string): string | null {
  if (!src || src.startsWith("//") || /^[a-z][a-z0-9+.-]*:/i.test(src)) return null;
  let decoded: string;
  try {
    decoded = decodeURIComponent(src.split(/[?#]/)[0]);
  } catch {
    return null;
  }
  if (!decoded) return null;
  const folder = filePath.includes("/") ? filePath.slice(0, filePath.lastIndexOf("/")).split("/") : [];
  const parts = decoded.startsWith("/") ? [] : folder;
  for (const part of decoded.split("/")) {
    if (part === "" || part === ".") continue;
    if (part === "..") {
      if (parts.length === 0) return null;
      parts.pop();
    } else {
      parts.push(part);
    }
  }
  return parts.length ? parts.join("/") : null;
}
