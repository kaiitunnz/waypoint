import { describe, expect, it } from "vitest";

import { UsageRequests } from "./usageRequests";

const poll = (requests: UsageRequests) => {
  const ticket = requests.startPoll();
  if (!ticket) throw new Error("the read did not start");
  return ticket;
};
const refresh = (requests: UsageRequests) => {
  const ticket = requests.startRefresh();
  if (!ticket) throw new Error("the Refresh did not start");
  return ticket;
};

describe("UsageRequests", () => {
  it("lands a read nothing came between", () => {
    const requests = new UsageRequests();
    const read = poll(requests);
    expect(requests.pollLands(read)).toBe(true);
    requests.endPoll(read);
  });

  it("starts one read at a time and another once it ends", () => {
    const requests = new UsageRequests();
    const first = poll(requests);
    expect(requests.startPoll()).toBeNull();
    requests.endPoll(first);
    expect(requests.startPoll()).not.toBeNull();
  });

  it("starts no read while a Refresh runs and one once it ends", () => {
    const requests = new UsageRequests();
    const press = refresh(requests);
    expect(requests.startPoll()).toBeNull();
    requests.endRefresh(press);
    expect(requests.startPoll()).not.toBeNull();
  });

  it("starts one Refresh at a time", () => {
    const requests = new UsageRequests();
    const press = refresh(requests);
    expect(requests.startRefresh()).toBeNull();
    requests.endRefresh(press);
    expect(requests.startRefresh()).not.toBeNull();
  });

  it("drops a read that began before a Refresh, whether it lands before the Refresh or after", () => {
    const requests = new UsageRequests();
    const read = poll(requests);
    const press = refresh(requests);
    expect(requests.pollLands(read)).toBe(false);
    expect(requests.refreshLands(press)).toBe(true);
    requests.endRefresh(press);
    expect(requests.pollLands(read)).toBe(false);
    requests.endPoll(read);
    expect(requests.startPoll()).not.toBeNull();
  });

  it("lands a read that began after the Refresh ended", () => {
    const requests = new UsageRequests();
    requests.endRefresh(refresh(requests));
    expect(requests.pollLands(poll(requests))).toBe(true);
  });

  it("drops a lone read when the page resets, as for a new host", () => {
    const requests = new UsageRequests();
    const read = poll(requests);
    requests.reset();
    expect(requests.pollLands(read)).toBe(false);
  });

  it("does not let a read from before a reset free the new read's slot", () => {
    const requests = new UsageRequests();
    const old = poll(requests);
    requests.reset();
    const next = poll(requests);
    requests.endPoll(old);
    expect(requests.startPoll()).toBeNull();
    requests.endPoll(next);
    expect(requests.startPoll()).not.toBeNull();
  });

  it("does not let a Refresh from before a reset free the new Refresh's slot", () => {
    const requests = new UsageRequests();
    const old = refresh(requests);
    requests.reset();
    expect(requests.refreshLands(old)).toBe(false);
    const next = refresh(requests);
    requests.endRefresh(old);
    expect(requests.startRefresh()).toBeNull();
    expect(requests.startPoll()).toBeNull();
    requests.endRefresh(next);
    expect(requests.startRefresh()).not.toBeNull();
  });
});
