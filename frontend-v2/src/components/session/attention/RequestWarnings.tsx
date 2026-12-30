import styles from "./RequestWarnings.module.css";

// What an approval warns of, above the request.
export function RequestWarnings({ warnings }: { warnings: string[] }) {
  return warnings.map((warning, index) => (
    <p key={`${index}:${warning}`} className={styles.warn}>
      {warning}
    </p>
  ));
}
