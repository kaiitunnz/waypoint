import type { AttachmentPreview } from "./api";
import { languageForPath } from "./highlight";
import type { AttachmentSpec, EventRecord } from "./types";
import { isImagePath } from "./workspace/preview";

// The attachments a message or tool event carries in its metadata.
export function attachmentSpecsFor(event: EventRecord): AttachmentSpec[] {
  const raw = event.metadata?.attachments;
  return Array.isArray(raw) ? (raw as AttachmentSpec[]) : [];
}

// An event's attachments: the files it names, and the pictures its tool results held.
export function splitToolPictures(specs: AttachmentSpec[]): { files: AttachmentSpec[]; pictures: AttachmentSpec[] } {
  return {
    files: specs.filter((spec) => spec.origin !== "tool_result"),
    pictures: specs.filter((spec) => spec.origin === "tool_result"),
  };
}

export function splitImages(specs: readonly AttachmentSpec[]): { images: AttachmentSpec[]; others: AttachmentSpec[] } {
  return {
    images: specs.filter((spec) => spec.kind === "image"),
    others: specs.filter((spec) => spec.kind !== "image"),
  };
}

// What a picture a call returned is called: the file the call opened, with the picture's own extension
// added where that file is not a picture, such as a notebook, so that a download opens.
export function toolPictureName(spec: AttachmentSpec, openedFile: string): string {
  if (spec.origin !== "tool_result" || spec.kind !== "image") return spec.filename;
  if (isImagePath(openedFile)) return openedFile;
  const dot = spec.filename.lastIndexOf(".");
  return dot < 0 ? openedFile : `${openedFile}${spec.filename.slice(dot)}`;
}

// Extensions of plain text that name no language.
const PLAIN_TEXT_EXTENSIONS = new Set(["txt", "log", "csv", "tsv", "jsonl", "ndjson", "env", "cfg", "conf", "out", "output", "err", "lock", "rst", "tex", "proto"]);
// Text files known by their whole name, as the server stores it: without a leading dot.
const TEXT_FILE_NAMES = new Set(["dockerfile", "makefile", "readme", "license", "gitignore", "env"]);

// Whether a file opens as text in place, by its name alone. An SVG is a picture, and an unknown name
// keeps its browser tab.
export function opensAsText(name: string): boolean {
  if (isImagePath(name)) return false;
  const lower = name.toLowerCase();
  const dot = lower.lastIndexOf(".");
  // The server numbers a name it already holds, as in "Dockerfile (1)".
  return TEXT_FILE_NAMES.has(lower.replace(/ \(\d+\)$/, "")) || languageForPath(lower) !== null || (dot >= 0 && PLAIN_TEXT_EXTENSIONS.has(lower.slice(dot + 1)));
}

// The longest file Copy reads whole.
export const TEXT_COPY_MAX_BYTES = 5 * 1024 * 1024;

// Where Copy takes a shown file's text from: what is shown, which may be only its start, or the whole
// file, still to be read.
export type TextCopy = { from: "shown"; text: string; partial: boolean } | { from: "file" };

// Null where there is no text to copy.
export function textCopy(preview: AttachmentPreview): TextCopy | null {
  if (preview.binary || !preview.content) return null;
  if (preview.truncated && preview.size <= TEXT_COPY_MAX_BYTES) return { from: "file" };
  return { from: "shown", text: preview.content, partial: preview.truncated };
}

// Human-readable byte size, e.g. "812 B", "2.4 MB".
export function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let value = bytes / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value < 10 ? value.toFixed(1) : Math.round(value)} ${units[unit]}`;
}

// A short type tag for a file: the uppercased extension, else IMAGE or FILE.
export function typeTag(filename: string, isImage: boolean): string {
  const dot = filename.lastIndexOf(".");
  const ext = dot > 0 && dot < filename.length - 1 ? filename.slice(dot + 1) : "";
  if (ext && ext.length <= 5) return ext.toUpperCase();
  return isImage ? "IMAGE" : "FILE";
}

// A set of files in words, e.g. "2 files · 1.4 MB".
export function filesSummary(files: ReadonlyArray<{ size: number }>): string {
  const total = files.reduce((sum, file) => sum + file.size, 0);
  return `${files.length} file${files.length === 1 ? "" : "s"} · ${formatFileSize(total)}`;
}
