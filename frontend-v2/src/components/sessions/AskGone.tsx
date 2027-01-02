"use client";

import Link from "next/link";

import { sessionHref } from "@waypoint/web-core/shellNav";

import { useShellData } from "@/lib/shell-data";

import styles from "./Ask.module.css";

// What stands where an answer would, on an ask of a server not heard from.
export function AskGone({ sessionId, word }: { sessionId: string; word: string }) {
  const { standing, serverRef } = useShellData();
  if (standing !== "signed-out") return <span className={styles.gone}>{word}</span>;
  return (
    <Link href={sessionHref(sessionId, serverRef)} className={styles.signIn}>
      Sign in
    </Link>
  );
}
