"use client";

import type { AnchorHTMLAttributes } from "react";

import { attachmentUrl } from "@waypoint/web-core/api";
import { formatFileSize } from "@waypoint/web-core/attachments";
import type { AttachmentSpec } from "@waypoint/web-core/types";

import { useTextFileLink } from "@/components/files/TextFileProvider";
import { FileName } from "@/components/ui/FileName";
import { FileThumb } from "@/components/ui/FileThumb";

import { useSessionContext } from "../SessionContext";
import styles from "./Attachments.module.css";

function AttachmentCard({ spec, url, link }: { spec: AttachmentSpec; url: string; link: AnchorHTMLAttributes<HTMLAnchorElement> | null }) {
  return (
    <a href={url} target="_blank" rel="noreferrer" className={styles.card} title={spec.filename} {...link}>
      <FileThumb className={styles.thumb} src={null} mark="▤" />
      <span className={styles.text}>
        <FileName name={spec.filename} className={styles.name} />
        <span className={styles.size}>{formatFileSize(spec.size)}</span>
      </span>
    </a>
  );
}

// Cards for the files that are not pictures.
export function Attachments({ specs }: { specs: AttachmentSpec[] }) {
  const { host, token, sessionId } = useSessionContext();
  const textLink = useTextFileLink();
  if (specs.length === 0) return null;
  return (
    <div className={styles.list}>
      {specs.map((spec) => (
        <AttachmentCard
          key={spec.id}
          spec={spec}
          url={attachmentUrl(host, token, sessionId, spec.id)}
          link={textLink({ host, token, sessionId, attachmentId: spec.id, name: spec.filename })}
        />
      ))}
    </div>
  );
}
