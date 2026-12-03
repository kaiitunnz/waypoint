import Link from "next/link";
import type { AnchorHTMLAttributes, ButtonHTMLAttributes, ReactNode, Ref } from "react";

import { cx } from "@/lib/cx";

import styles from "./IconButton.module.css";

interface IconButtonProps extends Omit<ButtonHTMLAttributes<HTMLButtonElement>, "aria-label"> {
  label: string;
  size?: "md" | "sm";
  // Turns the icon once, as a refresh does while it reads.
  spinning?: boolean;
  children: ReactNode;
  ref?: Ref<HTMLButtonElement>;
}

export function IconButton({ label, size = "md", spinning, className, children, type = "button", ...rest }: IconButtonProps) {
  return (
    <button
      {...rest}
      type={type}
      aria-label={label}
      title={label}
      className={cx(styles.button, size === "sm" && styles.sm, spinning && styles.spinning, className)}
    >
      {children}
    </button>
  );
}

interface IconLinkProps extends Omit<AnchorHTMLAttributes<HTMLAnchorElement>, "aria-label"> {
  label: string;
  size?: "md" | "sm";
  children: ReactNode;
}

// An icon button that is a link, so it opens in a new tab and keeps a link's own menu. An in-app href
// is a `next/link`, which navigates without a reload.
export function IconLink({ label, size = "md", className, children, href, ...rest }: IconLinkProps) {
  const props = { ...rest, "aria-label": label, title: label, className: cx(styles.button, size === "sm" && styles.sm, className) };
  return href?.startsWith("/") ? (
    <Link {...props} href={href}>
      {children}
    </Link>
  ) : (
    <a {...props} href={href}>
      {children}
    </a>
  );
}
