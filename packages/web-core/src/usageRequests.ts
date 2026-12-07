// The order in which the Usage page's reads and Refresh presses may land.

export interface RequestTicket {
  generation: number;
  refreshEpoch: number;
}

// A Refresh probes the sources and takes seconds; its answer is the freshest there is. A read that began
// before a Refresh must not overwrite it, whichever lands first.
export class UsageRequests {
  private generation = 0;
  private refreshEpoch = 0;
  private refreshing = false;
  private polling = false;

  // Drops every request in flight: the host or the token changed, or the page went.
  reset(): void {
    this.generation += 1;
    this.polling = false;
    this.refreshing = false;
  }

  // A read starts unless a read or a Refresh is running.
  startPoll(): RequestTicket | null {
    if (this.polling || this.refreshing) return null;
    this.polling = true;
    return this.ticket();
  }

  // A read's answer, or its failure, counts unless the page reset or a Refresh began after the read did.
  pollLands(ticket: RequestTicket): boolean {
    return ticket.generation === this.generation && ticket.refreshEpoch === this.refreshEpoch;
  }

  endPoll(ticket: RequestTicket): void {
    if (ticket.generation === this.generation) this.polling = false;
  }

  startRefresh(): RequestTicket | null {
    if (this.refreshing) return null;
    this.refreshing = true;
    this.refreshEpoch += 1;
    return this.ticket();
  }

  refreshLands(ticket: RequestTicket): boolean {
    return ticket.generation === this.generation;
  }

  endRefresh(ticket: RequestTicket): void {
    if (ticket.generation === this.generation) this.refreshing = false;
  }

  private ticket(): RequestTicket {
    return { generation: this.generation, refreshEpoch: this.refreshEpoch };
  }
}
