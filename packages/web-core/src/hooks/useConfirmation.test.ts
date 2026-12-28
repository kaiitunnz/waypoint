import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { useConfirmation } from "./useConfirmation";

function confirmation() {
  let held: ReturnType<typeof useConfirmation<string>> | null = null;
  function Probe() {
    held = useConfirmation<string>();
    return null;
  }
  renderToStaticMarkup(createElement(Probe));
  return held as unknown as ReturnType<typeof useConfirmation<string>>;
}

describe("useConfirmation", () => {
  it("resolves a question with its answer, once", async () => {
    const { ask, answer } = confirmation();
    const asked = ask("restart?");
    answer(true);
    answer(false);
    await expect(asked).resolves.toBe(true);
  });

  it("declines an open question when a newer one is asked", async () => {
    const { ask, answer } = confirmation();
    const first = ask("restart?");
    const second = ask("restart again?");
    await expect(first).resolves.toBe(false);
    answer(true);
    await expect(second).resolves.toBe(true);
  });
});
