import { describe, expect, it } from "vitest";

import type { AttachmentPreview } from "./api";
import {
  attachmentSpecsFor,
  filesSummary,
  formatFileSize,
  opensAsText,
  splitImages,
  splitToolPictures,
  TEXT_COPY_MAX_BYTES,
  textCopy,
  toolPictureName,
  typeTag,
} from "./attachments";
import { ev } from "./test-helpers";

describe("attachmentSpecsFor", () => {
  it("reads the specs off the event metadata", () => {
    const specs = [{ id: "a", filename: "a.txt", kind: "file", size: 1 }];
    expect(attachmentSpecsFor(ev(1, "user_input", "", { attachments: specs }))).toEqual(specs);
    expect(attachmentSpecsFor(ev(2, "user_input", "", { attachments: "nope" }))).toEqual([]);
    expect(attachmentSpecsFor(ev(3, "user_input"))).toEqual([]);
  });
});

describe("splitToolPictures", () => {
  it("parts the pictures tool results held from the files an event names, in order", () => {
    const spec = (id: string, origin?: "task_output" | "tool_result") => ({
      id,
      filename: `${id}.png`,
      mime: "image/png",
      size: 1,
      kind: "image" as const,
      origin,
    });
    const specs = [spec("a", "tool_result"), spec("b"), spec("c", "task_output"), spec("d", "tool_result")];
    const { files, pictures } = splitToolPictures(specs);
    expect(files.map((file) => file.id)).toEqual(["b", "c"]);
    expect(pictures.map((picture) => picture.id)).toEqual(["a", "d"]);
  });
});

describe("splitImages", () => {
  it("parts the images from the other files, keeping their order", () => {
    const spec = (id: string, kind: "image" | "file") => ({ id, filename: id, mime: "", size: 1, kind });
    const { images, others } = splitImages([spec("a", "image"), spec("b", "file"), spec("c", "image")]);
    expect(images.map((s) => s.id)).toEqual(["a", "c"]);
    expect(others.map((s) => s.id)).toEqual(["b"]);
  });
});

describe("toolPictureName", () => {
  const picture = { id: "p", filename: "image.jpeg", mime: "image/jpeg", size: 1, kind: "image" as const, origin: "tool_result" as const };

  it("is the opened picture's name", () => {
    expect(toolPictureName(picture, "restart-phone.PNG")).toBe("restart-phone.PNG");
  });

  it("adds the picture's extension to a file that is not a picture", () => {
    expect(toolPictureName(picture, "report.ipynb")).toBe("report.ipynb.jpeg");
    expect(toolPictureName({ ...picture, filename: "image" }, "report.pdf")).toBe("report.pdf");
  });

  it("is its own name for a file the event names, and for a returned file that is no picture", () => {
    expect(toolPictureName({ ...picture, origin: undefined, filename: "chart.png" }, "a.png")).toBe("chart.png");
    expect(toolPictureName({ ...picture, kind: "file" as const, filename: "out.log" }, "a.png")).toBe("out.log");
  });
});

describe("formatFileSize", () => {
  it("scales through KB to TB with one decimal under ten", () => {
    expect(formatFileSize(812)).toBe("812 B");
    expect(formatFileSize(2048)).toBe("2.0 KB");
    expect(formatFileSize(1024 * 1024 * 2.4)).toBe("2.4 MB");
    expect(formatFileSize(1024 * 1024 * 50)).toBe("50 MB");
    expect(formatFileSize(1024 ** 5 * 3)).toBe("3072 TB");
  });
});

describe("typeTag", () => {
  it("is the extension, else the kind", () => {
    expect(typeTag("report.pdf", false)).toBe("PDF");
    expect(typeTag("photo", true)).toBe("IMAGE");
    expect(typeTag(".env", false)).toBe("FILE");
    expect(typeTag("a.verylongext", false)).toBe("FILE");
    expect(typeTag("trailing.", false)).toBe("FILE");
  });
});

describe("filesSummary", () => {
  it("counts and sizes a set", () => {
    expect(filesSummary([{ size: 1024 }])).toBe("1 file · 1.0 KB");
    expect(filesSummary([{ size: 100 }, { size: 100 }])).toBe("2 files · 200 B");
    expect(filesSummary([])).toBe("0 files · 0 B");
  });
});

describe("opensAsText", () => {
  it("knows text by its extension or its whole name", () => {
    for (const name of ["a.txt", "A.JSON", "run.jsonl", "x.log", "notes.md", "page.html", "m.py", "b.output", "notes (1).md", "Dockerfile", "README", "gitignore", "env", "Dockerfile (1)", "env (12)"]) {
      expect(opensAsText(name), name).toBe(true);
    }
  });

  it("leaves pictures, PDFs and unknown names as they are", () => {
    for (const name of ["a.png", "a.svg", "doc.pdf", "w.bin", "a.parquet", "archive.tar.gz", "noext", "a.docx"]) {
      expect(opensAsText(name), name).toBe(false);
    }
  });
});

describe("textCopy", () => {
  const preview = (over: Partial<AttachmentPreview>): AttachmentPreview => ({
    filename: "a.txt",
    mime: "text/plain",
    size: 3,
    binary: false,
    truncated: false,
    content: "abc",
    content_bytes: 3,
    ...over,
  });

  it("copies what is shown where that is the whole file", () => {
    expect(textCopy(preview({}))).toEqual({ from: "shown", text: "abc", partial: false });
  });

  it("reads the whole file where only its start is shown", () => {
    expect(textCopy(preview({ truncated: true, size: TEXT_COPY_MAX_BYTES }))).toEqual({ from: "file" });
  });

  it("copies the start, and says so, past the longest file it reads", () => {
    expect(textCopy(preview({ truncated: true, size: TEXT_COPY_MAX_BYTES + 1 }))).toEqual({ from: "shown", text: "abc", partial: true });
  });

  it("has nothing to copy from a binary or empty file", () => {
    expect(textCopy(preview({ binary: true, content: null }))).toBeNull();
    expect(textCopy(preview({ content: "", size: 0 }))).toBeNull();
  });
});
