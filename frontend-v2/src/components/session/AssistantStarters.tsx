"use client";

import { ASSISTANT_STARTER_PROMPTS } from "@waypoint/web-core/assistant";

import { Icon } from "@/components/ui/Icon";

import styles from "./AssistantStarters.module.css";

// An empty conversation with the assistant: what it is for, and four prompts that send on a tap.
export function AssistantStarters({ onSend }: { onSend: (text: string) => void }) {
  return (
    <div className={styles.starters}>
      <p className={styles.intro}>Your assistant. Ask about this host, or have it inspect and manage your Waypoint sessions.</p>
      {ASSISTANT_STARTER_PROMPTS.map((prompt) => (
        <button key={prompt} type="button" className={styles.prompt} onClick={() => onSend(prompt)}>
          <span>{prompt}</span>
          <Icon name="arrow-up" size={16} />
        </button>
      ))}
    </div>
  );
}
