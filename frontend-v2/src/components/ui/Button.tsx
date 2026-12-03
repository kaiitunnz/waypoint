import type { ButtonHTMLAttributes, ReactNode, Ref } from "react";

import { cx } from "@/lib/cx";

import styles from "./Button.module.css";

export type ButtonVariant = "primary" | "secondary" | "text" | "danger";

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: ButtonVariant;
  size?: "md" | "sm";
  block?: boolean;
  busy?: boolean;
  // Rings while focused on a pointer client, for a button a dialog focuses for the person.
  focusRing?: boolean;
  children: ReactNode;
  ref?: Ref<HTMLButtonElement>;
};

// One filled primary per card or screen; everything else is a quiet or text button.
export function Button({
  variant = "secondary",
  size = "md",
  block,
  busy,
  focusRing,
  className,
  type = "button",
  disabled,
  children,
  ...rest
}: ButtonProps) {
  return (
    <button
      {...rest}
      type={type}
      className={cx(
        styles.button,
        styles[variant],
        size === "sm" && styles.sm,
        block && styles.block,
        focusRing && styles.focusRing,
        className,
      )}
      disabled={disabled || busy}
      aria-busy={busy || undefined}
    >
      {children}
    </button>
  );
}
