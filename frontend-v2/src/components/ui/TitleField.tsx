"use client";

import { useId } from "react";

import { usePointerUI } from "@/lib/layout";

import { Field, TextInput } from "./Field";
import { StagedDot } from "./StagedDot";
import styles from "./TitleField.module.css";

interface TitleFieldProps {
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  disabled?: boolean;
  staged?: boolean;
}

export function TitleField({ value, onChange, placeholder, disabled, staged }: TitleFieldProps) {
  const pointer = usePointerUI();
  const id = useId();
  if (pointer) {
    return (
      <Field label="Title" htmlFor={id} staged={staged}>
        <TextInput id={id} value={value} placeholder={placeholder} disabled={disabled} onChange={(event) => onChange(event.target.value)} />
      </Field>
    );
  }
  return (
    <label className={styles.row}>
      <span>Title</span>
      {staged ? <StagedDot className={styles.staged} /> : null}
      <input value={value} placeholder={placeholder} disabled={disabled} onChange={(event) => onChange(event.target.value)} />
    </label>
  );
}
