import type { Metadata } from "next";

import { AssistantPage } from "@/components/assistant/AssistantPage";
import { ServerRoute } from "@/components/shell/ServerRoute";

export const metadata: Metadata = { title: "Assistant" };

export default async function Page({ searchParams }: { searchParams: Promise<{ view?: string | string[] }> }) {
  const { view } = await searchParams;
  return (
    <ServerRoute id="assistant">
      <AssistantPage initialView={view === "terminal" ? "terminal" : "chat"} />
    </ServerRoute>
  );
}
