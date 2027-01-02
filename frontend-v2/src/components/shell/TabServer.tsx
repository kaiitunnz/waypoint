"use client";

import { Fragment, type ReactNode } from "react";

import type { SavedServer } from "@waypoint/web-core/servers";

import { useAuth } from "@/lib/auth";

import { SignedOutServer } from "./ServerNotices";
import { ServerScope } from "./ServerScope";

// What shows one server at a time: the tab's, mounted afresh when that or its address changes.
// `signedOut` stands in where its sign-in has run out.
export function TabServer({ children, signedOut }: { children: ReactNode; signedOut?: (server: SavedServer) => ReactNode }) {
  const { current, host, token } = useAuth();
  if (!current) return null;
  if (!token) return signedOut ? signedOut(current) : <SignedOutServer server={current} />;
  return (
    <ServerScope server={current.key}>
      <Fragment key={`${current.key} ${host}`}>{children}</Fragment>
    </ServerScope>
  );
}
