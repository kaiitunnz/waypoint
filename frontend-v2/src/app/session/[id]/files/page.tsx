import type { Metadata } from "next";

import { WorkspacePage } from "@/components/workspace/WorkspacePage";

interface Props {
  params: Promise<{ id: string }>;
  searchParams: Promise<{ path?: string }>;
}

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  const { id } = await params;
  return { title: `Files ${id}` };
}

export default async function Page({ params, searchParams }: Props) {
  const [{ id }, { path }] = await Promise.all([params, searchParams]);
  // Keyed by id so moving between sessions starts a fresh explorer.
  return <WorkspacePage key={id} id={id} path={path} />;
}
