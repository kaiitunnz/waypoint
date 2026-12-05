export const AGE_SUFFIX = { minute: "m", hour: "h", day: "d", week: "w" } as const;

// "Nov 3": the date an age gives way to.
export const MONTH_DAY = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric" });

export type Age = { unit: "now" | "date" } | { unit: "minute" | "hour" | "day" | "week"; count: number };

// How long ago `seconds` was, in the coarsest unit it rounds to: just now under 45 seconds, then minutes,
// hours, days and up to four weeks, and a date beyond.
export function ageOf(seconds: number): Age {
  if (seconds < 45) return { unit: "now" };
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return { unit: "minute", count: minutes };
  const hours = Math.round(minutes / 60);
  if (hours < 24) return { unit: "hour", count: hours };
  const days = Math.round(hours / 24);
  if (days < 7) return { unit: "day", count: days };
  const weeks = Math.round(days / 7);
  return weeks < 5 ? { unit: "week", count: weeks } : { unit: "date" };
}
