"use client";

import { useMemo, useRef, useState } from "react";

import { useBackendProbe } from "@waypoint/web-core/hooks/useBackendProbe";
import { useServerChecks } from "@waypoint/web-core/hooks/useServerChecks";
import { useTailnetSnapshot } from "@waypoint/web-core/hooks/useTailnetSnapshot";
import {
  buildBackendUrl,
  isCompleteHost,
  parsePort,
  splitBackendUrl,
  type TypedAddress,
} from "@waypoint/web-core/backendAddress";
import {
  buildHostGroups,
  describeHost,
  pageDevice,
  rowKeyFor,
  type HostRow,
  type ServerRowState,
} from "@waypoint/web-core/hostPicker";
import { readRecentHosts } from "@waypoint/web-core/recentHosts";
import { sameOrigin, type SavedServer } from "@waypoint/web-core/servers";
import { DEFAULT_BACKEND_PORT, tailnetSummary, type TailnetSnapshot } from "@waypoint/web-core/tailnet";

import { HostPicker } from "@/components/hosts/HostPicker";
import { ServerDownDialog } from "@/components/hosts/ServerDownDialog";
import { ServerRows } from "@/components/hosts/ServerRows";
import { ThemeToggle } from "@/components/shell/ThemeToggle";
import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import { IconButton } from "@/components/ui/IconButton";
import { Logo } from "@/components/ui/Logo";
import { signOutServer, switchServer, useAuth } from "@/lib/auth";
import { useMultiColumn, usePointerUI } from "@/lib/layout";

import { SignInForm } from "./SignInForm";
import { useConnect } from "./useConnect";
import styles from "./LoginScreen.module.css";

type Choice = Omit<TypedAddress, "portText"> & { name: string };

function choiceFromUrl(url: string, name: string): { choice: Choice; portText: string } | null {
  const address = splitBackendUrl(url);
  return address
    ? { choice: { name, protocol: address.protocol, hostname: address.hostname }, portText: String(address.port) }
    : null;
}

function TailscaleSummary({ snapshot }: { snapshot: TailnetSnapshot | null }) {
  const text = tailnetSummary(snapshot);
  return text ? (
    <span className={styles.summary}>
      <Icon name="tailscale" size={13} />
      {text}
    </span>
  ) : null;
}

interface Down {
  name: string;
  needsHttps: boolean;
  retry: () => Promise<boolean>;
  show: () => void;
}

export function LoginScreen() {
  const { host: defaultHost, notice, gone, servers, current } = useAuth();
  const multiColumn = useMultiColumn();
  const pointer = usePointerUI();
  const [recents] = useState(readRecentHosts);
  const { snapshot, loading, refresh } = useTailnetSnapshot({ kind: "local" });
  const { reach, recheck } = useServerChecks(servers);
  const [query, setQuery] = useState("");
  const [start] = useState(() => choiceFromUrl(defaultHost, current?.name || describeHost(defaultHost, { recents })));
  const [choice, setChoice] = useState(start?.choice ?? null);
  // Kept apart from the choice so the port field survives an invalid host text.
  const [portText, setPortText] = useState(start?.portText ?? String(DEFAULT_BACKEND_PORT));
  // A sign-in that ran out goes straight back to its password; signing out, to the list.
  const [step, setStep] = useState<"hosts" | "password">(notice && !gone && choice ? "password" : "hosts");
  // Typing a host remounts the sign-in card, whose autofocus would pull focus off the host field.
  const [addressTyped, setAddressTyped] = useState(false);
  const [password, setPassword] = useState("");
  // Null until edited, so the Name field shows what the chosen saved server is called.
  const [typedName, setTypedName] = useState<string | null>(null);
  const [down, setDown] = useState<Down | null>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const { connect, clear, abandon, busy, nameError, passwordError } = useConnect();

  const groups = useMemo(
    () =>
      buildHostGroups({
        ...pageDevice(),
        snapshot,
        recents,
        saved: servers.map(({ key, name, url }) => ({ key, name, url })),
        query,
      }),
    [snapshot, recents, servers, query],
  );

  const port = parsePort(portText);
  // Set only for a finished host and a valid port: the one address Connect signs in to.
  const url = choice && port !== null && isCompleteHost(choice.hostname) ? buildBackendUrl({ ...choice, port }) : null;
  // The notice is about the server the screen opened for: another one's password step drops it.
  const elsewhere =
    choice !== null && (choice.hostname !== start?.choice.hostname || (port !== null && String(port) !== start.portText));
  // The only probe: the chosen host and port, once its sign-in form is on screen.
  const probe = useBackendProbe(multiColumn || step === "password" ? url : null);
  const saved = url ? servers.find((server) => sameOrigin(server.url, url)) : undefined;
  // Only a saved server's own name is filled in: a tailnet name would rename the server.
  const prefill = saved?.name ?? "";
  const serverName = typedName ?? prefill;

  const choose = (address: string, name: string) => {
    const next = choiceFromUrl(address, name);
    if (!next) return;
    abandon();
    setChoice(next.choice);
    setPortText(next.portText);
    setPassword("");
    setTypedName(null);
    clear();
    setStep("password");
  };

  const select = (row: HostRow) => choose(row.url, row.name);

  const press = (server: SavedServer, action: ServerRowState["press"]) => {
    abandon();
    if (action === "switch") switchServer(server.key);
    else if (action === "sign-in") choose(server.url, server.name);
    else {
      setDown({
        name: server.name,
        needsHttps: reach.get(server.key) === "needs-https",
        retry: async () => (await recheck(server)) === "reachable",
        show: () => switchServer(server.key),
      });
    }
  };

  const typed = (address: TypedAddress | null) => {
    abandon();
    setAddressTyped(true);
    setTypedName(null);
    clear();
    if (!address) {
      setChoice(null);
      return;
    }
    if (address.hostname !== choice?.hostname) setPassword("");
    setChoice({ name: address.hostname, protocol: address.protocol, hostname: address.hostname });
    setPortText(address.portText);
    if (!multiColumn) setStep("password");
  };

  const changePort = (text: string) => {
    abandon();
    setPortText(text);
  };

  const changeHost = () => {
    abandon();
    if (multiColumn) {
      searchRef.current?.focus();
    } else {
      setStep("hosts");
    }
  };

  const submit = () => {
    if (choice && url) void connect({ url, password, name: choice.name, typed: serverName, prefill });
  };

  const picker = (
    <HostPicker
      groups={groups}
      servers={
        <ServerRows
          rows={groups.saved}
          servers={servers}
          reach={reach}
          currentKey={null}
          selectedKey={multiColumn && url ? rowKeyFor(groups, url) : null}
          onPress={press}
          onSignOut={(server) => signOutServer(server.key)}
          headingLevel="h2"
        />
      }
      query={query}
      onQueryChange={setQuery}
      // With one column a pick moves straight to the password screen, so only two columns show it.
      selectedKey={multiColumn && url ? rowKeyFor(groups, url) : null}
      onSelect={select}
      onAddress={typed}
      liveAddress={multiColumn}
      port={multiColumn ? { text: portText, onChange: changePort } : undefined}
      searchRef={searchRef}
      headingLevel="h2"
    />
  );
  const form = choice ? (
    <SignInForm
      name={choice.name}
      protocol={choice.protocol}
      hostname={choice.hostname}
      portText={portText}
      portValid={port !== null}
      onPortChange={changePort}
      onChangeHost={changeHost}
      probe={probe}
      fields={{
        serverName,
        onServerNameChange: (value) => {
          setTypedName(value);
          clear();
        },
        nameError,
        password,
        onPasswordChange: (value) => {
          setPassword(value);
          clear();
        },
        passwordError,
        // Beside the host list, only a pointer takes the focus unasked: on touch it raises the keyboard.
        autoFocusPassword: !multiColumn || (pointer && !addressTyped),
        busy,
        canConnect: url !== null,
      }}
      onSubmit={submit}
      onSignOut={
        saved && !saved.token
          ? () => {
              abandon();
              signOutServer(saved.key);
            }
          : undefined
      }
    />
  ) : null;
  const noticeLine = notice ? (
    <p className={styles.notice} role="status">
      {notice}
    </p>
  ) : null;
  const downDialog = down ? (
    <ServerDownDialog
      name={down.name}
      needsHttps={down.needsHttps}
      onRetry={down.retry}
      onReached={down.show}
      onClose={() => setDown(null)}
    />
  ) : null;

  if (multiColumn) {
    return (
      <main className={styles.page}>
        <section className={styles.card} aria-label="Connect to a server">
          <header className={styles.cardHead}>
            <Logo size={30} />
            <h1 className={styles.cardTitle}>Choose a server</h1>
            <TailscaleSummary snapshot={snapshot} />
            <span className={styles.grow} />
            <Button variant="text" size="sm" onClick={refresh} disabled={loading}>
              <Icon name="refresh" size={15} />
              Refresh
            </Button>
            <ThemeToggle />
          </header>
          <div className={styles.cols}>
            <div className={styles.listPane}>
              {noticeLine}
              {picker}
            </div>
            <div className={styles.passPane}>
              <h2 className={styles.signin}>Sign in</h2>
              {form}
            </div>
          </div>
        </section>
        {downDialog}
      </main>
    );
  }

  if (step === "password" && choice) {
    return (
      <main className={styles.screen}>
        <header className={styles.top}>
          <button type="button" className={styles.back} onClick={changeHost}>
            <Icon name="chevron-left" size={20} />
            Servers
          </button>
          <span className={styles.grow} />
          <ThemeToggle />
        </header>
        <div className={styles.passScreen}>
          <h1 className={styles.signinTitle}>Sign in</h1>
          {elsewhere ? null : noticeLine}
          {form}
        </div>
      </main>
    );
  }

  return (
    <main className={styles.screen}>
      <header className={styles.top}>
        <div className={styles.heading}>
          <div className={styles.titleRow}>
            <Logo size={26} />
            <h1 className={styles.title}>Choose a server</h1>
          </div>
          <TailscaleSummary snapshot={snapshot} />
        </div>
        <IconButton label="Refresh servers" onClick={refresh} disabled={loading}>
          <Icon name="refresh" size={19} />
        </IconButton>
        <ThemeToggle />
      </header>
      {noticeLine}
      {picker}
      {downDialog}
    </main>
  );
}
