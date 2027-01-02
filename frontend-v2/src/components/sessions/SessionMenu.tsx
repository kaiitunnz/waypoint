"use client";

import type { ReactNode } from "react";

import { isAssistantAction, type AssistantAction } from "@waypoint/web-core/assistant";
import { sessionMenuActions, type AssistantRules, type MenuAction, type MenuActionId } from "@waypoint/web-core/session/inspectorActions";
import { canFork } from "@waypoint/web-core/session/send";
import type { SessionRecord } from "@waypoint/web-core/types";

import { MenuButton, type MenuButtonItem, type MenuButtonProps } from "@/components/ui/MenuButton";
import { useShellData } from "@/lib/shell-data";

export type SessionAction = Exclude<MenuActionId, "clear">;

export interface ScreenAction extends MenuButtonItem {
  run: () => void;
}

type HeldOpen = Pick<MenuButtonProps, "open" | "onOpenChange">;

interface ActionMenuProps extends HeldOpen {
  label: string;
  title: string;
  subtitle: string;
  items: ScreenAction[];
  header?: ReactNode;
}

export function ActionMenu({ label, title, subtitle, items, header, open, onOpenChange }: ActionMenuProps) {
  return (
    <MenuButton
      label={label}
      title={title}
      subtitle={subtitle}
      items={items}
      size="sm"
      header={header}
      open={open}
      onOpenChange={onOpenChange}
      onSelect={(id) => items.find((item) => item.id === id)?.run()}
    />
  );
}

interface SessionMenuProps extends HeldOpen {
  session: SessionRecord;
  // The agent and model, under the title in the touch sheet.
  subtitle: string;
  onAction: (action: SessionAction, session: SessionRecord) => void;
  header?: ReactNode;
  // The screen's own actions, listed before the destructive one.
  extra?: ScreenAction[];
  // The assistant's screen, which clears and stops its session itself, asking first.
  assistant?: AssistantRules & { ask: (action: AssistantAction) => void };
  // Shown in place of the session's title.
  title?: string;
}

export function SessionMenu({ session, subtitle, onAction, header, extra = [], assistant, title = session.title, open, onOpenChange }: SessionMenuProps) {
  const { catalog, standing } = useShellData();
  // Without a sign-in there is nothing to do to it; its row asks for one.
  if (standing === "signed-out") return null;
  const item = ({ id, label, tone }: MenuAction): ScreenAction => ({
    id,
    label,
    tone,
    run: () => {
      if (assistant && isAssistantAction(id)) assistant.ask(id);
      // Only the assistant has Clear context.
      else if (id !== "clear") onAction(id, session);
    },
  });
  const { lead, tail } = sessionMenuActions(session, canFork(session, catalog), assistant);
  return (
    <ActionMenu
      label={`Actions for ${title}`}
      title={title}
      subtitle={subtitle}
      header={header}
      open={open}
      onOpenChange={onOpenChange}
      items={[...lead.map(item), ...extra, ...tail.map(item)]}
    />
  );
}
