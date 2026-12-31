import { Clamped } from "./Clamped";
import styles from "./ForkSummaryCard.module.css";
import { Markdown } from "./Markdown";

// What a fork knows of the conversation before its first message. ``keepsMore`` says it also
// knows some messages word for word that the page does not show.
export function ForkSummaryCard({ text, keepsMore }: { text: string; keepsMore?: boolean }) {
  return (
    <div className={styles.card} role="note">
      <p className={styles.head}>Summary of the earlier conversation</p>
      <Clamped lines={8} className={styles.body}>
        <Markdown text={text} />
      </Clamped>
      {keepsMore ? <p className={styles.foot}>Some recent messages are kept word for word too.</p> : null}
    </div>
  );
}
