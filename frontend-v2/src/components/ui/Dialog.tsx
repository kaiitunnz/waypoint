"use client";

import { useEffect, useLayoutEffect, useRef, useState, type MouseEvent, type PointerEvent, type ReactNode, type RefObject } from "react";
import { createPortal } from "react-dom";

import { createHistoryLayer } from "@waypoint/web-core/historyLayer";

import { cx } from "@/lib/cx";
import { usePointerUI } from "@/lib/layout";

import { Icon } from "./Icon";
import { IconButton } from "./IconButton";
import { SheetStack } from "./SheetStack";
import { closeTopDialog, isTopDialog, useDialog } from "./useDialog";
import { InSheetContext, sheetStack, useStackedSheet } from "./useStackedSheet";
import styles from "./Dialog.module.css";

interface DialogProps {
  open: boolean;
  onClose: () => void;
  title: string;
  // Shown beside the title.
  count?: ReactNode;
  subtitle?: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
  // No padding around the body, for content that brings its own (lists, pickers).
  flush?: boolean;
  // Modal only.
  size?: "md" | "lg" | "xl";
  // Replaces the title block, for a heading with its own controls; `title` still names the dialog.
  header?: ReactNode;
  // Where the close sits against a heading taller than one line: `center`, or `start` for the
  // top-right corner, level with the heading's first line.
  closeAlign?: "center" | "start";
  // Sheet only: fills the height instead of fitting its content, so what it shows can change without resizing it.
  tall?: boolean;
  // Sheet only: no entry animation, for a sheet that takes the place of one of the same size.
  still?: boolean;
  // The `header` carries its own way out, so the sheet draws no close.
  hideClose?: boolean;
  // The dialog's primary action, run by Enter (see `useDialog`). Omit it for a
  // dialog without one, whose Enter then does nothing.
  onSubmit?: () => void;
  // Takes the focus on close when the opener has gone (see `useDialog`).
  returnFocus?: RefObject<HTMLElement | null>;
  // False for a dialog that already has a history entry of its own, or that navigates: giving the
  // entry up would cancel the navigation.
  pageEntry?: boolean;
}

// Back on the device takes a sheet's page, or the confirmation standing over it first.
function usePageEntry(page: boolean, panel: RefObject<HTMLElement | null>, onClose: () => void) {
  const close = useRef(onClose);
  useEffect(() => {
    close.current = onClose;
  });
  useEffect(() => {
    if (!page) return;
    const layer = createHistoryLayer(window);
    const onBack = () => {
      if (isTopDialog(panel)) return close.current();
      closeTopDialog();
      layer.open(onBack);
    };
    layer.open(onBack);
    return () => layer.close();
  }, [page, panel]);
}

// Opaque with a scrim: dialogs carry text, so they are never glass.
function Surface({
  open,
  onClose,
  title,
  count,
  subtitle,
  children,
  footer,
  flush,
  size = "md",
  header,
  closeAlign = "center",
  tall,
  still,
  hideClose,
  onSubmit,
  returnFocus,
  pageEntry = true,
  variant,
}: DialogProps & { variant: "sheet" | "modal" }) {
  const panel = useRef<HTMLDivElement>(null);
  const [drag, setDrag] = useState(0);
  const dragStart = useRef<number | null>(null);
  const isSheet = variant === "sheet";
  // A sheet over a sheet is a page of it; a modal stands over whatever is there.
  const { place, hasPages, slot, setSlot } = useStackedSheet(open && isSheet, onClose);
  const placed = !isSheet || place !== "waiting";
  const opener = useRef<HTMLElement | null>(null);
  // Taken as it opens: a page's own content hides the button that opened it.
  useLayoutEffect(() => {
    if (open) opener.current = document.activeElement as HTMLElement | null;
  }, [open]);
  useDialog(open && placed, onClose, panel, onSubmit, returnFocus, opener);
  usePageEntry(open && isSheet && place === "page" && pageEntry, panel, onClose);

  if (!open || !placed || typeof document === "undefined") {
    return null;
  }
  const dismiss = hasPages ? sheetStack.closeTop : onClose;

  function onPointerDown(event: PointerEvent<HTMLDivElement>) {
    dragStart.current = event.clientY;
    event.currentTarget.setPointerCapture(event.pointerId);
  }
  function onPointerMove(event: PointerEvent<HTMLDivElement>) {
    if (dragStart.current === null) return;
    setDrag(Math.max(0, event.clientY - dragStart.current));
  }
  function onPointerUp() {
    if (dragStart.current === null) return;
    dragStart.current = null;
    setDrag(0);
    if (drag > 90) dismiss();
  }

  function onScrimDown(event: MouseEvent) {
    // A modal's press would otherwise take the focus that closing returns to the opener.
    if (variant === "modal") event.preventDefault();
    dismiss();
  }

  const close = (
    <IconButton label="Close" size="sm" onClick={onClose}>
      <Icon name="close" size={18} />
    </IconButton>
  );
  const start = closeAlign === "start";
  const heading = header ?? (
    <div className={styles.heading}>
      <h2 className={styles.title}>
        {title}
        {count !== undefined ? <span className={styles.count}>{count}</span> : null}
      </h2>
      {subtitle ? <p className={styles.subtitle}>{subtitle}</p> : null}
    </div>
  );
  const content = (
    <>
      <div className={cx(styles.body, flush && styles.flush, isSheet && tall && styles.bodyTall)}>{children}</div>
      {footer ? <div className={styles.footer}>{footer}</div> : null}
    </>
  );

  if (place === "page" && isSheet) {
    return slot
      ? createPortal(
          <InSheetContext.Provider value>
            <div ref={panel} role="dialog" aria-label={title} tabIndex={-1} data-sheet-page="" data-tall={tall || undefined} className={styles.page}>
              <div className={cx(styles.head, styles.pageHead)}>
                <IconButton label="Back" size="sm" onClick={onClose}>
                  <Icon name="chevron-left" size={20} />
                </IconButton>
                {heading}
              </div>
              {content}
            </div>
          </InSheetContext.Provider>,
          slot,
        )
      : null;
  }

  const head = (
    <div className={cx(styles.head, start && styles.headStart)}>
      {heading}
      {hideClose ? null : start ? <span className={styles.closeSlot}>{close}</span> : close}
    </div>
  );
  return createPortal(
    <div className={cx(styles.root, isSheet ? styles.rootSheet : styles.rootModal)}>
      <div className={styles.scrim} onMouseDown={onScrimDown} aria-hidden="true" />
      <div
        ref={panel}
        role="dialog"
        aria-modal="true"
        aria-label={title}
        tabIndex={-1}
        data-sheet={isSheet ? "" : undefined}
        className={isSheet ? cx(styles.sheet, tall && styles.sheetTall, still && styles.sheetStill) : cx(styles.modal, size === "lg" && styles.modalLg, size === "xl" && styles.modalXl)}
        style={drag ? { transform: `translateY(${drag}px)`, transition: "none" } : undefined}
      >
        {isSheet ? (
          <>
            <div
              className={styles.handle}
              onPointerDown={onPointerDown}
              onPointerMove={onPointerMove}
              onPointerUp={onPointerUp}
              onPointerCancel={onPointerUp}
            >
              <span className={styles.grabber} />
            </div>
            <InSheetContext.Provider value>
              <SheetStack slotRef={setSlot}>
                {head}
                {content}
              </SheetStack>
            </InSheetContext.Provider>
          </>
        ) : (
          <>
            {head}
            {content}
          </>
        )}
      </div>
    </div>,
    document.body,
  );
}

export function Sheet(props: DialogProps) {
  return <Surface {...props} variant="sheet" />;
}

export function Modal(props: DialogProps) {
  return <Surface {...props} variant="modal" />;
}

export function Dialog(props: DialogProps) {
  const pointer = usePointerUI();
  return pointer ? <Modal {...props} /> : <Sheet {...props} />;
}
