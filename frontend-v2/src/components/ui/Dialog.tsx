"use client";

import { useRef, useState, type MouseEvent, type PointerEvent, type ReactNode, type RefObject } from "react";
import { createPortal } from "react-dom";

import { cx } from "@/lib/cx";
import { usePointerUI } from "@/lib/layout";

import { Icon } from "./Icon";
import { IconButton } from "./IconButton";
import { useDialog } from "./useDialog";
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
  variant,
}: DialogProps & { variant: "sheet" | "modal" }) {
  const panel = useRef<HTMLDivElement>(null);
  const [drag, setDrag] = useState(0);
  const dragStart = useRef<number | null>(null);
  useDialog(open, onClose, panel, onSubmit, returnFocus);

  if (!open || typeof document === "undefined") {
    return null;
  }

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
    if (drag > 90) onClose();
  }

  function onScrimDown(event: MouseEvent) {
    // A modal's press would otherwise take the focus that closing returns to the opener.
    if (variant === "modal") event.preventDefault();
    onClose();
  }

  const close = (
    <IconButton label="Close" size="sm" onClick={onClose}>
      <Icon name="close" size={18} />
    </IconButton>
  );
  const isSheet = variant === "sheet";
  const start = closeAlign === "start";
  return createPortal(
    <div className={cx(styles.root, isSheet ? styles.rootSheet : styles.rootModal)}>
      <div className={styles.scrim} onMouseDown={onScrimDown} aria-hidden="true" />
      <div
        ref={panel}
        role="dialog"
        aria-modal="true"
        aria-label={title}
        tabIndex={-1}
        className={isSheet ? cx(styles.sheet, tall && styles.sheetTall, still && styles.sheetStill) : cx(styles.modal, size === "lg" && styles.modalLg, size === "xl" && styles.modalXl)}
        style={drag ? { transform: `translateY(${drag}px)`, transition: "none" } : undefined}
      >
        {isSheet ? (
          <div
            className={styles.handle}
            onPointerDown={onPointerDown}
            onPointerMove={onPointerMove}
            onPointerUp={onPointerUp}
            onPointerCancel={onPointerUp}
          >
            <span className={styles.grabber} />
          </div>
        ) : null}
        <div className={cx(styles.head, start && styles.headStart)}>
          {header ?? (
            <div className={styles.heading}>
              <h2 className={styles.title}>
                {title}
                {count !== undefined ? <span className={styles.count}>{count}</span> : null}
              </h2>
              {subtitle ? <p className={styles.subtitle}>{subtitle}</p> : null}
            </div>
          )}
          {hideClose ? null : start ? <span className={styles.closeSlot}>{close}</span> : close}
        </div>
        <div className={cx(styles.body, flush && styles.flush)}>{children}</div>
        {footer ? <div className={styles.footer}>{footer}</div> : null}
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
