import type { ReactNode } from "react";

import { ServerRoute } from "@/components/shell/ServerRoute";
import { SessionPresence } from "@/components/shell/SessionPresence";

export default async function SessionLayout({
  children,
  params,
}: {
  children: ReactNode;
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  return (
    <ServerRoute id={id}>
      <SessionPresence id={id} />
      {children}
    </ServerRoute>
  );
}
