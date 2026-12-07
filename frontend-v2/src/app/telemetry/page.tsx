import type { Metadata } from "next";

import { UsageScreen } from "@/components/usage/UsageScreen";

export const metadata: Metadata = { title: "Usage" };

export default function Page() {
  return <UsageScreen />;
}
