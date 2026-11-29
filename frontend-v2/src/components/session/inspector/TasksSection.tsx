import { todoCountText, type TodoProgress } from "@waypoint/web-core/todos";

import { TodoItems } from "@/components/session/cards/TodoItems";

import { Section } from "./Section";
import styles from "./TasksSection.module.css";

export function TasksSection({ progress }: { progress: TodoProgress }) {
  return (
    <Section title="Tasks" count={todoCountText(progress)}>
      <TodoItems todos={progress.todos} className={styles.list} />
    </Section>
  );
}
