import type { ProviderDetailsView } from "@waypoint/web-core/usagePage";

import { Cut } from "@/components/ui/Reveal";

import { CardHeading } from "./CardHeading";
import styles from "./ProviderDetails.module.css";

// A provider account's 7 days: only the figures the provider reports.
export function ProviderDetails({ details }: { details: ProviderDetailsView }) {
  const { stats, models } = details;
  const tokens = models.some((model) => model.tokens !== null);
  const cost = models.some((model) => model.cost !== null);
  return (
    <div className={styles.details}>
      <CardHeading>Last 7 days, all models</CardHeading>
      {stats.length > 0 ? (
        <dl className={styles.stats}>
          {stats.map((stat) => (
            <div key={stat.key} className={styles.stat}>
              <dt>{stat.label}</dt>
              <dd>{stat.value}</dd>
            </div>
          ))}
        </dl>
      ) : null}
      {models.length > 0 ? (
        <table className={styles.models}>
          <thead>
            <tr>
              <th scope="col">Model</th>
              {tokens ? <th scope="col">Tokens</th> : null}
              {cost ? <th scope="col">Cost</th> : null}
            </tr>
          </thead>
          <tbody>
            {models.map((model) => (
              <tr key={model.model}>
                <th scope="row">
                  <Cut text={model.model} mono className="mono" />
                </th>
                {tokens ? <td>{model.tokens ?? "—"}</td> : null}
                {cost ? <td>{model.cost ?? "—"}</td> : null}
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
    </div>
  );
}
