"use client";

import { useEffect, useRef, useState } from "react";

import { ApiError, checkLinks, fetchLinks, updateLink } from "@waypoint/web-core/api";
import { errorSentence, refusalKind } from "@waypoint/web-core/errors";
import { useServerNow } from "@waypoint/web-core/hooks/useServerNow";
import {
  isAddressRefusal,
  LINK_WAYS,
  linkAgo,
  linkNotice,
  linkState,
  linkWayView,
  makeLink,
  removeLinkWays,
  setLinkGrant,
  unreachedAddress,
  unreachedSentence,
  type LinkEnd,
  type LinkWayName,
  type UnreachedAddress,
} from "@waypoint/web-core/links";
import type { SavedServer } from "@waypoint/web-core/servers";
import type { LinkGrants, LinkView, ServerRef } from "@waypoint/web-core/types";

import { useFormFailure } from "@/components/errors/useFormFailure";
import { AddServerDialog, type SignInStart } from "@/components/hosts/AddServerDialog";
import { Button } from "@/components/ui/Button";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { Dialog } from "@/components/ui/Dialog";
import { Icon } from "@/components/ui/Icon";
import { SettingsRow, SettingsSection } from "@/components/ui/Settings";
import { StatusLamp } from "@/components/ui/StatusLamp";
import { useToast } from "@/components/ui/Toast";

import { AddressDialog, UnreachableDialog } from "./AddressDialogs";
import styles from "./LinkDialogs.module.css";
import { RouteDiagram, type Lane, type LaneSwitch } from "./RouteDiagram";
import type { LinkSurroundings } from "./useLinkSurroundings";

const CHANGE_FAILED = "Couldn’t change the link";
const NEW_WAY: LinkGrants = { read: true, reopen: true };

// What a way had when it was turned off here, for turning it on again.
type Remembered = LinkGrants & { address?: string };

interface LinkDialogProps {
  link: LinkView;
  here: ServerRef;
  surroundings: LinkSurroundings;
  reload: () => Promise<void>;
  onClose: () => void;
  // The link has left the list.
  onRemoved: () => void;
  // Starts linking with the saved server `server` again, at once where `start` is set.
  onLink: (server: string | null, start: boolean) => void;
}

export function LinkDialog({ link, here, surroundings, reload, onClose, onRemoved, onLink }: LinkDialogProps) {
  const { host, token, others } = surroundings;
  const { toast } = useToast();
  const failure = useFormFailure("link");
  const now = useServerNow();
  // The other server's entry on this device, and its sign-in where it holds one.
  const other: SavedServer | undefined = others.find((server) => server.id === link.server_id);
  const signedIn = Boolean(other?.token);
  const hereEnd: LinkEnd = { host, token, ref: here };
  const thereEnd: LinkEnd | null = other?.token
    ? { host: other.url, token: other.token, ref: { id: link.server_id, name: link.name } }
    : null;

  const [changing, setChanging] = useState<{ way: LinkWayName; key: LaneSwitch } | null>(null);
  const [failedWay, setFailedWay] = useState<LinkWayName | null>(null);
  const [unreached, setUnreached] = useState<UnreachedAddress | null>(null);
  // The address being edited, and whether saving it turns its way on.
  const [editing, setEditing] = useState<{ way: LinkWayName; start: string; turnOn: boolean } | null>(null);
  const [confirm, setConfirm] = useState<"remove" | "stop" | null>(null);
  const [details, setDetails] = useState(false);
  const [signing, setSigning] = useState<SignInStart | null>(null);
  const [trying, setTrying] = useState(false);
  // Where the other server calls this one, which only it keeps.
  const [callsHere, setCallsHere] = useState<string | null>(null);
  const remembered = useRef<Partial<Record<LinkWayName, Remembered>>>({});
  // The switch pressed, which takes the focus back once the change is over.
  const pressed = useRef<HTMLElement | null>(null);
  // Set while the waiting messages are counted, before anything is changed.
  const counting = useRef(false);

  const otherUrl = other?.url;
  const otherToken = other?.token;
  const incomingOn = Boolean(link.incoming);
  useEffect(() => {
    if (!otherUrl || !otherToken || !incomingOn) return;
    let active = true;
    fetchLinks(otherUrl, otherToken)
      .then((theirs) => {
        const held = theirs?.links.find((entry) => entry.server_id === here.id);
        if (active) setCallsHere(held?.outgoing?.address ?? null);
      })
      .catch(() => {
        if (active) setCallsHere(null);
      });
    return () => {
      active = false;
    };
  }, [otherUrl, otherToken, incomingOn, here.id, link.incoming?.since]);

  useEffect(() => {
    if (changing || !pressed.current) return;
    // A switch loses the focus while it is disabled; a dialog that has taken it keeps it.
    const lost = !document.activeElement || document.activeElement === document.body;
    if (lost && pressed.current.isConnected) pressed.current.focus({ preventScroll: true });
    pressed.current = null;
  }, [changing]);

  const state = linkState(link);
  const notice = linkNotice(link, here.name);
  const hasWay = Boolean(link.outgoing || link.incoming);
  const reached = (way: LinkWayName) => (way === "outgoing" ? link.name : here.name);
  const caller = (way: LinkWayName) => (way === "outgoing" ? here.name : link.name);
  const knownAddress = (way: LinkWayName) =>
    (way === "outgoing" ? (link.outgoing?.address ?? otherUrl) : (callsHere ?? host)) ?? "";

  // Runs a change of `way`, whose switch shows the confirmed value until it is read again.
  async function change(way: LinkWayName, key: LaneSwitch, run: () => Promise<void>) {
    pressed.current = document.activeElement as HTMLElement | null;
    failure.clear();
    setFailedWay(null);
    setChanging({ way, key });
    try {
      await run();
      await reload();
    } catch (error) {
      failure.say(error, { title: CHANGE_FAILED, retry: () => void change(way, key, run) });
      // A change that went through in part is shown as it now stands.
      await reload();
    } finally {
      setChanging(null);
    }
  }

  function turnOff(way: LinkWayName) {
    const held = link[way];
    if (held) {
      const address = way === "outgoing" ? link.outgoing?.address : (callsHere ?? undefined);
      remembered.current[way] = { read: held.read, reopen: held.reopen, address };
    }
    void change(way, "access", () => removeLinkWays(hereEnd, link.server_id, way));
  }

  async function turnOn(way: LinkWayName, address: string) {
    if (!thereEnd) return;
    pressed.current = document.activeElement as HTMLElement | null;
    const grants = remembered.current[way] ?? NEW_WAY;
    const addresses = way === "outgoing" ? { thereAt: address, hereAt: host } : { thereAt: otherUrl ?? "", hereAt: address };
    failure.clear();
    setFailedWay(null);
    setChanging({ way, key: "access" });
    try {
      const wrong = await unreachedAddress(hereEnd, thereEnd, [way], addresses);
      if (wrong) {
        setUnreached(wrong);
        setFailedWay(way);
        return;
      }
      await makeLink(hereEnd, thereEnd, { [way]: { read: grants.read, reopen: grants.reopen } }, addresses);
      await reload();
    } catch (error) {
      failure.say(error, { title: CHANGE_FAILED, retry: () => void turnOn(way, address) });
      await reload();
    } finally {
      setChanging(null);
    }
  }

  async function onToggle(way: LinkWayName, key: LaneSwitch, next: boolean) {
    if (changing || counting.current) return;
    if (key !== "access") {
      const value: Partial<LinkGrants> = { [key]: next };
      void change(way, key, () => setLinkGrant(hereEnd, thereEnd, link.server_id, way, value));
      return;
    }
    if (next) {
      void turnOn(way, remembered.current[way]?.address ?? knownAddress(way));
      return;
    }
    const rest = LINK_WAYS.some((name) => name !== way && link[name]);
    if (!rest) {
      setConfirm("remove");
      return;
    }
    if (way === "incoming") {
      // Turning this way off drops what waits from it, so the count is read now.
      counting.current = true;
      try {
        const fresh = await fetchLinks(host, token);
        const waiting = fresh?.links.find((entry) => entry.server_id === link.server_id)?.waiting ?? 0;
        if (waiting > 0) {
          await reload();
          setConfirm("stop");
          return;
        }
      } catch (error) {
        failure.say(error, { title: CHANGE_FAILED, retry: () => void onToggle(way, key, next) });
        return;
      } finally {
        counting.current = false;
      }
    }
    turnOff(way);
  }

  async function tryAgain() {
    if (trying) return;
    setTrying(true);
    failure.clear();
    try {
      const settled = await checkLinks(host, token);
      const found = settled.links.find((entry) => entry.server_id === link.server_id);
      await reload();
      if (!found) onLink(other?.key ?? null, true);
      else if (linkState(found) === "linked") toast({ message: `Linked ${here.name} and ${found.name}.` });
      else if (linkState(found) === "unfinished") {
        toast({
          key: "link",
          tone: "error",
          message: `${link.name} did not answer. The link is not finished.`,
          action: { label: "Retry", onSelect: () => void tryAgain() },
        });
      }
    } catch (error) {
      failure.say(error, { title: "Couldn’t finish the link", retry: () => void tryAgain() });
    } finally {
      setTrying(false);
    }
  }

  async function remove() {
    await removeLinkWays(hereEnd, link.server_id, "both");
    await reload();
    onRemoved();
  }

  async function saveAddress(way: LinkWayName, address: string): Promise<string | null> {
    const wrong = `${caller(way)} couldn’t reach this address.`;
    try {
      if (way === "outgoing") await updateLink(host, token, link.server_id, { address });
      else if (thereEnd) await updateLink(thereEnd.host, thereEnd.token, here.id, { address });
      if (way === "incoming") setCallsHere(address);
      await reload();
      return null;
    } catch (error) {
      if (isAddressRefusal(error)) return error.code === "link-unreachable" ? wrong : unreachedSentence(error, caller(way), reached(way));
      if (error instanceof ApiError || refusalKind(error)) return errorSentence(error, CHANGE_FAILED);
      failure.say(error, { title: CHANGE_FAILED });
      return errorSentence(error, CHANGE_FAILED);
    }
  }

  const lane = (way: LinkWayName): Lane => {
    const view = linkWayView(link, way, signedIn);
    const busy = changing !== null;
    const broken = failedWay === way;
    const signInFirst = `Sign in to ${link.name} to change this`;
    return {
      on: view.on,
      read: view.read,
      reopen: view.reopen,
      wire: broken ? "failed" : changing?.way === way ? (changing.key === "access" && !view.on ? "checking" : "applying") : null,
      disabled: {
        access: busy || (!view.switchable && signInFirst),
        read: busy || (!view.grantable && (view.on ? signInFirst : true)),
        reopen: busy || (!view.grantable && (view.on ? signInFirst : true)),
      },
    };
  };

  const legs = LINK_WAYS.filter((way) => link[way]).map((way) => ({
    way,
    // The other server keeps where it calls this one, so it is read only with a sign-in there.
    address: way === "outgoing" ? (link.outgoing?.address ?? null) : signedIn ? callsHere : null,
    used: link[way]?.used_at ?? null,
  }));

  const forget = (
    <Button variant="secondary" className={styles.main} onClick={() => void remove().catch((error) => failure.say(error, { title: "Couldn’t remove the link" }))}>
      Remove from list
    </Button>
  );
  const footer =
    state === "removed" ? (
      forget
    ) : state === "ended" ? (
      <>
        {forget}
        <Button variant="primary" className={styles.main} onClick={() => onLink(other?.key ?? null, false)}>
          Link again
        </Button>
      </>
    ) : (
      <>
        <Button variant="danger" className={styles.removeLink} onClick={() => setConfirm("remove")}>
          Remove link…
        </Button>
        {state === "unfinished" ? (
          <Button variant="primary" className={styles.main} busy={trying} onClick={() => void tryAgain()}>
            Try again
          </Button>
        ) : null}
      </>
    );

  return (
    <Dialog open onClose={onClose} title={`Link with ${link.name}`} size="lg" footer={footer}>
      <RouteDiagram
        from={here.name}
        to={link.name}
        lanes={hasWay ? { outgoing: lane("outgoing"), incoming: lane("incoming") } : null}
        onToggle={(way, key, next) => void onToggle(way, key, next)}
      />
      {notice ? (
        <p className={styles.notice}>
          {state === "unfinished" ? (
            <span>
              <StatusLamp state="needs" size="sm" flat />
            </span>
          ) : null}
          <span>{notice}</span>
        </p>
      ) : null}
      {hasWay && !signedIn ? (
        <div className={styles.signIn}>
          <Icon name="lock" size={17} />
          <p>Signed out of {link.name}</p>
          <Button
            variant="secondary"
            size="sm"
            onClick={() => setSigning({ url: other?.url ?? link.outgoing?.address ?? "", name: link.name, serverKey: other?.key })}
          >
            Sign in
          </Button>
        </div>
      ) : null}
      {hasWay ? (
        <div>
          <button type="button" className={styles.disclosure} aria-expanded={details} onClick={() => setDetails((value) => !value)}>
            <span>Addresses & activity</span>
            <Icon name={details ? "chevron-up" : "chevron-down"} size={16} />
          </button>
          {details
            ? legs.map(({ way, address, used }) => (
                <section key={way} className={styles.leg}>
                  <h3>
                    {caller(way)} to {reached(way)}
                  </h3>
                  <SettingsSection>
                    {address ? (
                      <SettingsRow label="Address" detail={address.replace(/^https?:\/\//, "")} mono onPress={() => setEditing({ way, start: address, turnOn: false })} />
                    ) : null}
                    <SettingsRow label="Last used" detail={(used && linkAgo(used, now)) || "Never"} />
                  </SettingsSection>
                </section>
              ))
            : null}
        </div>
      ) : null}
      {hasWay && link.waiting > 0 ? (
        <div className={styles.waiting}>
          <SettingsRow label={`Waiting messages from ${link.name}`} control={<span className={styles.count}>{link.waiting}</span>} />
        </div>
      ) : null}

      <ConfirmDialog
        open={confirm === "remove"}
        title={`Remove link with ${link.name}?`}
        detail={`The link ends on ${here.name} immediately. ${link.name} will be told when it answers.`}
        note={
          link.waiting > 0 ? (
            <p className={styles.consequence}>
              <strong>
                {link.waiting} waiting {link.waiting === 1 ? "message" : "messages"}
              </strong>{" "}
              from {link.name} will be dropped.
            </p>
          ) : null
        }
        confirmLabel="Remove link"
        failureTitle="Couldn’t remove the link"
        onConfirm={remove}
        onClose={() => setConfirm(null)}
      />
      <ConfirmDialog
        open={confirm === "stop"}
        title={`Stop messages from ${link.name}?`}
        detail={`${link.waiting} waiting ${link.waiting === 1 ? "message" : "messages"} from ${link.name} will be dropped.`}
        confirmLabel="Turn off"
        failureTitle={CHANGE_FAILED}
        onConfirm={async () => {
          await removeLinkWays(hereEnd, link.server_id, "incoming");
          await reload();
        }}
        onClose={() => setConfirm(null)}
      />
      {unreached ? (
        <UnreachableDialog
          unreached={unreached}
          caller={caller(unreached.way)}
          reached={reached(unreached.way)}
          onChange={() => {
            setEditing({ way: unreached.way, start: unreached.address, turnOn: true });
            setUnreached(null);
          }}
          onClose={() => {
            setUnreached(null);
            setFailedWay(null);
          }}
        />
      ) : null}
      {editing ? (
        <AddressDialog
          caller={caller(editing.way)}
          reached={reached(editing.way)}
          start={editing.start}
          onSave={async (address) => {
            if (!editing.turnOn) return saveAddress(editing.way, address);
            void turnOn(editing.way, address);
            return null;
          }}
          onClose={() => {
            setEditing(null);
            setFailedWay(null);
          }}
        />
      ) : null}
      {signing ? <AddServerDialog stay start={signing} onClose={() => setSigning(null)} onConnected={() => setSigning(null)} /> : null}
    </Dialog>
  );
}
