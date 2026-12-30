import type { Metadata } from "next";

import { AssistantPage } from "@/components/assistant/AssistantPage";

export const metadata: Metadata = { title: "Assistant" };

export default async function Page({ searchParams }: { searchParams: Promise<{ view?: string | string[] }> }) {
  const { view } = await searchParams;
  return <AssistantPage initialView={view === "terminal" ? "terminal" : "chat"} />;
}
