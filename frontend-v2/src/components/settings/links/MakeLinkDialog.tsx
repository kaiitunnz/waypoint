"use client";

import { useEffect, useMemo, useRef, useState } from "react";

import { ApiError } from "@waypoint/web-core/api";
import { useServerHealths } from "@waypoint/web-core/hooks/useLinks";
import {
  draftWays,
  LINK_WAYS,
  linkCandidate,
  LinkNameTaken,
  makeLink,
  NEW_LINK_DRAFT,
  unreachedAddress,
  type LinkAddresses,
  type LinkCandidate,
  type LinkEnd,
  type LinkWayName,
  type UnreachedAddress,
} from "@waypoint/web-core/links";
import type { SavedServer } from "@waypoint/web-core/servers";
import type { LinkView, ServerRef } from "@waypoint/web-core/types";

import { useFormFailure } from "@/components/errors/useFormFailure";
import { AddServerDialog, type SignInStart } from "@/components/hosts/AddServerDialog";
import { EditServerDialog } from "@/components/hosts/EditServerDialog";
import { Button } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import { Flyout } from "@/components/ui/Flyout";
import { Icon } from "@/components/ui/Icon";
import { Menu, MenuItem } from "@/components/ui/Popover";
import { RefusalDialog } from "@/components/ui/RefusalDialog";
import { useToast } from "@/components/ui/Toast";
import { usePointerUI } from "@/lib/layout";

import { LinkAddressField, UnreachableDialog } from "./AddressDialogs";
import styles from "./LinkDialogs.module.css";
import { EndpointPicker, RouteDiagram, type Lane, type WireState } from "./RouteDiagram";
import type { LinkSurroundings } from "./useLinkSurroundings";

const LINK_FAILED = "Couldn’t link the servers";

const STATUS: Record<Exclude<LinkCandidate, "ready" | "checking">, string> = {
  linked: "Already linked",
  update: "Needs an update",
  signin: "Sign in",
};

interface MakeLinkDialogProps {
  here: ServerRef;
  links: LinkView[];
  surroundings: LinkSurroundings;
  // The saved server picked already, and whether to start linking with it at once.
  initial: { server: string | null; start: boolean };
  reload: () => Promise<void>;
  onClose: () => void;
}

export function MakeLinkDialog({ here, links, surroundings, initial, reload, onClose }: MakeLinkDialogProps) {
  const { host, token, self, others } = surroundings;
  const pointer = usePointerUI();
  const { toast } = useToast();
  const failure = useFormFailure("link");
  const urls = useMemo(() => others.map((server) => server.url), [others]);
  const healths = useServerHealths(urls);
  const candidates = others.map((server) => ({ server, status: linkCandidate(server, healths.get(server.url), links) }));

  const [picked, setPicked] = useState(initial.server);
  const [draft, setDraft] = useState(NEW_LINK_DRAFT);
  const [typed, setTyped] = useState<Partial<LinkAddresses>>({});
  // Where each way's check stands while the link is being made.
  const [steps, setSteps] = useState<Partial<Record<LinkWayName, WireState>>>({});
  const [busy, setBusy] = useState(false);
  const [unreached, setUnreached] = useState<UnreachedAddress | null>(null);
  // The way whose address is being typed.
  const [repair, setRepair] = useState<UnreachedAddress | null>(null);
  const [refused, setRefused] = useState<{ kind: "update" } | { kind: "name"; end: "here" | "there" } | null>(null);
  // Null until the person opens or closes the menu.
  const [menu, setMenu] = useState<boolean | null>(null);
  const [signing, setSigning] = useState<SignInStart | null>(null);
  const [renaming, setRenaming] = useState<SavedServer | null>(null);
  const trigger = useRef<HTMLButtonElement>(null);

  const ready = candidates.filter((candidate) => candidate.status === "ready");
  const checked = candidates.every((candidate) => candidate.status !== "checking");
  const sole = checked && ready.length === 1 ? ready[0].server.key : null;
  const target = others.find((server) => server.key === (picked ?? sole)) ?? null;
  const targetId = target ? (healths.get(target.url)?.id ?? target.id) : null;
  const hereEnd: LinkEnd = { host, token, ref: here };
  const there: LinkEnd | null =
    target?.token && targetId ? { host: target.url, token: target.token, ref: { id: targetId, name: target.name } } : null;
  const addresses: LinkAddresses = { thereAt: typed.thereAt ?? target?.url ?? "", hereAt: typed.hereAt ?? host };
  const ways = draftWays(draft);
  const wanted = LINK_WAYS.filter((way) => ways[way]);
  const able = Boolean(there) && wanted.length > 0 && !busy;

  async function submit() {
    if (!there || !wanted.length || busy) return;
    setBusy(true);
    setRepair(null);
    failure.clear();
    setSteps(Object.fromEntries(wanted.map((way) => [way, "waiting"])));
    try {
      const wrong = await unreachedAddress(hereEnd, there, wanted, addresses, (way, step) => setSteps((current) => ({ ...current, [way]: step })));
      if (wrong) {
        setUnreached(wrong);
        return;
      }
      await makeLink(hereEnd, there, ways, addresses);
      await reload();
      toast({ message: `Linked ${here.name} and ${there.ref.name}.` });
      onClose();
    } catch (error) {
      if (error instanceof LinkNameTaken) setRefused({ kind: "name", end: error.end });
      else if (error instanceof ApiError && error.code === "link-unsupported") setRefused({ kind: "update" });
      else {
        failure.say(error, { title: LINK_FAILED, retry: () => void submit() });
        // What was left half made is in the list, with the way to finish it.
        if (error instanceof ApiError && error.code === "link-unfinished") {
          await reload();
          onClose();
        }
      }
    } finally {
      setBusy(false);
      setSteps({});
    }
  }

  // "Try again" on a link whose linking was dropped starts it over once the other server is known.
  const started = useRef(false);
  useEffect(() => {
    if (!initial.start || started.current || !there) return;
    started.current = true;
    void submit();
  });

  // With several to pick from, the choice is offered at once.
  const menuOpen = menu ?? (checked && !picked && ready.length > 1);

  function pick(key: string) {
    trigger.current?.focus({ preventScroll: true });
    setMenu(false);
    if (key !== target?.key) {
      setPicked(key);
      setTyped({});
      setRepair(null);
    }
  }

  function signIn(server: SavedServer) {
    setMenu(false);
    setPicked(server.key);
    setSigning({ url: server.url, name: server.name, serverKey: server.key });
  }

  const lane = (way: LinkWayName): Lane => {
    const { on, read, reopen } = draft[way];
    const failed = (repair ?? unreached)?.way === way;
    const held = busy || failed;
    return {
      on,
      read,
      reopen,
      wire: failed ? "failed" : on ? (steps[way] ?? null) : null,
      disabled: { access: held, read: held || !on, reopen: held || !on },
    };
  };

  const end = (which: "here" | "there") => (which === "here" ? self : target);
  const wayNames = (way: LinkWayName) => (way === "outgoing" ? [here.name, there?.ref.name ?? ""] : [there?.ref.name ?? "", here.name]);
  const taken = refused?.kind === "name" ? end(refused.end) : null;
  const sameName = target?.name.toLowerCase() === here.name.toLowerCase();
  const count = others.length + 1;

  return (
    <Dialog
      open
      onClose={onClose}
      title="Link a server"
      size="lg"
      onSubmit={able ? () => void submit() : undefined}
      footer={
        <>
          <Button variant="text" className={styles.cancel} disabled={busy} onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" className={styles.main} disabled={!able} onClick={() => void submit()}>
            {busy ? "Linking…" : repair ? "Retry link" : "Link servers"}
          </Button>
        </>
      }
    >
      <RouteDiagram
        from={here.name}
        to={target?.name ?? "the other server"}
        picker={<EndpointPicker ref={trigger} name={target?.name ?? null} open={menuOpen} fixed={busy || Boolean(repair)} onPress={() => setMenu(!menuOpen)} />}
        lanes={{ outgoing: lane("outgoing"), incoming: lane("incoming") }}
        onToggle={(way, key, next) =>
          setDraft((current) => ({ ...current, [way]: { ...current[way], [key === "access" ? "on" : key]: next } }))
        }
      />
      <Flyout open={menuOpen} onClose={() => setMenu(false)} triggerRef={trigger} title="Server to link" width={270} align="right" flush menu={count}>
        <Menu label="Server to link">
          {candidates.map(({ server, status }) => (
            <MenuItem
              key={server.key}
              selected={server.key === target?.key}
              disabled={status === "linked" || status === "update" || status === "checking"}
              onSelect={() => (status === "signin" ? signIn(server) : pick(server.key))}
            >
              <span className={styles.menuCheck}>{server.key === target?.key ? <Icon name="check" size={16} /> : null}</span>
              <span className={styles.menuName}>{server.name}</span>
              {status === "ready" || status === "checking" ? null : <span className={styles.menuStatus}>{STATUS[status]}</span>}
            </MenuItem>
          ))}
          <MenuItem
            onSelect={() => {
              setMenu(false);
              setSigning({ url: "", name: "" });
            }}
          >
            <span className={styles.menuCheck}>
              <Icon name="plus" size={16} />
            </span>
            <span className={styles.menuName}>Add server</span>
          </MenuItem>
        </Menu>
      </Flyout>
      {repair && there ? (
        <div className={styles.repair}>
          <LinkAddressField
            caller={wayNames(repair.way)[0]}
            reached={wayNames(repair.way)[1]}
            value={repair.way === "outgoing" ? addresses.thereAt : addresses.hereAt}
            error={`${wayNames(repair.way)[0]} couldn’t reach this address.`}
            autoFocus={pointer}
            onChange={(value) => setTyped((current) => ({ ...current, [repair.way === "outgoing" ? "thereAt" : "hereAt"]: value }))}
          />
        </div>
      ) : null}

      {unreached ? (
        <UnreachableDialog
          unreached={unreached}
          caller={wayNames(unreached.way)[0]}
          reached={wayNames(unreached.way)[1]}
          onChange={() => {
            setRepair(unreached);
            setUnreached(null);
          }}
          onClose={() => setUnreached(null)}
        />
      ) : null}
      {refused?.kind === "update" && target ? (
        <RefusalDialog
          refusal={{
            title: `${target.name} needs an update`,
            detail: `Update Waypoint on ${target.name} before linking to ${here.name}.`,
            action: { label: "Choose another server", onSelect: () => setMenu(true) },
          }}
          onClose={() => setRefused(null)}
        />
      ) : null}
      {taken ? (
        <RefusalDialog
          refusal={{
            title: "Name already in use",
            detail: sameName ? `Both servers are named ${here.name}.` : `Another linked server is named ${taken.name}.`,
            action: { label: `Rename ${taken.name}`, onSelect: () => setRenaming(sameName ? target : taken) },
          }}
          onClose={() => setRefused(null)}
        />
      ) : null}
      {renaming ? (
        <EditServerDialog
          server={renaming}
          focus="name"
          onClose={() => {
            setRenaming(null);
            // This server's name in the diagram is the one it answers with.
            void reload();
          }}
        />
      ) : null}
      {signing ? (
        <AddServerDialog
          stay
          start={signing}
          onClose={() => setSigning(null)}
          onConnected={() => setSigning(null)}
        />
      ) : null}
    </Dialog>
  );
}
