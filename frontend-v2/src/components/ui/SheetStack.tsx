import type { ReactNode, Ref } from "react";

import { cx } from "@/lib/cx";

import styles from "./SheetStack.module.css";
import { InSheetContext } from "./useStackedSheet";

// A host's own content with the place its pages show over it.
export function SheetStack({ children, slotRef, className }: { children: ReactNode; slotRef: Ref<HTMLDivElement>; className?: string }) {
  return (
    <InSheetContext.Provider value>
      <div className={styles.stack}>
        <div className={cx(styles.content, className)}>{children}</div>
        <div ref={slotRef} className={styles.pages} />
      </div>
    </InSheetContext.Provider>
  );
}
