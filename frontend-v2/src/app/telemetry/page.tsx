import type { Metadata } from "next";

import { TabServer } from "@/components/shell/TabServer";
import { UsageScreen } from "@/components/usage/UsageScreen";

export const metadata: Metadata = { title: "Usage" };

export default function Page() {
  return (
    <TabServer>
      <UsageScreen />
    </TabServer>
  );
}
