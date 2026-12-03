import { describe, expect, it } from "vitest";

import type { WorkspaceFile } from "../api";
import { editedAgo, isImagePath, isMarkdownPath, lineNumberWidth, markdownAssetPath, plainFileLines, previewKind } from "./preview";

const file = (path: string, patch: Partial<WorkspaceFile> = {}): WorkspaceFile => ({
  path,
  size: 10,
  mtime: 1,
  truncated: false,
  binary: false,
  content: "text",
  ...patch,
});

describe("path kinds", () => {
  it("knows images and Markdown by extension, in any case", () => {
    expect(isImagePath("assets/Logo.PNG")).toBe(true);
    expect(isImagePath("a.svg")).toBe(true);
    expect(isImagePath("a.txt")).toBe(false);
    expect(isImagePath("png")).toBe(false);
    expect(isMarkdownPath("docs/README.md")).toBe(true);
    expect(isMarkdownPath("NOTES.MARKDOWN")).toBe(true);
    expect(isMarkdownPath("a.mdx")).toBe(false);
  });
});

describe("previewKind", () => {
  it("is binary or too large where the server sent no content", () => {
    expect(previewKind(file("a.bin", { binary: true, content: null }), false)).toBe("binary");
    expect(previewKind(file("a.txt", { truncated: true, content: null }), false)).toBe("too-large");
  });

  it("shows a binary image as the image, and a failed one as the failure", () => {
    const png = file("a.png", { binary: true, content: null });
    expect(previewKind(png, false)).toBe("image");
    expect(previewKind(png, true)).toBe("image-error");
  });

  it("reads a binary image as a binary file where the image comes second", () => {
    const png = file("a.png", { binary: true, content: null });
    expect(previewKind(png, false, { imageFirst: false })).toBe("binary");
    expect(previewKind(file("a.svg"), false, { imageFirst: false })).toBe("image");
    expect(previewKind(file("a.svg"), true, { imageFirst: false })).toBe("image-error");
  });

  it("renders Markdown unless it is empty, and anything else as code", () => {
    expect(previewKind(file("a.md"), false)).toBe("markdown");
    expect(previewKind(file("a.md", { content: "" }), false)).toBe("code");
    expect(previewKind(file("a.py"), false)).toBe("code");
  });
});

describe("plainFileLines and lineNumberWidth", () => {
  it("gives a blank line no tokens", () => {
    expect(plainFileLines("a\n\nb")).toEqual([[{ text: "a", className: "" }], [], [{ text: "b", className: "" }]]);
  });

  it("sizes the gutter to the digits of the last line number", () => {
    expect(lineNumberWidth(9)).toBe("1ch");
    expect(lineNumberWidth(10)).toBe("2ch");
    expect(lineNumberWidth(12000)).toBe("5ch");
  });
});

describe("editedAgo", () => {
  const now = Date.UTC(2026, 10, 20, 12, 0, 0);
  const ago = (seconds: number) => editedAgo(now / 1000 - seconds, now);

  it("reads a recent edit in minutes, then hours and days", () => {
    expect(ago(10)).toBe("edited just now");
    expect(ago(120)).toBe("edited 2 min ago");
    expect(ago(59 * 60)).toBe("edited 59 min ago");
    expect(ago(3 * 3600)).toBe("edited 3 h ago");
    expect(ago(2 * 86400)).toBe("edited 2 d ago");
  });

  it("gives a week-old edit as its date", () => {
    expect(ago(10 * 86400)).toBe("edited Nov 10");
  });

  it("does not read the future as a negative age", () => {
    expect(ago(-30)).toBe("edited just now");
  });
});

describe("markdownAssetPath", () => {
  it("reads a relative source from the file's folder", () => {
    expect(markdownAssetPath("docs/README.md", "logo.png")).toBe("docs/logo.png");
    expect(markdownAssetPath("docs/README.md", "./img/a.png")).toBe("docs/img/a.png");
    expect(markdownAssetPath("docs/guide/intro.md", "../assets/a.png")).toBe("docs/assets/a.png");
    expect(markdownAssetPath("README.md", "assets/a.png")).toBe("assets/a.png");
  });

  it("reads a leading slash from the workspace root", () => {
    expect(markdownAssetPath("docs/README.md", "/assets/logo.png")).toBe("assets/logo.png");
  });

  it("decodes the source and drops its query and fragment", () => {
    expect(markdownAssetPath("docs/README.md", "my%20logo.png?raw=1#top")).toBe("docs/my logo.png");
  });

  it("has no path for a URL, a data URI, a climb out of the workspace or an empty source", () => {
    expect(markdownAssetPath("docs/README.md", "https://example.com/a.png")).toBeNull();
    expect(markdownAssetPath("docs/README.md", "//cdn.example.com/a.png")).toBeNull();
    expect(markdownAssetPath("docs/README.md", "data:image/png;base64,AAAA")).toBeNull();
    expect(markdownAssetPath("docs/README.md", "../../a.png")).toBeNull();
    expect(markdownAssetPath("README.md", "../a.png")).toBeNull();
    expect(markdownAssetPath("docs/README.md", "")).toBeNull();
    expect(markdownAssetPath("docs/README.md", "%E0%A4%A")).toBeNull();
  });
});
