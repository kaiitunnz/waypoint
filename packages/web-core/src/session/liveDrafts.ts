// The unsent text of each mounted field, by draft key. A field that replaces another on the same key
// mounts before the old one has written its latest text.
const fields = new Map<string, () => string>();

export function watchDraft(key: string, read: () => string): () => void {
  fields.set(key, read);
  return () => {
    if (fields.get(key) === read) fields.delete(key);
  };
}

export function liveDraft(key: string): string | undefined {
  return fields.get(key)?.();
}
