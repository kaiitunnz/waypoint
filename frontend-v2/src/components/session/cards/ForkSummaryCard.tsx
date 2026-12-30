import { Clamped } from "./Clamped";
import styles from "./ForkSummaryCard.module.css";
import { Markdown } from "./Markdown";

// What a fork knows of the conversation before its first message.
export function ForkSummaryCard({ text }: { text: string }) {
  return (
    <div className={styles.card} role="note">
      <p className={styles.head}>Summary of the earlier conversation</p>
      <Clamped lines={8} className={styles.body}>
        <Markdown text={text} />
      </Clamped>
    </div>
  );
}
