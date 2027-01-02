import type { Metadata } from "next";
import { redirect } from "next/navigation";

import { needsHref } from "@waypoint/web-core/needsYou";

export const metadata: Metadata = { title: "Needs you" };

interface Props {
  searchParams: Promise<{ item?: string; server?: string }>;
}

// v1 links open an item as `/inbox?item=<id>`; an item is its own screen here. The
// queue itself is the layout.
export default async function Page({ searchParams }: Props) {
  const { item, server } = await searchParams;
  if (item) {
    redirect(needsHref(item, server ?? null));
  }
  return null;
}
