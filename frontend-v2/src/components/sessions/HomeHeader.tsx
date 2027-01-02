"use client";

import { useEffect, useRef } from "react";

import { HostSwitcher } from "@/components/hosts/HostSwitcher";
import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import { IconButton } from "@/components/ui/IconButton";
import { cx } from "@/lib/cx";
import { usePointerUI } from "@/lib/layout";

import styles from "./HomeHeader.module.css";
import { SessionSearchField } from "./SessionSearchField";

interface HomeHeaderProps {
  phone: boolean;
  query: string;
  onQuery: (query: string) => void;
  // Phone: whether the search field is showing.
  searchOpen: boolean;
  onSearchOpen: (open: boolean) => void;
  onNew: () => void;
  // Touch: tapping the title opens the session switcher.
  onTitle: () => void;
}

export function HomeHeader({
  phone,
  query,
  onQuery,
  searchOpen,
  onSearchOpen,
  onNew,
  onTitle,
}: HomeHeaderProps) {
  const pointer = usePointerUI();
  const field = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (searchOpen && phone) field.current?.focus();
  }, [searchOpen, phone]);

  const search = (
    <SessionSearchField
      ref={field}
      className={styles.search}
      value={query}
      placeholder="Search sessions"
      aria-label="Search sessions"
      onChange={onQuery}
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        onQuery("");
        if (phone) onSearchOpen(false);
      }}
    />
  );

  return (
    <>
      <header className={cx(styles.header, !phone && styles.full)}>
        <h1 className={styles.title}>
          {pointer ? (
            "Sessions"
          ) : (
            <button type="button" className={styles.titleButton} aria-haspopup="dialog" onClick={onTitle}>
              Sessions
            </button>
          )}
        </h1>
        <HostSwitcher lists />
        {phone ? (
          <>
            <span className={styles.grow} />
            <IconButton
              label={searchOpen ? "Close search" : "Search sessions"}
              onClick={() => {
                if (searchOpen) onQuery("");
                onSearchOpen(!searchOpen);
              }}
            >
              <Icon name={searchOpen ? "close" : "search"} size={21} />
            </IconButton>
          </>
        ) : (
          search
        )}
        {/* The plus alone leaves the server's name its room on a phone. */}
        <Button variant="primary" onClick={onNew} aria-label={phone ? "New session" : undefined}>
          <Icon name="plus" size={18} strokeWidth={2.2} />
          {phone ? null : "New session"}
        </Button>
      </header>
      {phone && searchOpen ? <div className={styles.searchRow}>{search}</div> : null}
    </>
  );
}
